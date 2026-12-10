"""Source attribution and evidence gates for the read-only Lab replay."""
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import xfp_lab_source as lab
from app import xfp_validation as validation
from app.fpa import _compact_dual_pitch_state
from app.xfp_lab_engine.actions import derive_actions
from app.xfp_lab_engine.attacking_observations import attacking_position_effects
from app.xfp_lab_engine.replay import compare


def frame(advance):
    return [
        {"id": f"{side}-{index}", "teamSide": side, "number": str(index),
         "meter_x": x + (advance if side == "home" else 0), "meter_y": 30 + index}
        for side, x in (("home", 60), ("away", 70)) for index in range(1, 4)
    ]


def original(action="Tackle", *, jersey="9", tags="Success", direction=None, aligned=False, receiver=None):
    row = {"Team": "home", "Player": jersey, "Action": action, "Tags": tags,
           "Coord": "Pos(25.36, 55.42)", "PcEventAligned": aligned}
    if direction:
        row["Direction"] = direction
    tail = f" to {receiver}" if receiver else ""
    return {"rows": [row],
            "logs": [f"2H | home | left | 00:05 | Pos(25.36, 55.42) | {jersey} {action}{tail} | Pos(2.70, 42.79)"],
            "beforeDots": frame(0), "afterDots": frame(3)}


def compact_dual(scene, *, side="home"):
    def dots(name):
        return [{**dot, "team": "ally" if dot["teamSide"] == side else "opponent", "teamSide": ""}
                for dot in scene[name]]

    return _compact_dual_pitch_state({"actor_team": side, "before": dots("beforeDots"),
                                     "after": dots("afterDots"), "primary_row_index": 0})


def pressure_scene(action="Press", jersey=""):
    scene = original(action, jersey=jersey, direction="right", aligned=True)
    scene["rows"][0]["Coord"] = "Pos(44, 34)"
    subject = f"{jersey} " if jersey else ""
    scene["logs"][0] = f"2H | home | right | 00:05 | Pos(44, 34) | {subject}{action} | Pos(52, 34)"

    def dots(first_x, second_x):
        positions = [("home", 9, first_x, 34), ("home", 8, second_x, 37), ("home", 7, 52, 32),
                     ("home", 5, 63, 28), ("away", 9, 44, 34), ("away", 8, 44, 37), ("away", 7, 46, 30)]
        return [{"id": f"{side}-{number}", "number": str(number), "teamSide": side, "meter_x": x, "meter_y": y}
                for side, number, x, y in positions]

    scene["beforeDots"] = dots(35, 36)
    scene["afterDots"] = dots(50, 50)
    return scene


def material(scenes, *, roster=None, published=None, joined=None):
    lineup = roster if roster is not None else [{"playerId": "901", "jerseyNumber": 9, "positionSlot": "ST", "name": "private-name"}]
    job = SimpleNamespace(id="fp-470", job_metadata={"fpa_link": {"our_side": "home"}, "manifest": {"lineup": lineup}})
    scope = validation.Scope(job, None, 470, "470", lambda clip: True,
                             published={"status": "FOUND", "resolvedRequestId": 470, "clipCount": 1})
    clip = SimpleNamespace(id="fpc-470-010", fpa_scenes={"scenes": scenes})
    rows = []
    for seq, scene in enumerate(scenes, 1):
        source = scene["rows"][0]
        jersey = source["Player"]
        dual = validation._dual(SimpleNamespace(team_side=source["Team"]), (seq, 1, source, scene), with_coords=True)
        payload = {"teamSide": "home", "jersey": jersey, "xfpScore": 73, "epv": .024, "xrc": .04, "pc": .091}
        rows.append({"rowKey": f"fp-470|-|fpc-470-010|{seq}", "clipId": clip.id, "clipKey": clip.id, "seq": seq,
                     "requestId": 470, "jobId": job.id, "side": None, "teamSide": "home", "jersey": jersey,
                     "action": source["Action"], "baseAction": source["Action"], "tags": source["Tags"],
                     "join": joined or "matched", "issues": [], "published": payload if published is None else published,
                     "fpcCurrent": {"epv": 0, "xrc": .11, "pc": .633}, "dual": dual, "_sort": [seq],
                     "video": {"consoleUrl": "https://console.test/own-clip", "timeSource": "unknown", "url": "private-signed-url"}})
    return validation.Collected([scope], rows, {job.id: [clip]}, {})


