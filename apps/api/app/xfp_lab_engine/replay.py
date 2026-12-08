"""Compare deterministic v2 replays of the same normalized FinePlay snapshot."""

from collections import Counter, defaultdict
from copy import deepcopy
from math import floor
from statistics import mean

from .actions import (DENIED_PROGRESSION, MODEL, PC_MAINTENANCE_TOLERANCE, PC_UNAVAILABLE_REASONS, choose_event_scores,
                      derive_actions, event_key, event_links, measured_pc, positive, score_action,
                      score_front_supplement)
from .axes import FIXED_TOTAL_WEIGHT, FLOOR, OBSERVED_WEIGHT, POSITIONS, calculate_radar, observed_display_score
from .attacking_observations import attacking_position_effects
from .axis_calibration import apply_axis_display_reference, provisional_axis_references
from .axis_conditions import event_facts
from .axis_coverage import related_axis_evidence
from .catalog import catalog, definitions_for_draft, event_type_key, events_for_draft
from .coverage_observations import coverage_observations, verified_buildout_action
from .distributions import ReplayDistributions
from .evidence import EvidenceCoverage
from .fw1 import replay_fw1
from .fw3 import position_effects
from .fw5 import link_effect
from .midfield_outcomes import midfield_outcome_effects
from .verified_coverage import BUILDOUT_MODEL_CODES, DIRECT_CONTROL_CODES, cooperating_defenders, individual_pressure


def _role_scores(axes, roles, position, lineup_position):
    by_id = {axis["axis_id"]: axis for axis in axes}
    choices = []
    position_roles = [role for role in roles if role["position"] == position]
    allowed = {role["id"] for role in position_roles if lineup_position in role["lineupPositions"]}
    for role in position_roles:
        weights = role["weights"]
        coverage = round(sum(weight * by_id[key]["direct_coverage"] / 100 for key, weight in weights.items()), 10)
        if coverage == 0:
            continue
        tier = 2 if coverage >= .60 else 1 if coverage >= .40 else 0
        filled = sum(weight * by_id[key]["direct_score"] / 100 for key, weight in weights.items())
        # Role selection continues to weigh the portion of each axis that was observed.
        selection = sum(weight * by_id[key].get("fixed_total_direct_score", by_id[key]["direct_score"]) / 100
                        for key, weight in weights.items()) - FLOOR * (1 - coverage)
        choices.append({"id": role["id"], "name": role["name"], "description": role.get("description", ""),
                        "coverage": coverage, "tier": tier,
                        "selectionScore": round(selection, 8), "ovrScore": round(filled, 8)})
    ovr = max(choices, key=lambda role: (role["tier"], role["ovrScore"]), default=None)
    representative = max((role for role in choices if not allowed or role["id"] in allowed),
                         key=lambda role: (role["tier"], role["selectionScore"]), default=None)
    return representative, ovr, choices


def _missing_evidence(event, expected, observed, pc_preserved, nonpositive):
    relevant = expected.get(event["event_type"], set())
    present = {MODEL[effect["basis"]] for effect in observed}
    if pc_preserved:
        present.add("PC")
    # A block uses opposing xG or opposing EPV for the same defensive effect.
    if event["event_type"] == "Block":
        is_shot = event.get("incoming_type") == "shot" or "xG" in present
        relevant = relevant - ({"EPV"} if is_shot else {"xG"})
    missing = []
    for model in sorted(relevant - present):
        reason = "MODEL_INPUT_UNAVAILABLE"
        if event.get("outcome") == "failure":
            reason = "OUTCOME_OR_MODEL_INPUT_INELIGIBLE"
        elif model in nonpositive:
            reason = "NO_POSITIVE_VALUE"
        elif model == "PC":
            tags = event.get("pc_min_tags")
            _, delta = measured_pc(event)
            if pc_reason := PC_UNAVAILABLE_REASONS.get(event.get("pc_state")):
                reason = pc_reason
            elif event.get("pc_event_aligned") is False:
                reason = "EVENT_ATTRIBUTION_UNVERIFIED"
            elif type(tags) is not int or tags < 3:
                reason = "INSUFFICIENT_PC_TAGS"
            elif delta is not None and not positive(delta):
                reason = "NO_POSITIVE_VALUE"
            elif delta is not None:
                reason = "EVENT_ATTRIBUTION_UNVERIFIED"
        elif model == "xG" and event["event_type"] in {"Pass", "Cross"} and event.get("chance_tag") is not True:
            reason = "CHANCE_TAG_REQUIRED"
        missing.append({"modelId": model, "reason": reason})
    return missing