class SourceTest(unittest.TestCase):
    def load(self, source, *, context=None, include_frames=False):
        with patch.object(validation, "collect", return_value=source) as collect:
            result = lab.load_lab_source(None, [470, 470], fetcher=lambda _: {},
                                         actor_key=lambda value: f"anonymous-{int(value) - 900}",
                                         context_fetcher=(lambda _: {"470": context}) if context else None,
                                         include_frames=include_frames)
        self.assertEqual(collect.call_args.args[1].request_ids, [470])
        self.assertTrue(collect.call_args.kwargs["with_coords"])
        return result

    def test_original_indexed_log_restores_direction_without_using_stored_pc(self):
        result = self.load(material([original()]))
        event, = result["events"]
        self.assertEqual(event["actor_id"], "anonymous-1")
        self.assertEqual(event["observation"], {
            "start_xy": [25.36, 55.42], "end_xy": [2.70, 42.79], "attack_direction": "left", "half": "2H",
            "direction_source": "bound_fpa_log", "original_time": 5.0,
            "frame_counts": {"before": {"home": 3, "away": 3}, "after": {"home": 3, "away": 3}},
        })
        self.assertEqual(event["intervention_x_adj"], 102.3)
        self.assertAlmostEqual(event["opponent_epv_at_stop"], .0063)
        self.assertAlmostEqual(event["opponent_epv_gain_denied"], -.0032)
        self.assertEqual(event["pc_state"], "unverified_event_alignment")
        self.assertNotIn("pc_delta", event)
        self.assertEqual(result["profiles"][0]["position_source"], "fpc_submitted_manifest")
        self.assertEqual(result["profiles"][0]["lineup_position"], "CENTRAL_FORWARD")
        self.assertEqual(result["profiles"][0]["lineup_slot"], "ST")
        self.assertEqual(result["published"]["profiles"], [])
        public = json.dumps(result)
        self.assertNotIn("private-name", public)
        self.assertNotIn("private-signed-url", public)
        self.assertNotIn('"901"', public)
        self.assertEqual(result["published"]["events"][0]["published"]["pc"], .091)
        self.assertEqual(result["published"]["events"][0]["fpcCurrent"]["pc"], .633)

    def test_direction_conflict_or_token_mismatch_does_not_fill_missing_values(self):
        result = self.load(material([original(direction="right")]))
        event, = result["events"]
        self.assertIsNone(event["observation"]["attack_direction"])
        self.assertNotIn("intervention_x_adj", event)
        self.assertNotIn("opponent_epv_at_stop", event)
        self.assertEqual(result["diagnostics"]["attack_direction_unavailable"], 1)

    def test_frames_require_alignment_and_unique_pair(self):
        event, = self.load(material([original(aligned=True)]), include_frames=True)["events"]
        self.assertEqual(event["pc_state"], "independent_frames")
        self.assertNotEqual(event["pc_delta"], .633)
        self.assertEqual(len(event["observation"]["frames"]["before"]), 6)
        repeats = self.load(material([original(aligned=True), original(aligned=True)]))["events"]
        self.assertEqual([e["pc_state"] for e in repeats], ["shared_frames", "shared_frames"])
        self.assertTrue(all("pc_delta" not in row for row in repeats))

    def test_same_original_row_seen_from_two_team_scopes_is_one_frame_use(self):
        collected = material([original(aligned=True)])
        first = collected.rows[0]
        second = {**first, "rowKey": "other-scope", "side": "B"}
        links, uses = lab._event_links(collected, [first, second])
        self.assertEqual(len(links), 2)
        self.assertEqual(list(uses.values()), [1])

    def test_compact_dual_frames_match_relative_teams_rounding_and_uncertainty(self):
        scene = original()
        for name in ("beforeDots", "afterDots"):
            scene[name][0]["meter_x"] += .003
            scene[name].append({"id": "uncertain", "teamSide": "away", "meter_x": 39.8, "meter_y": 17,
                                "number": "44", "needs_check": True})
        state = compact_dual(scene)
        scene["rows"][0]["DualState"] = json.dumps(state)
        scene["logs"][0] += " | DualState: " + json.dumps(state)
        result = self.load(material([scene]))
        event, = result["events"]
        self.assertEqual(event["pc_state"], "independent_frames")
        self.assertEqual(event["pc_delta"], -.1548)
        self.assertEqual(event["observation"]["frame_counts"]["before"], {"home": 3, "away": 3})
        self.assertEqual(result["diagnostics"]["pc_frame_source_event_dual_state"], 1)

    def test_original_persisted_dual_pair_is_admitted_without_reconstructed_scene_dots(self):
        scene = original()
        state = compact_dual(scene)
        scene["logs"][0] += " | DualState: " + json.dumps(state)
        scene.pop("beforeDots")
        scene.pop("afterDots")
        result = self.load(material([scene]))
        event, = result["events"]
        self.assertEqual(event["pc_state"], "independent_frames")
        self.assertEqual(result["diagnostics"]["pc_frame_source_event_dual_state"], 1)

    def test_dual_frame_disagreement_blocks_pc_even_with_alignment_marker(self):
        scene = original(aligned=True)
        state = compact_dual(scene)
        state["after"][0]["meter_x"] = 14
        scene["rows"][0]["DualState"] = json.dumps(state)
        result = self.load(material([scene]))
        event, = result["events"]
        self.assertNotIn("pc_delta", event)
        self.assertEqual(result["diagnostics"]["pc_frame_source_conflicting_dual_frames"], 1)

    def test_team_press_uses_regional_pc_without_creating_an_axis_actor(self):
        scene = original("Press", jersey="", aligned=True)
        result = material([scene])
        with patch.object(validation, "collect", return_value=result):
            replay = lab.load_lab_source(None, None, fetcher=lambda _: {}, actor_key=str)
        event, = replay["events"]
        self.assertFalse(event["profile_bound"])
        self.assertTrue(event["press_pc_region_verified"])
        self.assertFalse(event["pc_same_point"])
        self.assertEqual(event["pc_state"], "independent_frames")
        self.assertNotIn("press_actor_verified", event)
        state = compact_dual(scene)
        expected = lab._press_region_pitch_control(state, (25.36, 55.42), (2.70, 42.79))
        self.assertEqual((event["pc_before"], event["pc_after"], event["press_pc_delta"]), expected)

    def test_keeper_sweep_requires_verified_position_and_outside_own_penalty_area(self):
        scene = original("Intercept")
        scene["logs"][0] = scene["logs"][0].replace("Pos(2.70, 42.79)", "Pos(83, 34)")
        keeper = [{"playerId": "901", "jerseyNumber": 9, "positionSlot": "GK"}]
        source = self.load(material([scene], roster=keeper))
        sweep, = source["events"]
        self.assertEqual(sweep["candidate_axis_context"], ["gk_sweep"])
        self.assertNotIn("axis_context", sweep)
        replay = compare(source)
        self.assertEqual(replay["baseline"]["distributions"]["axes"]["GK3"]["observedCount"], 0)
        self.assertEqual(replay["candidate"]["distributions"]["axes"]["GK3"]["observedCount"], 1)
        forward, = self.load(material([scene]))["events"]
        self.assertNotIn("candidate_axis_context", forward)
        scene["logs"][0] = scene["logs"][0].replace("Pos(83, 34)", "Pos(99, 34)")
        inside, = self.load(material([scene], roster=keeper))["events"]
        self.assertNotIn("candidate_axis_context", inside)
        scene["rows"][0].update(EndX=83, EndY=34)
        conflict = self.load(material([scene], roster=keeper))
        self.assertNotIn("candidate_axis_context", conflict["events"][0])
        self.assertTrue(conflict["events"][0]["candidate_coverage_geometry_conflict"])
        self.assertEqual(conflict["diagnostics"]["candidate_axis_geometry_conflict"], 1)

    def test_claim_path_and_contact_require_original_event_evidence(self):
        catch = original("Catching")
        broken = deepcopy(catch)
        broken["rows"][0].update(EndX=30, EndY=34)
        cutout = original("Cutout")
        contact = original("Cutout", tags="Success, Physical Contact")
        tackle = original("Tackle")
        tackle["rows"][0]["ContactContestVerified"] = True
        mixed = self.load(material([catch, broken, cutout, contact, tackle]))["events"]
        self.assertEqual([event.get("candidate_coverage_claim_path_verified") for event in mixed],
                         [True, None, None, None, None])
        self.assertEqual([event.get("candidate_contact_contest_verified") for event in mixed],
                         [None, None, None, True, True])

    def test_axis_context_reads_original_aerial_and_spatial_markers(self):
        aerial = original("Duel", tags="Success, Aerial")
        acquisition = original("Acquisition")
        acquisition["logs"][0] = acquisition["logs"][0].replace("Pos(2.70, 42.79)", "Pos(78, 34)")
        run = original("Penetration")
        foul = original("Be Fouled")
        events = self.load(material([aerial, acquisition, run, foul]))["events"]
        self.assertEqual([row["candidate_axis_context"] for row in events],
                         [["aerial_duel"], ["own_half"], ["attacking_move"], ["attacking_move"]])
        self.assertTrue(all("axis_context" not in row for row in events))

    def test_tagged_run_position_uses_bound_geometry_without_ball_progression(self):
        run = original("Penetration", tags="Success, Off-ball Run")
        run["rows"][0]["Coord"] = "Pos(57, 34)"
        run["logs"][0] = "2H | home | left | 00:05 | Pos(57, 34) | 9 Penetration | Pos(18, 34)"
        event, = self.load(material([run]))["events"]
        effect, = attacking_position_effects([event])
        self.assertEqual((effect["code"], effect["basis"], effect["actor_id"]),
                         ("OFF_BALL_RUN_POSITION", "runner_position_epv_gain", "anonymous-1"))
        self.assertEqual(effect["axis_context"], ["attacking_move"])
        self.assertGreater(effect["raw"], .005)
        self.assertNotIn("epv_delta", event)
        self.assertEqual(derive_actions(event, {}), [])

        missing_direction = deepcopy(run)
        missing_direction["rows"][0]["Direction"] = "right"
        conflict = deepcopy(run)
        conflict["rows"][0].update(EndX=30, EndY=34)
        untagged = deepcopy(run)
        untagged["rows"][0]["Tags"] = "Success"
        for original_row in (missing_direction, conflict, untagged):
            events = self.load(material([original_row]))["events"]
            self.assertEqual(attacking_position_effects(events), [])

    def test_successful_attacking_dribble_has_a_verified_mf_axis_gate(self):
        dribble = original("Dribble", tags="Success, Possession Retained")
        dribble["rows"][0]["Coord"] = "Pos(57, 34)"
        dribble["logs"][0] = "2H | home | left | 00:05 | Pos(57, 34) | 9 Dribble | Pos(18, 34)"
        roster = [{"playerId": "901", "jerseyNumber": 9, "positionSlot": "CM"}]

        def load_one(scene, epv):
            collected = material([scene], roster=roster)
            collected.rows[0]["fpcCurrent"]["epv"] = epv
            return self.load(collected)["events"][0]

        event = load_one(dribble, .028)
        self.assertIn("verified_attacking_carry", event["candidate_axis_context"])
        self.assertNotIn("verified_attacking_carry", load_one(dribble, -.014).get("candidate_axis_context", ()))
        dribble["rows"][0]["Tags"] = "Success, Possession Lost"
        self.assertNotIn("verified_attacking_carry", load_one(dribble, .028).get("candidate_axis_context", ()))

    def test_team_press_adds_axis_only_attribution_to_closers_in_selected_scope(self):
        scene = pressure_scene()
        scene["rows"][0]["DualState"] = json.dumps(compact_dual(scene))
        roster = [{"playerId": str(901 + index), "jerseyNumber": jersey, "positionSlot": pos}
                  for index, (jersey, pos) in enumerate(((9, "CM"), (8, "CB"), (7, "ST")))]
        source = self.load(material([scene], roster=roster))
        self.assertEqual(source["events"], [])
        assigned = source["candidate_axis_only_events"]
        self.assertEqual({row["actor_id"] for row in assigned}, {"anonymous-1", "anonymous-2"})
        self.assertEqual({row["event_id"] for row in assigned}, {source["published"]["events"][0]["event_id"]})
        for row in assigned:
            self.assertTrue(row["press_actor_verified"])
            self.assertEqual(row["axis_context"], ["cooperative_defence", "verified_individual_press"])
            self.assertGreater(row["opponent_epv_drop"], 0)
            self.assertEqual(row["candidate_press_attribution"]["basis"], "event_bound_ball_path_closure")
            self.assertNotIn("observation", row)
        self.assertEqual(source["diagnostics"]["candidate_axis_only_press_observations"], 2)
        replay = compare(source)
        original_axes = replay["baseline"]["distributions"]["axes"]
        candidate_axes = replay["candidate"]["distributions"]["axes"]
        for axis in ("MF6", "DF2"):
            self.assertEqual(original_axes[axis]["observedCount"], 0)
            self.assertEqual(candidate_axes[axis]["observedCount"], 1)
        self.assertEqual(replay["baseline"]["distributions"]["actions"], replay["candidate"]["distributions"]["actions"])
        collected = material([scene], roster=roster)
        with patch.object(validation, "collect", return_value=collected):
            full = lab.load_lab_source(None, None, fetcher=lambda _: {}, actor_key=str)
        self.assertEqual(len(full["events"]), 1)
        self.assertFalse(full["events"][0]["profile_bound"])
        self.assertNotIn("press_actor_verified", full["events"][0])
        self.assertEqual(len(full["candidate_axis_only_events"]), 2)

    def test_identity_conflict_cannot_turn_team_pressure_into_individual_evidence(self):
        scene = pressure_scene()
        row_state = compact_dual(scene)
        logged_state = deepcopy(row_state)
        logged_state["after"][0]["number"], logged_state["after"][1]["number"] = "8", "9"
        scene["rows"][0]["DualState"] = json.dumps(row_state)
        scene["logs"][0] += " | DualState: " + json.dumps(logged_state)
        source = self.load(material([scene]))
        self.assertEqual(source["candidate_axis_only_events"], [])
        self.assertEqual(source["diagnostics"]["candidate_axis_team_press_unattributed"], 1)

    def test_team_press_diagnostics_distinguish_invalid_frames_path_and_unmapped_closer(self):
        base = pressure_scene()
        missing = {**base, "afterDots": []}
        insufficient = {**base, "afterDots": [dot for dot in base["afterDots"] if dot["id"] != "away-9"]}
        unchanged = {**base, "afterDots": base["beforeDots"]}
        unaligned = deepcopy(base)
        unaligned["rows"][0]["PcEventAligned"] = False
        pathless = {**base, "logs": [base["logs"][0].replace(" | Pos(52, 34)", "")]}
        unmapped = [{"playerId": "901", "jerseyNumber": 7, "positionSlot": "CM"}]
        cases = {"missing_frames": ([missing], None), "insufficient_tags": ([insufficient], None),
                 "unchanged_frames": ([unchanged], None), "shared_frames": ([base, base], None),
                 "unverified_event_alignment": ([unaligned], None), "ball_path_unavailable": ([pathless], None),
                 "closer_not_on_roster": ([base], unmapped)}
        for issue, (scenes, roster) in cases.items():
            with self.subTest(issue=issue):
                source = self.load(material(scenes, roster=roster))
                self.assertEqual(source["candidate_axis_only_events"], [])
                self.assertEqual(source["diagnostics"]["candidate_axis_team_press_unattributed"], len(scenes))
                self.assertEqual(source["diagnostics"]["candidate_axis_team_press_" + issue], len(scenes))

    def test_mf3_diagnostic_uses_measured_start_and_change_only(self):
        roster = [{"playerId": "901", "jerseyNumber": 9, "positionSlot": "CM"}]
        cases = [(True, (-.2, .3), "verified_escape"), (True, (.2, .3), "already_nonnegative"),
                 (True, (-.2, -.2), "no_positive_pc_change"), (False, (-.2, .3), "unverified_event_alignment")]
        for aligned, measured, reason in cases:
            with self.subTest(reason=reason):
                scene = original("Pass", aligned=aligned)
                with patch.object(lab, "_positional_pc", return_value=measured):
                    source = self.load(material([scene], roster=roster))
                self.assertEqual(source["diagnostics"]["candidate_axis_mf3_considered"], 1)
                self.assertEqual(source["diagnostics"]["candidate_axis_mf3_" + reason], 1)
                replay = compare(source)
                expected = int(reason == "verified_escape")
                self.assertEqual(replay["candidate"]["distributions"]["axes"]["MF3"]["observedCount"], expected)

    def test_one_duplicated_point_does_not_count_as_two_cooperating_closers(self):
        roster = [{"playerId": "901", "jerseyNumber": 9, "positionSlot": "CM"},
                  {"playerId": "902", "jerseyNumber": 8, "positionSlot": "CB"}]
        for duplicate in (("id",), ("meter_x", "meter_y")):
            with self.subTest(duplicate=duplicate):
                scene = pressure_scene()
                for frame_name in ("beforeDots", "afterDots"):
                    first, second, *_ = scene[frame_name]
                    second.update({key: first[key] for key in duplicate})
                result = self.load(material([scene], roster=roster))
                self.assertEqual(result["candidate_axis_only_events"], [])

    def test_press_path_fallback_preserves_explicit_opponent_epv_pair(self):
        scene = pressure_scene()
        scene["rows"][0].update(OpponentEpvBefore=.15, OpponentEpvAfter=.24)
        source = self.load(material([scene]))
        event, = source["candidate_axis_only_events"]
        self.assertEqual((event["opponent_epv_before"], event["opponent_epv_after"]), (.15, .24))
        self.assertNotIn("opponent_epv_drop", event)

    def test_interception_needs_two_verified_closers_for_cooperation_and_no_successor(self):
        scene = pressure_scene("Intercept", "9")
        together, = self.load(material([scene]))["events"]
        self.assertEqual(together["candidate_axis_context"], ["cooperative_defence", "press_sequence"])
        scene["afterDots"][1]["needsCheck"] = True
        individual, = self.load(material([scene]))["events"]
        self.assertEqual(individual["candidate_axis_context"], ["press_sequence"])
        shared = self.load(material([scene, deepcopy(scene)]))["events"]
        self.assertTrue(all("candidate_axis_context" not in row for row in shared))

    def test_same_event_defensive_closer_only_fills_df2_in_the_coverage_pilot(self):
        roster = [{"playerId": str(910 - jersey), "jerseyNumber": jersey, "positionSlot": "CB"}
                  for jersey in (9, 8, 7)]
        scene = pressure_scene("Intercept", "9")
        scene["rows"][0].update(OpponentEpvBefore=.16, OpponentEpvAfter=.03)
        second = deepcopy(scene)
        second["afterDots"][3]["meter_y"] += 1
        source = self.load(material([scene, second], roster=roster))
        self.assertEqual([row["candidate_cooperative_defenders"] for row in source["events"]],
                         [["anonymous-2"], ["anonymous-2"]])
        self.assertEqual(source["diagnostics"]["candidate_axis_df2_verified_defender_attributions"], 2)

        previous = compare(source)
        pilot = compare(source, {"axisCoveragePilot": True})
        self.assertEqual(pilot["published"], previous["published"])
        self.assertEqual(pilot["baseline"], previous["baseline"])
        self.assertEqual(pilot["candidate"]["events"], previous["candidate"]["events"])
        self.assertEqual(pilot["candidate"]["benchmark"], previous["candidate"]["benchmark"])

        def profiles(result):
            return {row["actorId"]: row for row in result["candidate"]["profiles"]}

        before, after = profiles(previous), profiles(pilot)
        self.assertEqual(after["anonymous-3"], before["anonymous-3"])
        companion = after["anonymous-2"]
        self.assertEqual(companion["axes"][:1] + companion["axes"][2:],
                         before["anonymous-2"]["axes"][:1] + before["anonymous-2"]["axes"][2:])
        axis = companion["axes"][1]
        self.assertEqual((axis["id"], axis["scoreBasis"], axis["evidenceCount"], axis["relatedEvidenceCount"]),
                         ("DF2", "RELATED", 0, 1))
        self.assertEqual(axis["relatedEvidence"][0]["actionId"], "VERIFIED_DEFENSIVE_COMPANION")
        self.assertTrue(axis["provisional"])
        self.assertFalse(axis["benchmarkEligible"])
        self.assertIsNone(companion["ovr"])

        for event in source["events"]:
            event.update(opponent_epv_before=.03, opponent_epv_after=.16, opponent_epv_gain_denied=0,
                         pc_before=.2, pc_after=.1, pc_delta=-.1)
        self.assertIsNone(profiles(compare(source, {"axisCoveragePilot": True}))["anonymous-2"]["axes"][1]["displayScore"])

        scene["afterDots"][1]["needsCheck"] = True
        uncertain, = self.load(material([scene], roster=roster))["events"]
        self.assertNotIn("candidate_cooperative_defenders", uncertain)

    def test_uncertain_number_stays_out_of_player_axes_and_published_join(self):
        collected = material([original(), original()])
        first, second = collected.rows
        first["fpcActionId"] = 11
        second["fpcActionId"] = 12
        collected.actions_by_clip[first["clipId"]] = [
            SimpleNamespace(id=11, extra={"needsCheck": True}), SimpleNamespace(id=12, extra={}),
        ]
        with patch.object(validation, "collect", return_value=collected):
            replay = lab.load_lab_source(None, None, fetcher=lambda _: {}, actor_key=str)
        uncertain, known = replay["events"]
        self.assertFalse(uncertain["profile_bound"])
        self.assertIsNone(uncertain["legacy_score"])
        self.assertIsNone(replay["published"]["events"][0]["actor_id"])
        self.assertTrue(known["profile_bound"])
        self.assertEqual(replay["diagnostics"]["fpc_actor_jersey_needs_check"], 1)

    def test_goalkeeper_delivery_uses_verified_opponent_progression_gain(self):
        scene = original("Catching")
        scene["logs"][0] = scene["logs"][0].replace("Pos(2.70, 42.79)", "Pos(78, 34)")
        collected = material([scene])
        collected.rows[0]["fpcCurrent"].update(actionCode="S14", epv=.012)
        event, = self.load(collected)["events"]
        self.assertEqual(event["claim_epv"], .012)
        self.assertGreater(event["opponent_epv_gain_denied"], 0)
        self.assertNotIn("opponent_epv_at_stop", event)

    def test_signed_roster_and_current_reception_xg_remain_explicit(self):
        lineup = [{"playerId": "901", "jerseyNumber": 9, "positionSlot": "ST", "name": "registered-private"},
                  {"playerId": "902", "jerseyNumber": 12, "positionSlot": "LW"}]
        context = {"status": "FOUND", "resolvedRequestId": 470, "teamSide": "home", "lineup": lineup,
                   "mappings": [{"userId": "901", "sourceJersey": 9, "jersey": 99, "status": "CONFIRMED"},
                                {"userId": "902", "sourceJersey": 12, "status": "CONFIRMED"}],
                   "radar": {"players": [{"userId": 901, "positionGroup": "FW", "bestRole": "Complete Forward",
                                          "radar": [{"axis": "결정력", "score": 61, "evidenceCount": 1}]}]}}
        events = [original("Pass", receiver=12), original("Pass", tags="Success, Key Pass", receiver=12)]
        result = self.load(material(events), context=context)
        regular, chance = result["events"]
        self.assertEqual([row["lineup_position"] for row in result["profiles"]], ["CENTRAL_FORWARD", "WIDE_FORWARD"])
        self.assertEqual(regular["epv_delta"], 0)
        self.assertEqual(regular["receiver_actor_id"], "anonymous-2")
        self.assertTrue(regular["candidate_coverage_path_verified"])
        self.assertNotIn("reception_xg", regular)
        self.assertNotIn("verified_reception_position_xg", regular)
        self.assertEqual(chance["reception_xg"], .11)
        self.assertEqual(chance["verified_reception_position_xg"], .11)
        effects = {row["basis"]: row for row in attacking_position_effects([regular, chance])
                   if row["code"] == "RECEPTION_POSITION"}
        self.assertEqual(set(effects), {"receipt_position_epv", "xg"})
        self.assertEqual(effects["receipt_position_epv"]["actor_id"], "anonymous-2")
        self.assertEqual(effects["receipt_position_epv"]["source_event_id"], regular["event_id"])
        self.assertEqual(derive_actions(regular, {}), [])
        self.assertEqual([effect["code"] for effect in derive_actions(chance, {})], ["G-PASS"])
        self.assertEqual(result["published"]["profiles"][0]["bestRole"], "Complete Forward")
        self.assertNotIn("registered-private", json.dumps(result))
        context["teamSide"] = "away"
        conflict = self.load(material(events), context=context)
        self.assertEqual(conflict["events"], [])
        self.assertEqual(conflict["diagnostics"]["roster_side_conflict"], 1)

    def test_pass_position_requires_verified_unique_receiver_and_geometry(self):
        lineup = [{"playerId": "901", "jerseyNumber": 9, "positionSlot": "ST"},
                  {"playerId": "902", "jerseyNumber": 12, "positionSlot": "LW"}]
        conflicted = original("Pass", receiver=12, tags="Success, Key Pass")
        conflicted["rows"][0].update(EndX=30, EndY=34)
        incomplete = original("Pass", receiver=12, tags="Fail")
        loose = original("Cross", receiver=12, tags="Success, Loose Ball")
        unassigned = original("Pass", receiver=88)
        results = self.load(material([conflicted, incomplete, loose, unassigned], roster=lineup))["events"]
        self.assertEqual(len(results), 4)
        self.assertTrue(results[0]["candidate_coverage_geometry_conflict"])
        self.assertTrue(all("candidate_coverage_path_verified" not in event for event in results))
        self.assertEqual(attacking_position_effects(results), [])

    def test_missing_slot_and_unconfirmed_attribution_do_not_create_players(self):
        context = {"status": "FOUND", "resolvedRequestId": 470,
                   "lineup": [{"playerId": "901", "jerseyNumber": 9, "positionSlot": "ST"},
                              {"playerId": "902", "jerseyNumber": 12, "positionSlot": "SUB"}],
                   "mappings": [{"userId": 901, "sourceJersey": 9, "status": "NEEDS_REVIEW"}]}
        result = self.load(material([original()]), context=context)
        self.assertEqual(len(result["profiles"]), 1)
        self.assertEqual(result["events"], [])
        self.assertEqual(result["published"]["events"][0]["join"], "matched")
        self.assertEqual(result["diagnostics"]["lineup_member_unresolved"], 1)

    def test_identity_diagnostics_partition_rows_without_changing_attribution(self):
        lineup = [{"playerId": "901", "positionSlot": "ST"},
                  {"playerId": "902", "positionSlot": "SUB"}]
        context = {"status": "FOUND", "resolvedRequestId": 470, "teamSide": "home", "lineup": lineup,
                   "mappings": [{"userId": 901, "sourceJersey": 9, "status": "CONFIRMED"},
                                {"userId": 901, "sourceJersey": 10, "status": "CONFIRMED"},
                                {"userId": 902, "sourceJersey": 10, "status": "CONFIRMED"},
                                {"userId": 901, "sourceJersey": 11, "status": "NEEDS_REVIEW"},
                                {"userId": 902, "sourceJersey": 12, "status": "AUTO"}]}
        scenes = [original(jersey=str(jersey)) for jersey in (9, 10, 11, 12, 13)]
        scenes.append(pressure_scene())
        collected = material(scenes)
        result = self.load(collected, context=context)
        binding = {key.removeprefix("profile_binding_"): count for key, count in result["diagnostics"].items()
                   if key.startswith("profile_binding_")}
        self.assertEqual(binding, {"current_rows": 6, "verified": 1, "jersey_mapping_ambiguous": 1,
                                   "jersey_mapping_needs_review": 1, "mapped_player_without_position": 1,
                                   "jersey_mapping_missing": 1, "team_press_without_jersey": 1})
        self.assertEqual(result["diagnostics"]["lineup_unresolved_no_position"], 1)
        self.assertEqual([row["profile_bound"] for row in result["events"]], [True])
        self.assertEqual(sum(row["actor_id"] is not None for row in result["published"]["events"]), 1)

    def test_custom_formation_slots_read_the_grid_row_and_wide_columns(self):
        slots = {"c0_2": "GOALKEEPER", "c1_0": "WIDE_DEFENDER", "c1_2": "CENTRAL_DEFENDER", "c2_4": "MIDFIELDER",
                 "c3_2": "MIDFIELDER", "c3_0": "WIDE_FORWARD", "c4_2": "CENTRAL_FORWARD", "c4_4": "WIDE_FORWARD"}
        lineup = [{"playerId": str(901 + index), "jerseyNumber": index + 1, "positionSlot": slot}
                  for index, slot in enumerate(slots)]
        context = {"status": "FOUND", "resolvedRequestId": 470, "teamSide": "home", "formation": "custom",
                   "lineup": lineup}
        result = self.load(material([original()]), context=context)
        self.assertEqual({row["lineup_slot"]: row["lineup_position"] for row in result["profiles"]}, slots)
        self.assertEqual({row["lineup_slot"]: row["position"] for row in result["profiles"]},
                         {"c0_2": "GK", "c1_0": "DF", "c1_2": "DF", "c2_4": "MF", "c3_2": "MF", "c3_0": "FW",
                          "c4_2": "FW", "c4_4": "FW"})
        self.assertEqual(result["diagnostics"]["roster_position_custom_slot"], len(slots))
        self.assertNotIn("lineup_unresolved_no_position", result["diagnostics"])

    def test_substitute_takes_the_profile_position_only_when_no_match_slot(self):
        lineup = [{"playerId": "901", "jerseyNumber": 9, "positionSlot": "ST"},
                  {"playerId": "902", "jerseyNumber": 12, "positionSlot": "SUB", "isSubstitute": True},
                  {"playerId": "903", "jerseyNumber": 14, "positionSlot": "SUB", "isSubstitute": True}]
        radar = {"players": [{"userId": 901, "positionGroup": "DF", "radar": []},
                             {"userId": 902, "positionGroup": "MF", "radar": []}]}
        context = {"status": "FOUND", "resolvedRequestId": 470, "teamSide": "home", "lineup": lineup,
                   "mappings": [{"userId": 902, "sourceJersey": 12, "status": "CONFIRMED"}], "radar": radar}
        result = self.load(material([original(jersey="12")]), context=context)
        profiles = {row["actor_id"]: row for row in result["profiles"]}
        self.assertEqual(profiles["anonymous-1"]["position"], "FW")
        self.assertEqual(profiles["anonymous-1"]["lineup_position"], "CENTRAL_FORWARD")
        self.assertEqual(profiles["anonymous-2"]["position"], "MF")
        self.assertIsNone(profiles["anonymous-2"]["lineup_position"])
        self.assertEqual(profiles["anonymous-2"]["position_source"], "fineplay_profile_position")
        self.assertNotIn("anonymous-3", profiles)
        self.assertEqual(result["diagnostics"]["roster_position_profile_fallback"], 1)
        self.assertEqual(result["diagnostics"]["lineup_unresolved_no_position"], 1)
        self.assertEqual([(row["actor_id"], row["profile_bound"]) for row in result["events"]], [("anonymous-2", True)])

    def test_confirmed_mapping_outside_lineup_joins_with_profile_position(self):
        lineup = [{"playerId": "901", "jerseyNumber": 9, "positionSlot": "ST"}]
        radar = {"players": [{"userId": 904, "positionGroup": "DF", "radar": []},
                             {"userId": 905, "positionGroup": "MF", "radar": []}]}
        context = {"status": "FOUND", "resolvedRequestId": 470, "teamSide": "home", "lineup": lineup, "radar": radar,
                   "mappings": [{"userId": 901, "sourceJersey": 9, "status": "CONFIRMED"},
                                {"userId": 904, "sourceJersey": 4, "status": "CONFIRMED"},
                                {"userId": 905, "sourceJersey": 5, "status": "NEEDS_REVIEW"}]}
        result = self.load(material([original(jersey="4"), original(jersey="5")]), context=context)
        profiles = {row["actor_id"]: row for row in result["profiles"]}
        self.assertEqual(profiles["anonymous-4"]["position"], "DF")
        self.assertEqual(profiles["anonymous-4"]["position_source"], "fineplay_mapping_profile_position")
        self.assertNotIn("anonymous-5", profiles)
        self.assertEqual(result["diagnostics"]["roster_added_from_mapping"], 1)
        self.assertEqual([(row["actor_id"], row["profile_bound"]) for row in result["events"]], [("anonymous-4", True)])
        self.assertEqual([row["source"] for row in result["published"]["profiles"]], ["production_request_radar"])

    def test_block_uses_xg_for_shot_and_epv_for_other_deliveries(self):
        exported = material([original("Block"), original("Block", tags="Success, Incoming Shot"),
                             original("Block", tags="Success, Incoming Cross"),
                             original("Block", tags="Success, Incoming Shot, Incoming Pass"), original("Block")])
        exported.rows[0]["fpcCurrent"]["xg"] = 0
        exported.rows[2]["fpcCurrent"]["xg"] = .14
        exported.rows[4]["fpcCurrent"]["xg"] = .22
        result = self.load(exported)
        delivery, shot_no_xg, cross, ambiguous, shot = result["events"]
        self.assertEqual(delivery["incoming_type"], "delivery")
        self.assertAlmostEqual(delivery["opponent_epv_at_stop"], .0063)
        self.assertNotIn("opponent_shot_xg", delivery)
        self.assertEqual(shot_no_xg["incoming_type"], "shot")
        self.assertNotIn("opponent_epv_at_stop", shot_no_xg)
        self.assertEqual(cross["incoming_type"], "cross")
        self.assertNotIn("opponent_shot_xg", cross)
        self.assertEqual(ambiguous["incoming_type"], "unknown")
        self.assertNotIn("opponent_epv_at_stop", ambiguous)
        self.assertEqual(shot["incoming_type"], "shot")
        self.assertEqual(shot["opponent_shot_xg"], .22)
        self.assertNotIn("opponent_epv_at_stop", shot)
        self.assertEqual(result["diagnostics"]["block_incoming_type_conflict"], 1)
        self.assertEqual(result["diagnostics"]["block_xg_with_explicit_delivery"], 1)

    def test_invalid_batch_is_rejected_before_source_query(self):
        with patch.object(validation, "collect") as collect:
            with self.assertRaises(validation.ValidationInputError):
                lab.load_lab_source(None, [True], fetcher=lambda _: {}, actor_key=str)
        collect.assert_not_called()

    def test_all_scopes_use_all_linked_targets_and_event_only_original_evidence(self):
        collected = material([original(), original("Press", jersey="", direction="left"), original("Block")])
        linked = collected.scopes[0]
        empty = [validation.Scope(SimpleNamespace(id=f"fixture-{i}", job_metadata={}), None, i, str(i), lambda _: True)
                 for i in range(1, 56)]
        # In a standalone job the unlinked team's scope can share an original clip with its linked view.
        unlinked = validation.Scope(linked.job, "away", None, None, lambda _: True)
        collected.scopes = [linked, unlinked, *empty]
        first, press, mismatch = collected.rows
        mismatch.update(join="mismatch", issues=["ACTION_CODE_MISMATCH"])
        press.update(side="away", requestId=None, join="fpcOnly", issues=["NO_REQUEST_LINK"], published=None)
        collected.rows.append({**first, "rowKey": "other-scope-same-original", "side": "away", "requestId": None,
                               "join": "fpcOnly", "issues": ["NO_REQUEST_LINK"], "published": None})
        context_calls = []

        def context_fetcher(targets):
            context_calls.append(targets)
            return {}

        with patch.object(validation, "collect", return_value=collected) as collect:
            result = lab.load_lab_source(None, None, fetcher=lambda _: {}, actor_key=lambda value: "opaque:" + value,
                                         context_fetcher=context_fetcher)
        self.assertEqual(collect.call_args.args[1].request_ids, [])
        self.assertEqual([len(chunk) for chunk in context_calls], [50, 6])
        self.assertEqual({target for chunk in context_calls for target in chunk}, {"470", *map(str, range(1, 56))})
        summary = result["summary"]
        self.assertEqual(summary["linkedRequestCount"], 56)
        self.assertEqual(summary["fpcMatchCount"], 56)
        self.assertEqual(summary["fpcMatchesWithActions"], 1)
        self.assertEqual(summary["fpcScopeCount"], 57)
        self.assertEqual(summary["fpcScopesWithActions"], 2)
        self.assertEqual(summary["unlinkedScopeCount"], 1)
        self.assertEqual(summary["replayEventCount"], 3)
        self.assertEqual(summary["eventOnlyCount"], 1)
        self.assertEqual(summary["unlinkedReplayEventCount"], 1)
        self.assertEqual(summary["profileCount"], 1)
        self.assertEqual(summary["sourceRowCount"], 4)
        self.assertEqual(result["diagnostics"]["profile_binding_current_rows"], 4)
        self.assertEqual(result["diagnostics"]["profile_binding_no_request_link"], 2)
        self.assertEqual(result["diagnostics"]["profile_binding_verified"], 2)
        self.assertEqual(result["diagnostics"]["duplicate_fpc_scope_action"], 1)
        self.assertEqual(result["diagnostics"]["fpc_event_without_comparable_published"], 1)
        tackle, press, block = result["events"]
        self.assertTrue(tackle["profile_bound"])
        self.assertEqual(press["actor_id"], "opaque:fpc-event-only:fp-470:home:team-press")
        self.assertEqual(press["match_id"], "fpc:fp-470:away")
        self.assertFalse(press["profile_bound"])
        self.assertNotIn("frames", press["observation"])
        self.assertTrue(block["profile_bound"])
        self.assertIsNone(block["legacy_score"])

    def test_all_scopes_reject_capacity_excess_instead_of_using_prefix(self):
        collected = material([original(), original("Pass")])
        with patch.object(validation, "collect", return_value=collected), patch.object(lab, "MAX_ALL_EVENTS", 1):
            with self.assertRaisesRegex(validation.ValidationInputError, "2 rows.*1-row capacity"):
                lab.load_lab_source(None, None, fetcher=lambda _: {}, actor_key=str)


class PublishedSourceTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(validation, "_CACHE", {}))
        self.enterContext(patch.object(validation, "_cache_seconds", return_value=60.0))
        job = SimpleNamespace(id="fp-470", job_metadata={})
        alias = SimpleNamespace(id="fp-linked-again", job_metadata={})
        unlinked = SimpleNamespace(id="local-clip-job", job_metadata={})
        scopes = [validation.Scope(job, "B", 470, "470:B", lambda _: True),
                  validation.Scope(alias, None, 9470, "9470", lambda _: True),
                  validation.Scope(unlinked, "home", None, None, lambda _: True)]
        self.load_scopes = self.enterContext(patch.object(validation, "_load_scopes", return_value=scopes))
        self.calls = []
        actions = [{"seq": 1, "actionCode": "P1", "xfpScore": 0, "xg": 0.0, "playerName": "private name"},
                   {"seq": None, "actionCode": "P1", "xfpScore": 100, "pc": -.25},
                   {"seq": None, "actionCode": "P1", "xfpScore": None, "xrc": .12}]
        self.result = {
            "470:B": {"status": "FOUND", "resolvedRequestId": 9470, "requestStatus": "DONE",
                      "clips": [{"clipKey": "backend-only-clip:B", "fpcClipKey": "unmatched-fpc-clip", "actions": actions,
                                 "videoUrl": "private-media-url"},
                                {"clipKey": "display", "displayOnly": True, "actions": [{"xfpScore": 75}]}]},
            "580": {"status": "FOUND", "resolvedRequestId": 580, "requestStatus": "DONE",
                    "clips": [{"clipKey": "backend-only", "actions": [{"seq": 1, "actionCode": "G1", "xfpScore": 80}]}]},
        }
        self.result["9470"] = self.result["470:B"]

    def fetch(self, targets):
        self.calls.append(targets)
        return {target: self.result[target] for target in targets if target in self.result}

    def test_whole_published_ledger_includes_backend_only_and_excludes_scope_duplicates(self):
        result = lab.load_lab_published(None, fetcher=self.fetch, backend_request_ids=[9470, 580, 580], limit=2)
        self.assertEqual(self.calls, [["470:B", "9470"], ["580"]])
        stats = result["summary"]
        self.assertEqual(stats["backendInventoryStatus"], "AVAILABLE")
        self.assertEqual(stats["backendInventoryCount"], 2)
        self.assertEqual(stats["fpcScopeCount"], 3)
        self.assertEqual(stats["publishedRequestsWithActions"], 2)
        self.assertEqual(stats["publishedActionCount"], 4)
        self.assertEqual(stats["scoredActionCount"], 3)
        self.assertEqual(stats["unscoredActionCount"], 1)
        self.assertEqual(stats["score"]["min"], 0)
        self.assertEqual(stats["score"]["median"], 80)
        self.assertEqual(stats["score"]["max"], 100)
        self.assertEqual(sum(stats["score"]["bins"]), 3)
        self.assertEqual(stats["score"]["bins"][0], 1)
        self.assertEqual(stats["score"]["bins"][-1], 1)
        density = stats["score"]["density"]
        self.assertEqual(len(density), len(stats["densityScores"]))
        self.assertAlmostEqual((sum(density) - (density[0] + density[-1]) / 2) * .5, 1, places=6)
        self.assertEqual(stats["byActionCode"]["P1"]["actionCount"], 3)
        self.assertEqual(stats["byActionCode"]["P1"]["count"], 2)
        groups = {group["target"]: group for group in result["groups"]}
        self.assertTrue(groups["470:B"]["countedInAggregate"])
        self.assertFalse(groups["9470"]["countedInAggregate"])
        self.assertEqual(groups["470:B"]["displayOnlyClipCount"], 1)
        self.assertEqual(groups["580"]["jobId"], None)
        self.assertEqual(groups[None]["status"], "NO_REQUEST_LINK")
        self.assertIsNotNone(result["nextCursor"])
        second = lab.load_lab_published(None, fetcher=self.fetch, backend_request_ids=[580, 9470],
                                       limit=2, cursor=result["nextCursor"])
        self.assertEqual(second["summary"], result["summary"])
        received = result["events"] + second["events"]
        self.assertEqual(len(received), 4)
        self.assertEqual(sorted(a["published"]["xfpScore"] for a in received if a["published"]["xfpScore"] is not None),
                         [0, 80, 100])
        self.assertNotIn("private name", json.dumps(result))
        self.assertNotIn("private-media-url", json.dumps(result))

    def test_explicit_backend_request_and_overview_with_no_details(self):
        self.load_scopes.return_value = []
        data = lab.load_lab_published(None, [580], fetcher=self.fetch, limit=0, backend_request_ids=[9470])
        self.assertEqual(self.calls, [["580"]])
        self.assertEqual(data["events"], [])
        self.assertIsNone(data["nextCursor"])
        self.assertEqual(data["summary"]["backendInventoryStatus"], "FILTERED")
        self.assertEqual(data["summary"]["scoredActionCount"], 1)
        self.assertEqual(data["groups"][0]["jobId"], None)

    def test_fresh_read_bypasses_previous_cache(self):
        first = lab.load_lab_published(None, fetcher=self.fetch, fresh_published=False)
        self.result = deepcopy(self.result)
        self.result["470:B"]["clips"][0]["actions"][0]["xfpScore"] = 42
        reused = lab.load_lab_published(None, fetcher=self.fetch, fresh_published=False)
        refreshed = lab.load_lab_published(None, fetcher=self.fetch, fresh_published=True)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(first["summary"]["score"]["min"], 0)
        self.assertEqual(reused["summary"]["score"]["min"], 0)
        self.assertEqual(refreshed["summary"]["score"]["min"], 42)
        self.assertEqual(refreshed["summary"]["backendInventoryStatus"], "UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