def _effect_result(effect):
    basis = effect.get("basis")
    result = {"actionId": effect["code"], "modelId": MODEL.get(basis), "basis": basis,
              "raw": effect.get("raw"), "score": effect["effect_score"], "evidence": effect.get("evidence"),
              "rank": effect.get("rank"), "rankSource": effect.get("rank_source"), "center": effect.get("center"),
              "linkedEventId": effect.get("linked_event_id"), "sourceEventId": effect.get("source_event_id"),
              "context": effect.get("axis_context", [])}
    if "transition_control_source" in effect:
        result["transitionControl"] = {"value": effect["transition_control"],
                                       "source": effect["transition_control_source"],
                                       "ownEpvAtIntervention": effect["own_epv_at_intervention"]}
    return result


def _player_key(profile):
    return profile.get("player_id") or profile.get("player_key") or profile.get("stable_account")


def _fpc_match_key(scope):
    if value := scope.get("fpc_match_id"):
        return "fpc-match", value
    if value := scope.get("jobId"):
        return "fpc-job", value
    return None


def _scope_match_keys(scopes):
    """Use a shared physical match key for FPC scopes when its association is unambiguous."""
    physical_by_fpc = defaultdict(set)
    for scope in scopes:
        if (physical := scope.get("physical_match_key")) and (fpc := _fpc_match_key(scope)):
            physical_by_fpc[fpc].add(("physical-match", physical))
    aliases = {fpc: next(iter(keys)) for fpc, keys in physical_by_fpc.items() if len(keys) == 1}
    by_match = defaultdict(set)
    for scope in scopes:
        if not (match := scope.get("match_id")):
            continue
        if physical := scope.get("physical_match_key"):
            by_match[match].add(("physical-match", physical))
        elif fpc := _fpc_match_key(scope):
            by_match[match].add(aliases.get(fpc, fpc))
    return {match: next(iter(keys)) for match, keys in by_match.items() if len(keys) == 1}


def _sample_match_key(row, scope_matches):
    if physical := row.get("physical_match_key"):
        return "physical-match", physical
    match = row["match_id"]
    return scope_matches.get(match, ("replay-match", match))


def _published_events(source):
    links, repeated = {}, set()
    for row in source.get("published", {}).get("events", []):
        if row.get("join") != "matched":
            continue
        key = tuple(row.get(field) for field in ("match_id", "event_id", "clip_id", "actor_id"))
        if not all(key):
            continue
        if key in links:
            repeated.add(key)
        else:
            links[key] = row
    return {key: row for key, row in links.items() if key not in repeated}


def _profile_effect(effect, event, extended_evidence, *, support_credit=None, verified_coverage=False):
    result = {**effect, "actor_id": event["actor_id"], "clip_id": event["clip_id"],
              "pass_distance_m": event.get("pass_distance_m"), "support_credit": support_credit}
    if extended_evidence and (context := event.get("candidate_axis_context")):
        result["axis_context"] = sorted(set(result["axis_context"]).union(context))
    if (verified_coverage and effect["code"] in DIRECT_CONTROL_CODES and effect.get("basis") == "pc"
            and event.get("profile_bound") is True and event.get("outcome") == "success"
            and event.get("pc_state") == "independent_frames" and event.get("pc_event_aligned") is True
            and event.get("pc_same_point") is True):
        result["axis_context"] = sorted(set(result["axis_context"]) | {"verified_direct_control"})
    if verified_coverage and effect["code"] in BUILDOUT_MODEL_CODES and verified_buildout_action(event):
        result["axis_context"] = sorted(set(result["axis_context"]) | {"verified_buildout"})
    return result


def _defender_completed_pass(event):
    if event["event_type"] != "Pass" or "own_half" not in (event.get("axis_context") or ()):
        return None
    before, delta = measured_pc(event)
    if ((before is not None and event["pc_after"] <= 0)
            or (delta is not None and round(delta, 4) < -PC_MAINTENANCE_TOLERANCE)):
        return None
    completed = link_effect(event)
    return {**completed, "axis_context": ["own_half"]} if completed is not None else None


def _midfield_profile_evidence(event, underlying, midfield_codes):
    outcome_effects = midfield_outcome_effects(event, underlying)
    codes = {effect["code"] for effect in outcome_effects}
    controlled = bool(codes & {"MF_COMPLETE_PASS", "MF_KEEP_CARRY"})
    context = set()
    if controlled:
        context.add("midfield_controlled_outcome")
    if codes & {"MF_REGAINED_BALL", "MF_DISRUPT_ATTACK", "MF_VERIFIED_PRESS"}:
        context.add("midfield_defensive_outcome")
    if "MF_REGAINED_BALL" in codes:
        context.add("midfield_recovery_outcome")
    if context:
        for effect in underlying:
            verified = set(effect["axis_context"]).union(context)
            if controlled and "press_escape" in verified:
                verified.add("midfield_measured_escape")
            effect["axis_context"] = sorted(verified)
    return [effect for effect in outcome_effects if effect["code"] in midfield_codes]


def _append_attributed_press(source, excluded, profiles, lookup, config, detail_keys, supplemental,
                             midfield_codes, verified_codes):
    """Attach verified player-specific press evidence solely to the candidate axis observations."""
    if event_type_key("Press") in excluded:
        return 0
    count = 0
    for event in source.get("candidate_axis_only_events", []):
        profile = profiles.get((event["match_id"], event.get("actor_id")))
        if profile is None or event["event_type"] != "Press" or not event.get("candidate_press_attribution"):
            continue
        effects = [_profile_effect(score_action(effect, config, {}), event, True)
                   for effect in derive_actions(event, lookup)]
        if profile[0]["position"] == "FW" and (front := score_front_supplement(event, config)) is not None:
            effects.append(front)
        if profile[0]["position"] == "MF" and midfield_codes:
            effects.extend(_midfield_profile_evidence(event, effects, midfield_codes))
        if "VERIFIED_PRESS_APPROACH" in verified_codes.get(profile[0]["position"], ()):
            if (pressure := individual_pressure(event)) is not None:
                effects.append(pressure)
        if effects:
            profile[1].extend(effects)
            if event_key(event) in detail_keys:
                supplemental[event_key(event)].extend(effects)
            count += 1
    return count


def _coverage_events(events, profiles, event_effects):
    by_actor = defaultdict(list)
    for event in events:
        match, actor = event["match_id"], event.get("actor_id")
        if (match, actor) in profiles:
            by_actor[match, actor].append(event)
        receiver = event.get("receiver_actor_id")
        if (receiver != actor and (match, receiver) in profiles and event.get("pass_receiver_verified") is True
                and event.get("outcome") == "success"):
            by_actor[match, receiver].append({**event, "coverage_verified_receiver": True})
        companions = event.get("candidate_cooperative_defenders", ())
        if not companions or event.get("profile_bound") is not True or (match, actor) not in profiles:
            continue
        score = max((effect["effect_score"] for effect in event_effects.get(event_key(event), ())
                     if effect["basis"] in {"pc", "opponent_epv_drop", DENIED_PROGRESSION}
                     or positive(effect.get(DENIED_PROGRESSION))), default=None)
        if score is None:
            continue
        for companion in companions:
            if (companion != actor and (match, companion) in profiles
                    and profiles[match, companion][0]["position"] == "DF"):
                by_actor[match, companion].append({**event, "coverage_cooperative_score": score})
    return by_actor


def _add_coverage_pilot_scores(radar, events, effects, long_distribution_min):
    """Fill only axes without a directly observed action; use one contribution per clip."""
    origins = {event["event_id"]: event.get("clip_id") for event in events}
    for row in radar:
        if row["direct_evidence"]:
            continue
        by_clip = {}
        axis_id = row["axis_id"]
        settings = {"long_distribution_min": long_distribution_min} if axis_id in {"GK4", "GK5"} else {}
        for event_id, clip_id, code, score, coefficient in related_axis_evidence(axis_id, events, effects, **settings):
            if not clip_id or origins.get(event_id) != clip_id or not FLOOR < score <= 100 or not 0 < coefficient <= 1:
                continue
            impact = (score - FLOOR) * coefficient
            winner = (impact, score, str(event_id), code, coefficient)
            if clip_id not in by_clip or winner > by_clip[clip_id][0]:
                by_clip[clip_id] = winner, {"eventId": event_id, "clipId": clip_id, "actionId": code,
                                           "effectScore": round(score, 2), "coefficient": coefficient}
        if by_clip:
            strength = min(70, FLOOR + mean(winner[0] for winner, _ in by_clip.values()))
            row.update(score_basis="RELATED", related_score=round(strength, 2), status="NEEDS_EVIDENCE",
                       display_score=observed_display_score(strength),
                       related_evidence=[evidence for _, evidence in by_clip.values()])


def _play(source, lookup, published_events, definitions, public, event_definitions, excluded, detail_limit,
          *, aggregation, extended_evidence, coverage_pilot=False, summarize_roles=False, midfield_outcomes=False,
          verified_coverage=False):
    config, axes, roles = definitions
    raw_events = source["events"]
    active_events = ([event for event in raw_events if event_type_key(event["event_type"]) not in excluded]
                     if excluded else raw_events)
    active_lookup = event_links(active_events) if excluded else lookup
    detailed_events = raw_events if detail_limit is None else raw_events[:detail_limit]
    event_detail_keys = {event_key(event) for event in detailed_events}
    scope_matches = _scope_match_keys(source.get("requests", ()))
    distributions = ReplayDistributions(include_related=coverage_pilot)
    midfield_codes = {code for axis in axes["axes"] if axis["position"] == "MF"
                      for code in axis.get("position_evidence", {})} if midfield_outcomes else set()
    verified_codes = defaultdict(set)
    if verified_coverage:
        for axis in axes["axes"]:
            verified_codes[axis["position"]].update(axis.get("position_evidence", {}))
    include_gk_completed_pass = "GK4_COMPLETED_PASS" in verified_codes.get("GK", ())
    nonpositive = defaultdict(set)
    effects = [score_action(effect, config, {}) for event in active_events
               for effect in derive_actions(event, active_lookup,
                                            nonpositive_models=nonpositive[event_key(event)] if extended_evidence else None)]
    summaries = {event_key(row): row for row in choose_event_scores(effects, active_lookup)}
    expected = defaultdict(set)
    for action in public["actions"]:
        expected[action["eventType"]].update(action["modelIds"])
    event_effects = defaultdict(list)
    midfield_profile_effects = defaultdict(list)
    profiles = {}
    for row in source["profiles"]:
        key = row["match_id"], row["actor_id"]
        if key in profiles or row["position"] not in POSITIONS or not all(key):
            raise ValueError(f"Duplicate or invalid profile mapping {key!r}")
        profiles[key] = (row, [])

    for effect in effects:
        key = event_key(effect)
        event = lookup[key]
        distributions.add_action(effect, match=_sample_match_key(event, scope_matches))
        event_effects[key].append(effect)
        profile = profiles.get((event["match_id"], event.get("actor_id")))
        if profile is not None:
            row = _profile_effect(effect, event, extended_evidence,
                                  support_credit=summaries[key]["linked_support_credit"].get(effect["code"]),
                                  verified_coverage=verified_coverage)
            profile[1].append(row)
            if midfield_outcomes and profile[0]["position"] == "MF":
                midfield_profile_effects[key].append(row)

    supplemental = defaultdict(list)

    def append_verified(effect, source_key):
        profile = profiles.get((effect["match_id"], effect["actor_id"]))
        if profile is not None and effect["code"] in verified_codes.get(profile[0]["position"], ()):
            profile[1].append(effect)
            if source_key in event_detail_keys:
                supplemental[source_key].append(effect)

    for event in active_events:
        key = event["match_id"], event.get("actor_id")
        profile = profiles.get(key)
        if profile is None:
            continue
        position = profile[0]["position"]
        if verified_coverage:
            source_key = event_key(event)
            measured = event_effects[source_key]
            for effect in coverage_observations(
                event, position, measured, long_distribution_min=axes["gkLongDistributionMinMeters"],
                include_gk_completed_pass=include_gk_completed_pass,
            ):
                append_verified(effect, source_key)
            for effect in cooperating_defenders(event, measured, axes.get("df2TeammateCredit")):
                append_verified(effect, source_key)
        if position == "FW":
            supplemental_effects = (link_effect(event), score_front_supplement(event, config))
        elif position == "DF" and extended_evidence:
            supplemental_effects = (_defender_completed_pass(event),)
        elif position == "MF" and midfield_outcomes:
            supplemental_effects = _midfield_profile_evidence(
                event, midfield_profile_effects.get(event_key(event), ()), midfield_codes,
            )
        else:
            continue
        for effect in supplemental_effects:
            if effect is not None:
                profile[1].append(effect)
                if event_key(event) in event_detail_keys:
                    supplemental[event_key(event)].append(effect)
    for effect in (attacking_position_effects(active_events) if verified_coverage else position_effects(active_events)):
        key = effect["match_id"], effect["source_event_id"]
        if verified_coverage:
            append_verified(effect, key)
            continue
        profile = profiles.get((effect["match_id"], effect["actor_id"]))
        if profile is not None and profile[0]["position"] == "FW":
            profile[1].append(effect)
            if key in event_detail_keys:
                supplemental[key].append(effect)

    attributed_press = (_append_attributed_press(source, excluded, profiles, active_lookup, config,
                                                 event_detail_keys, supplemental, midfield_codes, verified_codes)
                        if extended_evidence else 0)
    displayed_profiles = []
    qualified_players = defaultdict(set)
    qualified_scores = defaultdict(set)
    role_counts = defaultdict(Counter)
    events_by_match = defaultdict(list)
    for event in active_events:
        events_by_match[event["match_id"]].append(event)
    condition_facts = {}
    if any(axis.get("conditions") for axis in axes["axes"]):
        condition_facts = {event_key(event): event_facts(event) for event in active_events}
        for event in source.get("candidate_axis_only_events", ()):
            if event_type_key(event["event_type"]) not in excluded:
                condition_facts.setdefault(event_key(event), event_facts(event))
    coverage_events = _coverage_events(active_events, profiles, event_effects) if coverage_pilot else {}
    calibration_references = provisional_axis_references(axes.get("axisCalibration"))
    calibrated_axes = set()
    for (match, actor), (profile, observed) in profiles.items():
        position = profile["position"]
        lineup = profile.get("lineup_position")
        radar = calculate_radar(position, observed, axes, display_confidence=True, aggregation=aggregation,
                                condition_facts=condition_facts)
        if position == "FW":
            radar[0] = replay_fw1(observed, events_by_match[match], actor, axes, config,
                                  use_ordered_shots=True, aggregation=aggregation, condition_facts=condition_facts)["after"]
        if coverage_pilot:
            _add_coverage_pilot_scores(radar, coverage_events.get((match, actor), ()), observed,
                                       axes["gkLongDistributionMinMeters"])
        include_details = detail_limit is None or len(displayed_profiles) < detail_limit
        display_axes = []
        player = _player_key(profile)
        sample_match = _sample_match_key(profile, scope_matches)
        for axis in radar:
            axis_id = axis["axis_id"]
            if apply_axis_display_reference(axis, calibration_references.get(axis_id)):
                calibrated_axes.add(axis_id)
            distributions.add_axis(axis, player=player, match=sample_match)
            eligible = axis["status"] == "OBSERVED"
            count = axis["direct_evidence"]
            if eligible and player is not None:
                qualified_players[axis_id].add(player)
                qualified_scores[axis_id].add(axis["score"])
            if include_details:
                related = axis.get("related_evidence")
                display_axes.append({"id": axis_id, "name": axis["name"], "rawScore": axis["score"],
                                     "directScore": axis["direct_score"], "displayScore": axis.get("display_score"),
                                     "evidenceCount": count, "coverage": axis["direct_coverage"],
                                     "status": axis["status"], "provisional": bool(count or related) and not eligible,
                                     "benchmarkEligible": eligible, "relatedLift": axis["related_lift"],
                                     "generalLift": axis["general_lift"], "supportLift": axis["support_lift"],
                                     **({"preCalibrationDisplayScore": axis["pre_calibration_display_score"]}
                                        if "pre_calibration_display_score" in axis else {}),
                                     **({"scoreBasis": axis["score_basis"], "relatedScore": axis["related_score"],
                                         "relatedEvidenceCount": len(related), "relatedEvidence": related} if related else {})})
        representative, ovr, role_options = _role_scores(radar, roles, position, lineup)
        ovr_score = floor(ovr["ovrScore"] + .5) if ovr is not None else None
        distributions.add_profile(position, radar, match=sample_match, ovr=ovr_score)
        if summarize_roles and representative is not None:
            role_counts[position][representative["id"]] += 1
        if not include_details:
            continue
        displayed_profiles.append({"matchId": match, "actorId": actor, "position": position,
                                   "lineupPosition": lineup, "requestId": profile.get("request_id"),
                                   "label": profile.get("label") or profile.get("display_name"),
                                   "axes": display_axes, "role": representative and representative["name"],
                                   "representativeRole": representative, "roleOptions": role_options,
                                   "ovrRole": ovr, "ovr": ovr_score})

    benchmark = {}
    for axis in axes["axes"]:
        axis_id = axis["id"]
        players, distinct_scores = len(qualified_players[axis_id]), len(qualified_scores[axis_id])
        benchmark[axis_id] = {"qualifiedPlayers": players, "distinctQualifiedScores": distinct_scores,
                              "readyToFit": players >= public["benchmark"]["minPlayers"] and distinct_scores > 1,
                              "referenceApplied": axis_id in calibrated_axes}
    for profile in displayed_profiles:
        for row in profile["axes"]:
            row["benchmarkReady"] = benchmark[row["id"]]["readyToFit"]

    evidence = EvidenceCoverage(tuple(model["id"] for model in public["valueModels"]))
    missing_by_event = {}
    for event in active_events:
        key = event_key(event)
        observed = event_effects.get(key, ())
        summary = summaries.get(key, {})
        missing = _missing_evidence(event, expected, observed, summary.get("pc_preserved", False), nonpositive.get(key, ()))
        profile = profiles.get((event["match_id"], event.get("actor_id")))
        evidence.add_event(event["event_type"], profile[0]["position"] if profile else None, observed, summary, missing)
        if key in event_detail_keys:
            missing_by_event[key] = missing

    displayed_events = []
    for event in detailed_events:
        key = event_key(event)
        observed = event_effects[key]
        summary = summaries.get(key, {})
        preserved = summary.get("pc_preserved", False)
        published = published_events.get((*key, event.get("clip_id"), event.get("actor_id")), {})
        removed = bool(excluded) and event_type_key(event["event_type"]) in excluded
        displayed_events.append({"eventId": event["event_id"], "matchId": event["match_id"], "clipId": event.get("clip_id"),
                                 "actorId": event.get("actor_id"), "eventType": event["event_type"], "team": event.get("team"),
                                 "requestId": event.get("request_id") or published.get("requestId"),
                                 "outcome": event.get("outcome"),
                                 "primary": summary.get("primary"), "secondary": summary.get("secondary", []),
                                 "baseScore": summary.get("base_score"), "bonus": summary.get("bonus"), "score": summary.get("score"),
                                 "pcPreserved": preserved, "effects": [_effect_result(effect) for effect in observed],
                                 "axisOnlyEffects": [_effect_result(effect) for effect in supplemental[key]],
                                 "missingEvidence": missing_by_event.get(key, []),
                                 **({"catalogStatus": "EXCLUDED_BY_DRAFT"} if removed else {}),
                                 "video": deepcopy(event.get("video")),
                                 "published": deepcopy(published.get("published"))})
    score_distributions = distributions.result(config, axes["axes"], public["benchmark"]["mean"])
    for axis_id, reference in calibration_references.items():
        score_distributions["axes"][axis_id].update(targetMean=reference["targetMean"], calibration=reference)
    profile_counts = Counter(profile["position"] for profile, _ in profiles.values())
    evidence_coverage = evidence.result(POSITIONS, profile_counts, score_distributions["axes"],
                                        excluded_count=len(raw_events) - len(active_events))
    role_summary = {
        position: {"profileCount": profile_counts[position], "representativeCounts": dict(role_counts[position]),
                   "ovrCount": score_distributions["positions"][position]["ovrCount"],
                   "meanOvr": score_distributions["positions"][position]["ovrMean"]}
        for position in POSITIONS
    } if summarize_roles else None
    return {"events": displayed_events, "profiles": displayed_profiles, "benchmark": benchmark,
            **({"roleSummary": role_summary} if role_summary is not None else {}),
            **({"axisCoveragePilot": True} if coverage_pilot else {}),
            **({"midfieldOutcomeEvidence": True} if midfield_outcomes else {}),
            **({"verifiedCoverageEvidence": True} if verified_coverage else {}),
            "axisAggregation": aggregation, "axisEvidenceVersion": "event-local-v1" if extended_evidence else "legacy",
            "axisOnlyPressObservationCount": attributed_press,
            "eventCount": len(raw_events), "scoredEventCount": len(summaries), "profileCount": len(profiles),
            "detailLimited": len(displayed_events) < len(raw_events) or len(displayed_profiles) < len(profiles),
            "eventDefinitions": deepcopy(event_definitions), "roleDefinitions": deepcopy(roles),
            "distributions": score_distributions, "evidenceCoverage": evidence_coverage}


def _published_details(source, variant, detail_limit):
    published = source.get("published", {})
    if detail_limit is None:
        return deepcopy(published)
    detailed_events = {(event["matchId"], event["eventId"]) for event in variant["events"]}
    detailed_profiles = {(profile["matchId"], profile["actorId"]) for profile in variant["profiles"]}
    return deepcopy({**published,
                     "events": [row for row in published.get("events", [])
                                if (row.get("match_id"), row.get("event_id")) in detailed_events],
                     "profiles": [row for row in published.get("profiles", [])
                                  if (row.get("match_id"), row.get("actor_id")) in detailed_profiles]})


def compare_drafts(source, before, after, *, detail_limit=0):
    """Run two Lab improvements with identical input and candidate aggregation rules."""
    if detail_limit is not None and (type(detail_limit) is not int or detail_limit < 0):
        raise ValueError("detail_limit must be a nonnegative integer")
    public = catalog()
    lookup = event_links(source["events"])
    published_events = _published_events(source)

    def play(draft):
        definitions = definitions_for_draft(draft)
        events, excluded = events_for_draft(public, draft)
        return _play(source, lookup, published_events, definitions, public, events, excluded, detail_limit,
                     aggregation=OBSERVED_WEIGHT, extended_evidence=True,
                     coverage_pilot=draft.get("axisCoveragePilot", False), summarize_roles=True,
                     midfield_outcomes=draft.get("midfieldOutcomeEvidence", False),
                     verified_coverage=draft.get("verifiedCoverageEvidence", False))

    original = play(before)
    return original, original if before == after else play(after)


def compare(source, changes=None, *, detail_limit=None, candidate_axis_aggregation=OBSERVED_WEIGHT,
            candidate_axis_context=True, baseline_policy=None):
    """Replay the selected baseline and draft against the same snapshot."""
    if detail_limit is not None and (type(detail_limit) is not int or detail_limit < 0):
        raise ValueError("detail_limit must be a nonnegative integer")
    public = catalog()
    lookup = event_links(source["events"])
    published_events = _published_events(source)
    draft = {} if changes is None else changes
    defaults = definitions_for_draft({})
    candidate_definitions = definitions_for_draft(draft)
    coverage_pilot = draft.get("axisCoveragePilot", False)
    verified_coverage = draft.get("verifiedCoverageEvidence", False)
    events, excluded = events_for_draft(public, draft)
    if baseline_policy is None:
        baseline = _play(source, lookup, published_events, defaults, public,
                         public["events"], set(), detail_limit, aggregation=FIXED_TOTAL_WEIGHT, extended_evidence=False)
    else:
        frozen = baseline_policy["definitions"]
        runtime = baseline_policy["runtime"]
        baseline = _play(source, lookup, published_events, (frozen["action"], frozen["axes"], frozen["roles"]),
                         baseline_policy["catalog"], baseline_policy["events"], set(baseline_policy["excludedEventTypes"]),
                         detail_limit, aggregation=runtime["axisAggregation"], extended_evidence=runtime["extendedEvidence"],
                         coverage_pilot=runtime["axisCoveragePilot"], midfield_outcomes=runtime["midfieldOutcomeEvidence"],
                         verified_coverage=runtime["verifiedCoverageEvidence"])
    if (baseline_policy is not None or candidate_definitions != defaults or excluded
            or candidate_axis_aggregation != FIXED_TOTAL_WEIGHT
            or candidate_axis_context or coverage_pilot or verified_coverage):
        candidate = _play(source, lookup, published_events, candidate_definitions, public, events, excluded, detail_limit,
                          aggregation=candidate_axis_aggregation, extended_evidence=candidate_axis_context,
                          coverage_pilot=coverage_pilot, midfield_outcomes=draft.get("midfieldOutcomeEvidence", False),
                          verified_coverage=verified_coverage)
    else:
        candidate = deepcopy(baseline)
        candidate["eventDefinitions"] = deepcopy(events)
    return {"version": public["version"], "actionVersion": public["actionVersion"],
            "requests": deepcopy(source.get("requests", [])), "published": _published_details(source, baseline, detail_limit),
            "diagnostics": deepcopy(source.get("diagnostics", {})), "baseline": baseline,
            "candidate": candidate}
