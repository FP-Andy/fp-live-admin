"""Read an xFP Lab sample without changing tagging or published FinePlay results."""
from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from math import dist, isfinite
from typing import Any

from sqlalchemy.orm import Session

from . import fineplay_scrimmage, xfp_validation as validation
from .fineplay_fpa import _parse_coord, base_action_name
from .fpa import (
    DEFENSE_CENTRALITY_FLOOR,
    FIELD_H,
    FIELD_W,
    _decode_dual_pitch_state,
    _epv_state_value,
    _pitch_control_at,
    _point_team_side,
    _press_region_pitch_control,
    _reception_chance_xg,
)
from .xfp_lab_axis_evidence import (
    PRESS_RECOVERIES,
    PRESS_TRACKED_EVENTS,
    location_context,
    pressure_closers,
    pressure_opponent_epv_drop,
)
from .xfp_lab_engine.actions import measured_pc, positive
from .xfp_lab_engine.distributions import DENSITY_STEP, score_density

log = logging.getLogger(__name__)
ContextFetcher = Callable[[list[str]], dict[str, dict]]
MAX_REQUESTS = 50
MAX_EVENTS = 5000
MAX_ALL_EVENTS = 30_000
SIDES = {"home", "away"}
TRANSFERS = {"Pass", "Cross"}
MOVEMENTS = TRANSFERS | {"Dribble", "Breakthrough"}
INTERVENTIONS = {"Tackle", "Intercept", "Cutout", "Clear", "Block", "Duel", "Acquisition"}
CLAIMS = {"Catching", "Punching"}
STOP_CONTROL = INTERVENTIONS | CLAIMS | {"Save", "Press", "Penetration"}
SHOT_RESULT = {"goal": "goal", "on target": "on_target", "shot on target": "on_target",
               "blocked": "blocked", "blocked shot": "blocked", "off target": "off_target"}
LINEUP_SLOTS = {
    ("CENTRAL_FORWARD", "FW"): ("ST", "ST1", "ST2", "CF", "LF", "RF", "LS", "RS", "SS"),
    ("WIDE_FORWARD", "FW"): ("LW", "RW"),
    ("MIDFIELDER", "MF"): ("CM", "CM1", "CM2", "CM3", "LM", "RM", "LCM", "RCM", "DM", "DM1", "DM2",
                          "LDM", "RDM", "CDM", "CAM", "AM", "LAM", "RAM"),
    ("CENTRAL_DEFENDER", "DF"): ("CB", "CB1", "CB2", "CB3", "LCB", "RCB", "SW"),
    ("WIDE_DEFENDER", "DF"): ("LB", "RB", "WB", "LWB", "RWB"),
    ("GOALKEEPER", "GK"): ("GK",),
}
NAMED_POSITIONS = {slot: position for position, slots in LINEUP_SLOTS.items() for slot in (*slots, position[0])}
EVENT_ALIASES = {"Gain": "Acquisition", "Interception": "Intercept", "ThrowIn": "Throw-in"}
AXIS_FIELDS = ("axisId", "axis", "score", "evidenceCount", "status", "calibratedScore", "calibrationStatus",
               "calibrationVersion", "displayScore", "displayEvidenceCount", "displayConfidenceMultiplier", "displayScoreBasis")
VIDEO_FIELDS = ("clipStartSec", "clipEndSec", "actionStartSec", "actionEndSec", "timeSource", "playable",
                "unplayableReason", "consoleUrl")
PUBLISHED_SCORE_BINS = tuple(range(0, 101, 5))
PUBLISHED_DENSITY_SCORES = tuple(i * DENSITY_STEP for i in range(round(100 / DENSITY_STEP) + 1))
PUBLISHED_METRICS = ("xfpScore", "xfpPercentile", "xg", "xgot", "epv", "pc", "xrc", "startOffset", "endOffset")


def _mapping(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _records(value: Any) -> Iterable[dict]:
    return (item for item in value if isinstance(item, dict)) if isinstance(value, list) else ()


def _number(value: Any, minimum: float, maximum: float) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) and minimum <= result <= maximum else None


def _account(row: dict) -> str | None:
    value = str(row.get("userId") or row.get("playerId") or "").strip()
    return value.lstrip("0") if value.isdecimal() and value.lstrip("0") else None


def _side(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    return text if text in SIDES else None


def _custom_slot_position(label: str) -> tuple[str, str] | None:
    """FinePlay custom formation slot c{row}_{col}: 5x5 grid, row 0 GK to row 4 forwards, columns 0 and 4 are wide."""
    custom = re.fullmatch(r"C([0-4])_([0-4])", label)
    if not custom:
        return None
    row, column = map(int, custom.groups())
    wide = column in (0, 4)
    role = ("GOALKEEPER", "WIDE_DEFENDER" if wide else "CENTRAL_DEFENDER", "MIDFIELDER",
            "WIDE_FORWARD" if wide else "MIDFIELDER", "WIDE_FORWARD" if wide else "CENTRAL_FORWARD")[row]
    return NAMED_POSITIONS[role]


def _submitted_position(slot: Any, formation: Any) -> tuple[str, str] | None:
    label = str(slot or "").strip().upper()
    if label in NAMED_POSITIONS:
        return NAMED_POSITIONS[label]
    if custom := _custom_slot_position(label):
        return custom
    generated = re.fullmatch(r"PLAYER_([0-4])_([0-4])", label)
    layout = re.fullmatch(r"([1-5](?:-[1-5]){1,4})(?:\s+(.+))?", str(formation or "").strip())
    if not generated or not layout:
        return None
    row, column = map(int, generated.groups())
    lines = list(map(int, layout[1].split("-")))
    if sum(lines) != 10 or row >= len(lines) or column >= lines[row]:
        return None
    width = lines[row]
    wide = column in (0, width - 1)
    if row == 0 and width in (3, 4, 5):
        role = "WIDE_DEFENDER" if width >= 4 and wide else "CENTRAL_DEFENDER"
    elif row == len(lines) - 1 and width in (1, 2, 3, 4):
        role = "WIDE_FORWARD" if width >= 3 and wide else "CENTRAL_FORWARD"
    elif 0 < row < len(lines) - 1:
        role = "WIDE_DEFENDER" if len(lines) == 3 and width == 4 and wide and "윙백형" in (layout[2] or "") else "MIDFIELDER"
    else:
        return None
    return NAMED_POSITIONS[role]


def _scope_lineup(scope: validation.Scope) -> tuple[Any, Any, str | None]:
    metadata = _mapping(scope.job.job_metadata)
    manifest = _mapping(metadata.get("manifest"))
    own = _side(_mapping(metadata.get("fpa_link")).get("our_side"))
    if scope.side in SIDES:
        link = _mapping(_mapping(metadata.get("links")).get(scope.side))
        return link.get("lineup"), link.get("formation"), scope.side
    if scope.side == "B":
        opposite = "away" if own == "home" else "home" if own == "away" else None
        return fineplay_scrimmage.bundle_lineup(metadata, "B"), manifest.get("opponentFormation"), opposite
    return manifest.get("lineup"), manifest.get("formation"), own


def _context(fetcher: ContextFetcher | None, targets: list[str]) -> dict[str, dict]:
    if not fetcher:
        return {}
    result = {}
    for offset in range(0, len(targets), validation.BACKEND_BATCH):
        group = targets[offset:offset + validation.BACKEND_BATCH]
        try:
            fetched = _mapping(fetcher(group))
        except Exception as error:
            log.warning("[xfp-lab] request context unavailable: %s", type(error).__name__)
            continue
        result.update((key, _mapping(fetched.get(key))) for key in group)
    return result


def _profile_positions(official) -> dict[str, str]:
    """FinePlay profile position group per account, read from the published request radar."""
    radar = official.get("radar")
    players = list(_records(radar.get("players") if isinstance(radar, dict) else None))
    counts = Counter(_account(player) for player in players)
    return {account: player["positionGroup"] for player in players
            if (account := _account(player)) and counts[account] == 1
            and player.get("positionGroup") in {"FW", "MF", "DF", "GK"}}


def _roster(scope, official, match_id, physical_match_key, actor_key, diagnostics):
    captured, formation, side = _scope_lineup(scope)
    official_side = _side(official.get("teamSide"))
    if own_side_mismatch := (official_side and side and official_side != side):
        diagnostics["roster_side_conflict"] += 1
    own_side = None if own_side_mismatch else official_side or side
    submitted = official.get("lineup")
    source = "fineplay_lineup" if isinstance(submitted, list) else "fpc_submitted_manifest"
    if source == "fineplay_lineup":
        formation = official.get("formation") or formation
    else:
        submitted = captured
    raw_lineup = list(_records(submitted))
    accounts = Counter(_account(player) for player in raw_lineup)
    profile_positions = _profile_positions(official)
    roster, original_jerseys = {}, {}

    def add(account, group, lineup_position, lineup_slot, position_source, substitute):
        key = actor_key(account)
        roster[account] = {"match_id": match_id, "actor_id": key, "player_key": key, "position": group,
                           "request_id": scope.request_id, "physical_match_key": physical_match_key,
                           "lineup_position": lineup_position, "lineup_slot": lineup_slot,
                           "position_source": position_source, "is_substitute": substitute}

    for player in raw_lineup:
        account = _account(player)
        position = _submitted_position(player.get("positionSlot"), formation)
        # A substitute or an unreadable slot has no match position; FinePlay's profile position fills only that gap.
        fallback = None if position or not account else profile_positions.get(account)
        if player.get("manualAdded") or player.get("isUnknown"):
            unresolved = "manual_or_unknown"
        elif not account:
            unresolved = "no_account"
        elif accounts[account] != 1:
            unresolved = "ambiguous_account"
        elif not position and not fallback:
            unresolved = "no_position"
        else:
            unresolved = None
        if unresolved:
            diagnostics["lineup_member_unresolved"] += 1
            diagnostics["lineup_unresolved_" + unresolved] += 1
            continue
        if position:
            if _custom_slot_position(str(player.get("positionSlot") or "").strip().upper()):
                diagnostics["roster_position_custom_slot"] += 1
            add(account, position[1], position[0], player.get("positionSlot"), source, player.get("isSubstitute") is True)
        else:
            diagnostics["roster_position_profile_fallback"] += 1
            add(account, fallback, None, player.get("positionSlot"), "fineplay_profile_position",
                player.get("isSubstitute") is True)
        original_jerseys[account] = validation._norm_jersey(player.get("jerseyNumber"))

    # FinePlay mappings decide who played; a confirmed member outside the submitted lineup keeps the profile position.
    for entry in _records(official.get("mappings") if isinstance(official.get("mappings"), list) else None):
        account = _account(entry)
        if (account and account not in accounts and account not in roster and account in profile_positions
                and entry.get("status") in {"AUTO", "CONFIRMED"} and not entry.get("needsReview")):
            diagnostics["roster_added_from_mapping"] += 1
            add(account, profile_positions[account], None, None, "fineplay_mapping_profile_position", False)

    raw_mappings = official.get("mappings")
    jersey_issues = {}
    if isinstance(raw_mappings, list):
        mappings = list(_records(raw_mappings))
        all_jerseys = Counter(validation._norm_jersey(entry.get("sourceJersey")) for entry in mappings)
        by_jersey = {}
        for entry in mappings:
            jersey = validation._norm_jersey(entry.get("sourceJersey"))
            if not jersey:
                continue
            account = _account(entry)
            if all_jerseys[jersey] != 1:
                jersey_issues[jersey] = "jersey_mapping_ambiguous"
            elif account is None or entry.get("status") not in {"AUTO", "CONFIRMED"} or entry.get("needsReview"):
                jersey_issues[jersey] = "jersey_mapping_needs_review"
            elif account not in roster:
                jersey_issues[jersey] = "mapped_player_without_position"
            else:
                by_jersey[jersey] = roster[account]
        mapping_source = "fineplay_mapping"
    else:
        all_jerseys = Counter(validation._norm_jersey(entry.get("jerseyNumber")) for entry in raw_lineup)
        by_jersey = {jersey: roster[account] for account, jersey in original_jerseys.items()
                     if jersey and all_jerseys[jersey] == 1}
        jersey_issues = {jersey: "jersey_mapping_ambiguous" if count > 1 else "mapped_player_without_position"
                         for jersey, count in all_jerseys.items() if jersey and jersey not in by_jersey}
        mapping_source = source
    if own_side is None:
        by_jersey = {}
        diagnostics["roster_team_side_missing"] += 1
    return roster, by_jersey, own_side, mapping_source, jersey_issues


def _published_radar(official, roster, diagnostics):
    radar = official.get("radar")
    players = list(_records(radar.get("players") if isinstance(radar, dict) else None))
    if not isinstance(radar, dict) or not isinstance(radar.get("players"), list):
        diagnostics["production_radar_unavailable"] += 1
        return []
    counts = Counter(_account(player) for player in players)
    result = []
    for player in players:
        account = _account(player)
        if account not in roster or counts[account] != 1:
            continue
        profile = roster[account]
        group = player.get("positionGroup")
        if group != profile["position"]:
            diagnostics["production_radar_position_mismatch"] += 1
            continue
        axes = [{field: axis[field] for field in AXIS_FIELDS if field in axis} for axis in _records(player.get("radar"))]
        result.append({**profile, "source": "production_request_radar", "bestRole": player.get("bestRole"),
                       "bestRoleScore": player.get("bestRoleScore"), "clipCount": player.get("clipCount"), "radar": axes})
    return result


def _point(x, y):
    x, y = _number(x, 0, FIELD_W), _number(y, 0, FIELD_H)
    return (x, y) if x is not None and y is not None else None


def _coordinate(value):
    parsed = _parse_coord(value)
    return _point(*parsed) if parsed else None


def _original_log(scene, index, physical_row, start):
    records = scene.get("logs")
    if not isinstance(records, list) or len(records) != len(scene.get("rows") or ()) or not 0 <= index < len(records):
        return None
    line = records[index]
    if not isinstance(line, str):
        return None
    parts = line.split(" | ")
    if len(parts) < 6 or _side(parts[1]) != _side(physical_row.get("Team")):
        return None
    actor = re.fullmatch(r"(?:(\d+) )?(.+?)(?: to (\d+))?", parts[5].strip())
    if not actor or validation._norm_jersey(actor[1]) != validation._norm_jersey(physical_row.get("Player")):
        return None
    if base_action_name(actor[2]) != base_action_name(physical_row.get("Action")):
        return None
    pos = _coordinate(parts[4])
    if pos is None or start is None or dist(pos, start) > .025:
        return None
    return {"half": parts[0].strip(), "direction": parts[2].strip().lower(), "time": parts[3],
            "end": _coordinate(parts[6]) if len(parts) > 6 and parts[6].startswith("Pos(") else None,
            "receiver": validation._norm_jersey(actor[3]),
            "dual": next((part.removeprefix("DualState: ") for part in parts[6:] if part.startswith("DualState: ")), None)}


def _original_geometry(row, scene, index, coordinates):
    start = _point(row.get("StartX"), row.get("StartY")) or _coordinate(row.get("Coord"))
    raw_log = _original_log(scene, index, row, start)
    parsed = raw_log or {}
    raw_direction = str(row.get("Direction") or "").lower()
    direction = raw_direction or parsed.get("direction")
    direction_conflict = bool(raw_direction and parsed.get("direction") and raw_direction != parsed["direction"])
    if direction_conflict or direction not in {"left", "right"}:
        direction = None
    half = str(row.get("Half") or "").strip() or parsed.get("half")
    if (row.get("Half") and parsed.get("half") and str(row["Half"]) != parsed["half"]) or half not in {"1H", "2H", "ET1", "ET2"}:
        half = None
    row_end, logged_end = _point(row.get("EndX"), row.get("EndY")), parsed.get("end")
    end_conflict = bool(row_end and logged_end and dist(row_end, logged_end) > .025)
    end = row_end or logged_end
    arrows = [a for a in _records(coordinates.get("passArrows")) if a.get("side") == "before" and a.get("rowIndex") == index]
    if len(arrows) == 1 and start is not None:
        a = arrows[0]
        coords = tuple(_number(a.get(key), 0, cap) for key, cap in
                       (("x1", FIELD_W * 10), ("y1", FIELD_H * 10), ("x2", FIELD_W * 10), ("y2", FIELD_H * 10)))
        if None not in coords:
            x1, y1, x2, y2 = coords
            if dist(start, (x1 / 10, FIELD_H - y1 / 10)) <= .025:
                end = end or (x2 / 10, FIELD_H - y2 / 10)
    receiver = validation._norm_jersey(row.get("Receiver"))
    if receiver and parsed.get("receiver") and receiver != parsed["receiver"]:
        receiver = None
    else:
        receiver = receiver or parsed.get("receiver")
    return {"start_xy": start, "end_xy": end, "attack_direction": direction, "half": half,
            "direction_source": "fpa_row" if direction and raw_direction else "bound_fpa_log" if direction else None,
            "original_time": _number(validation._parse_time(row.get("Time") or parsed.get("time")), 0, 86400),
            "receiver_jersey": receiver, "logged_dual_state": parsed.get("dual"), "axis_end_conflict": end_conflict}


def _frame(dots, team):
    points, ids = set(), set()
    for dot in _records(dots):
        if dot.get("ghost") or dot.get("needs_check") or dot.get("needsCheck"):
            continue
        side = _point_team_side(dot, team)
        xy = _point(dot.get("meter_x"), dot.get("meter_y"))
        dot_id = str(dot.get("id") or "").strip()
        if side and xy and (not dot_id or dot_id not in ids):
            # FPA's compact event log serializes positions with two decimal places.
            points.add((side, round(xy[0], 2), round(xy[1], 2)))
            if dot_id:
                ids.add(dot_id)
    return tuple(sorted(points))


def _event_frames(author_row, scene, logged_dual, team):
    """Bind a recorded pair to the exact event, preserving conflicts and older scene-only tags."""
    scene_pair = tuple(scene.get(name) for name in ("beforeDots", "afterDots"))
    frames = tuple(_frame(dots, team) for dots in scene_pair)
    pairs, tagged_pairs = [], []
    for value in (author_row.get("DualState"), logged_dual):
        if not value:
            continue
        state = _mapping(value if isinstance(value, dict) else _decode_dual_pitch_state(value))
        if state.get("schema") != "fpa_dual_pitch_state.v0.2" or _side(state.get("actor_team")) != team:
            return frames, "invalid_event_dual_state", ()
        pair = tuple(state.get(name) for name in ("before", "after"))
        tagged_pairs.append(pair)
        pairs.append(tuple(_frame(dots, team) for dots in pair))
    if pairs:
        event_frames = pairs[0]
        if any(pair != event_frames for pair in pairs) or any(
            scene_frame and event_frame and scene_frame != event_frame
            for scene_frame, event_frame in zip(frames, event_frames)
        ):
            return frames, "conflicting_dual_frames", ()
        if all(event_frames):
            return event_frames, "event_dual_state", (*tagged_pairs, scene_pair)
    if str(author_row.get("PcEventAligned") or "").lower() == "true":
        return frames, "event_alignment_marker", (scene_pair,)
    return frames, "scene_frames", ()


def _numbered_team_positions(dots, team):
    ids, locations = Counter(), Counter()
    candidates = []
    for dot in _records(dots):
        if dot.get("ghost"):
            continue
        dot_id = str(dot.get("id") or "").strip()
        if dot_id:
            ids[dot_id] += 1
        if _point_team_side(dot, team) != team:
            continue
        xy = _point(dot.get("meter_x"), dot.get("meter_y"))
        if xy is not None:
            xy = tuple(round(value, 2) for value in xy)
            locations[xy] += 1
        if jersey := validation._norm_jersey(dot.get("number")):
            candidates.append((jersey, xy, dot_id, dot.get("needs_check") or dot.get("needsCheck")))

    observed = defaultdict(list)
    for jersey, xy, dot_id, uncertain in candidates:
        ambiguous = locations[xy] != 1 or ids[dot_id] > 1
        observed[jersey].append(None if uncertain or ambiguous else xy)
    return observed


def _verified_team_positions(tagged_pairs, frame_index, team):
    numbered = [_numbered_team_positions(pair[frame_index], team) for pair in tagged_pairs]
    if not numbered:
        return {}
    return {jersey: row[0] for jersey, row in numbered[0].items()
            if len(row) == 1 and row[0] is not None
            and all(not alternative or alternative.get(jersey) == row for alternative in numbered[1:])}


def _df2_teammate_distances(tagged_pairs, team, actor_jersey, roster):
    before = _verified_team_positions(tagged_pairs, 0, team)
    if actor_jersey not in before:
        return []
    observed_jerseys = set().union(*(_numbered_team_positions(pair[0], team) for pair in tagged_pairs))
    aliases = Counter(roster[jersey]["actor_id"] for jersey in observed_jerseys if jersey in roster)
    actor_id = roster[actor_jersey]["actor_id"]
    if aliases[actor_id] != 1:
        return []
    distances = []
    for jersey, point in before.items():
        teammate = roster.get(jersey)
        if not teammate or teammate["position"] != "DF":
            continue
        teammate_id = teammate["actor_id"]
        if teammate_id != actor_id and aliases[teammate_id] == 1:
            distances.append({"actor_id": teammate_id, "distance_m": dist(before[actor_jersey], point)})
    return sorted(distances, key=lambda row: (row["distance_m"], row["actor_id"]))


def _tags(row):
    raw = row.get("tags")
    return [tag.strip() for tag in raw.split(",") if tag.strip()] if isinstance(raw, str) else []


def _outcome(kind, action, tags):
    labels = {tag.lower() for tag in tags}
    if kind == "Shot":
        observed = {SHOT_RESULT[value] for value in labels | {str(action or "").lower()} if value in SHOT_RESULT}
        if "goal" in observed:
            observed.discard("on_target")
        return observed.pop() if len(observed) == 1 else None
    failed = bool(labels & {"failure", "fail"})
    success = bool(labels & {"success", "retained", "possession retained"})
    if failed and success:
        return None
    if failed:
        return "failure"
    return "success" if success or kind == "Acquisition" else None


def _possession(tags):
    labels = {tag.lower() for tag in tags}
    states = {state for tag, state in (("ball out", "out"), ("possession lost", "lost"),
                                     ("loose ball", "loose_ball"), ("possession retained", "actor_controlled"))
              if tag in labels}
    return states.pop() if len(states) == 1 else None


def _block_evidence(event, original, current, diagnostics):
    """Separate opposing shot xG from delivery EPV without using a subsequent touch."""
    tags = {tag.lower() for tag in event["provenance"]["tags"]}
    explicit = str(original.get("IncomingType") or "").strip().lower()
    delivery_tags = {kind for text, kind in (("incoming pass", "pass"), ("incoming cross", "cross"),
                                             ("incoming delivery", "delivery")) if text in tags}
    deliveries = {"delivery", "pass", "cross"}
    if explicit in deliveries:
        delivery_tags.add(explicit)
    shot_tag = explicit == "shot" or bool(tags & {"incoming shot", "shot block", "shot blocked"})
    shot_xg = _number(original.get("OpponentShotXg"), 0, 1)
    if delivery_tags and (shot_tag or (shot_xg or 0) > 0):
        event["incoming_type"] = "unknown"
        event["provenance"]["incoming_type_source"] = "conflicting_tags"
        diagnostics["block_incoming_type_conflict"] += 1
        return

    legacy_xg = _number(current.get("xg"), 0, 1)
    if delivery_tags:
        event["incoming_type"] = next(iter(delivery_tags)) if len(delivery_tags) == 1 else "delivery"
        event["provenance"]["incoming_type_source"] = "original_delivery_label"
        if (legacy_xg or 0) > 0:
            # Legacy qw supplied xG even when a later export supplied a delivery label.
            diagnostics["block_xg_with_explicit_delivery"] += 1
        return

    if shot_tag or (shot_xg or 0) > 0 or (legacy_xg or 0) > 0:
        event["incoming_type"] = "shot"
        event["provenance"]["incoming_type_source"] = "original_shot_label" if shot_tag else "positive_shot_xg"
        if (shot_xg or 0) > 0:
            event["opponent_shot_xg"] = shot_xg
        elif (legacy_xg or 0) > 0:
            event.update(opponent_shot_xg=legacy_xg, legacy_shot_block_xg=not shot_tag)
        else:
            diagnostics["block_shot_xg_unavailable"] += 1
        return

    event["incoming_type"] = "delivery"
    event["provenance"]["incoming_type_source"] = "no_shot_evidence"


def _event_links(collected, rows):
    sources = {clip.id: validation._flat_scene_rows(clip.fpa_scenes)
               for clips in collected.clips_by_job.values() for clip in clips}
    result, frame_rows, before_rows = {}, defaultdict(set), defaultdict(set)
    for row in rows:
        dual = _mapping(row.get("dual"))
        seq = row.get("seq")
        source = sources.get(row.get("clipId")) or []
        if dual.get("source") != "original" or type(seq) is not int or not 1 <= seq <= len(source):
            continue
        scene_index, row_index, details, scene = source[seq - 1]
        if (scene_index, row_index) != (dual.get("sceneIndex"), dual.get("sceneRowIndex")):
            continue
        coordinates = _mapping(dual.get("coordinates"))
        geometry = _original_geometry(details, scene, row_index - 1, coordinates)
        frames, frame_source, tagged_pairs = _event_frames(details, scene, geometry.pop("logged_dual_state"),
                                                          _side(row.get("teamSide")))
        if all(frames):
            frame_rows[(row["clipId"], frames)].add((scene_index, row_index))
        before_key = (row["clipId"], frames[0])
        if frames[0]:
            before_rows[before_key].add((scene_index, row_index))
        result[row["rowKey"]] = ((details, scene, geometry, frames, frame_source, tagged_pairs), before_key)
    return ({key: (*reference, len(before_rows.get(before_key, ())) == 1)
             for key, (reference, before_key) in result.items()},
            {key: len(rows) for key, rows in frame_rows.items()})


def _positional_pc(frames, points, team):
    values = [_pitch_control_at(*point, [(x, y) for side, x, y in frame if side == "home"],
                                    [(x, y) for side, x, y in frame if side == "away"])
              for point, frame in zip(points, frames)]
    if None in values:
        return None, None
    sign = 1 if team == "home" else -1
    return tuple(sign * value + 0.0 for value in values)


def _pressure_pc(frames, start, end, team):
    state = {"actor_team": team, **{
        name: [{"team_side": side, "meter_x": x, "meter_y": y} for side, x, y in frame]
        for name, frame in zip(("before", "after"), frames)
    }}
    return _press_region_pitch_control(state, start if end is not None else None, end)


def _observed_model_fields(event, row, actor, reference, frame_uses, roster, diagnostics, include_frames):
    if reference is None:
        diagnostics["missing_bound_original_scene"] += 1
        return
    author_row, _, geometry, frames, frame_source, tagged_pairs, before_frame_unique = reference
    if str(author_row.get("Sport") or "FOOTBALL").upper() != "FOOTBALL":
        return
    event["observation"] = {key: value for key, value in geometry.items()
                            if key not in {"receiver_jersey", "axis_end_conflict"}}
    counted = {
        name: {side: sum(point[0] == side for point in frame) for side in ("home", "away")}
        for name, frame in zip(("before", "after"), frames)
    }
    event["observation"]["frame_counts"] = counted
    for key in ("start_xy", "end_xy"):
        if event["observation"][key] is not None:
            event["observation"][key] = list(event["observation"][key])
    if include_frames:
        event["observation"]["frames"] = {
            name: [{"team": side, "x": x, "y": y} for side, x, y in frame]
            for name, frame in zip(("before", "after"), frames)
        }
    kind, team = event["event_type"], event["team"]
    start, end = geometry["start_xy"], geometry["end_xy"]
    direction = geometry["attack_direction"]
    if not direction:
        diagnostics["attack_direction_unavailable"] += 1
    explicit_stop = _point(author_row.get("StopX"), author_row.get("StopY"))
    stop = explicit_stop or end
    if stop is None and kind in INTERVENTIONS - {"Block"}:
        stop = start
    if kind in MOVEMENTS and start and end and start != end:
        event["pass_distance_m"] = dist(start, end)
        if direction:
            origin, destination = (FIELD_W - start[0], FIELD_W - end[0]) if direction == "left" else (start[0], end[0])
            event["axis_context"] = ["own_half", "own_buildup"] if origin <= FIELD_W / 2 else ["opponent_half_origin"]
            if destination > FIELD_W / 2:
                event["axis_context"].append("attacking_move")
            if event.get("outcome") == "success" and kind in {"Pass", "Dribble", "Breakthrough"}:
                event["shot_location_before"] = _reception_chance_xg(None, team, direction, origin, start[1])
                event["shot_location_after"] = _reception_chance_xg(None, team, direction, destination, end[1])
        receiver = roster.get(geometry["receiver_jersey"])
        if kind in TRANSFERS and receiver and receiver["actor_id"] != event["actor_id"] and event.get("outcome") == "success":
            event["receiver_actor_id"] = receiver["actor_id"]
            event["pass_receiver_verified"] = True
            if event.get("chance_tag") and event.get("reception_xg") is not None:
                event["verified_reception_position_xg"] = event["reception_xg"]

    explicit_fields = {}
    delivery_block = kind == "Block" and event.get("incoming_type") in {"delivery", "pass", "cross"}
    if kind in STOP_CONTROL - {"Penetration", "Block"} or delivery_block:
        explicit_fields = {"OpponentEpvAtStop": ("opponent_epv_at_stop", 0), "OpponentEpvGainDenied": ("opponent_epv_gain_denied", -1),
                           "OpponentEpvBefore": ("opponent_epv_before", 0), "OpponentEpvAfter": ("opponent_epv_after", 0),
                           "OpponentEpvDrop": ("opponent_epv_drop", -1)}
    elif kind == "Penetration":
        explicit_fields = {"DirectReceptionEpv": ("epv_delta", -1), "SpaceEpvDelta": ("space_epv_delta", -1)}
    elif kind == "Be Fouled":
        explicit_fields = {"RestartEpvDelta": ("restart_epv_delta", -1)}
    for field, (name, lower) in explicit_fields.items():
        if (value := _number(author_row.get(field), lower, 1)) is not None:
            event[name] = value
    if kind == "Penetration" and event.get("epv_delta") is not None:
        event["direct_reception_verified"] = True
    if kind == "Shot" and start and str(author_row.get("OffBallShotPositionVerified") or "").lower() == "true":
        if not {"penalty", "free kick"} & {tag.lower() for tag in event["provenance"]["tags"]}:
            event["off_ball_shot_position_verified"] = True
    if kind == "Press" and row.get("jersey") and direction and stop and str(author_row.get("PressActorVerified") or "").lower() == "true":
        event["press_actor_verified"] = True
        event["press_x_adj"] = FIELD_W - stop[0] if direction == "left" else stop[0]
    if kind in INTERVENTIONS and direction and stop:
        own_x = FIELD_W - stop[0] if direction == "left" else stop[0]
        event.update(intervention_x_adj=own_x, intervention_y=stop[1])
        if kind == "Duel":
            event["duel_stop_x_adj"] = own_x
        if kind != "Block" or delivery_block:
            opponent_stop = FIELD_W - own_x
            event.setdefault("opponent_epv_at_stop", _epv_state_value(opponent_stop, stop[1], centrality_floor=DEFENSE_CENTRALITY_FLOOR))

    defense_delivery = kind in (INTERVENTIONS - {"Duel", "Block", "Acquisition"} | CLAIMS) or delivery_block
    if defense_delivery and start and end and stop and direction and dist(start, end) >= 1:
        if explicit_stop and dist(explicit_stop, end) > .025:
            diagnostics["defensive_delivery_path_conflict"] += 1
        else:
            opponent_release, opponent_stop = (start[0], stop[0]) if direction == "left" else (FIELD_W - start[0], FIELD_W - stop[0])
            gain = _epv_state_value(opponent_stop, stop[1]) - _epv_state_value(opponent_release, start[1])
            event.setdefault("opponent_epv_gain_denied", round(gain, 4))

    minimum = min(n for per_side in counted.values() for n in per_side.values())
    aligned = frame_source in {"event_dual_state", "event_alignment_marker"}
    shared_frames = all(frames) and (frames[0] == frames[1] or frame_uses[(row["clipId"], frames)] != 1)
    points = (start, end) if kind in MOVEMENTS else (stop, stop) if kind in STOP_CONTROL else (None, None)
    pc_state = "missing_frames" if not all(frames) else "unverified_event_alignment"
    diagnostics["pc_frame_source_" + frame_source] += 1
    if shared_frames:
        pc_state = "shared_frames"
    elif all(frames) and minimum < 3:
        pc_state = "insufficient_tags"
    elif all(frames) and aligned and kind == "Press":
        if values := _pressure_pc(frames, start, end, team):
            before, after, delta = values
            pc_state = "independent_frames"
            event.update(pc_before=before, pc_after=after, pc_delta=delta, pc_same_point=False,
                         pc_event_aligned=True, press_pc_delta=delta, press_pc_region_verified=True)
        else:
            pc_state = "pressure_region_unavailable"
    elif aligned and all(points) and all(frames):
        before, after = _positional_pc(frames, points, team)
        if before is not None and after is not None:
            pc_state = "independent_frames"
            event.update(pc_before=before, pc_after=after, pc_delta=round(after - before, 4),
                         pc_same_point=kind not in MOVEMENTS, pc_event_aligned=True)
    elif aligned and all(frames):
        pc_state = "missing_model_coordinates"
    event.update(pc_state=pc_state, pc_min_tags=minimum if all(frames) else None)
    if pc_state == "shared_frames" and frames[0] == frames[1]:
        event["pc_evidence_issue"] = "unchanged_frames"
    elif pc_state == "unverified_event_alignment" and frame_source in {"invalid_event_dual_state", "conflicting_dual_frames"}:
        event["pc_evidence_issue"] = frame_source
    diagnostics["pc_" + pc_state] += 1
    _candidate_axis_evidence(event, row, actor, author_row, geometry, explicit_stop, tagged_pairs, roster, diagnostics,
                             df2_before_frame_verified=aligned and all(frames) and not shared_frames and before_frame_unique)


def _candidate_axis_evidence(event, row, actor, original, geometry, explicit_stop, tagged_pairs, roster, diagnostics,
                             *, df2_before_frame_verified):
    """Keep new attribution out of the original Lab calculation and published data."""
    kind, team = event["event_type"], event["team"]
    jersey = row.get("jersey")
    team_press = kind == "Press" and not jersey and roster
    if event.get("outcome") == "failure" or not roster:
        if team_press:
            event["candidate_team_press_issue"] = "failed_or_conflicting_event"
        return
    start, end = geometry["start_xy"], geometry["end_xy"]
    conflict = geometry["axis_end_conflict"] or bool(explicit_stop and end and dist(explicit_stop, end) > .025)
    if conflict:
        event["candidate_coverage_geometry_conflict"] = True
        diagnostics["candidate_axis_geometry_conflict"] += 1
        if team_press:
            event["candidate_team_press_issue"] = "geometry_conflict"
        return
    context = location_context(event, actor.get("position"))
    direction = geometry["attack_direction"]
    actor_bound = team in SIDES and jersey in roster and roster[jersey]["actor_id"] == event["actor_id"]
    if kind in INTERVENTIONS and actor_bound and df2_before_frame_verified:
        distances = _df2_teammate_distances(tagged_pairs, team, jersey, roster)
        if distances:
            event["candidate_df2_teammate_distances"] = distances
            diagnostics["candidate_axis_df2_proximity_attributions"] += len(distances)
    tags = {tag.casefold() for tag in event["provenance"]["tags"]}
    if (kind in {"Tackle", "Cutout"} and actor_bound and event.get("outcome") == "success" and (explicit_stop or end or start)
            and (tags & {"contact duel", "physical contact", "shoulder challenge"}
                 or str(original.get("ContactContestVerified") or "").strip().casefold() == "true")):
        event["candidate_contact_contest_verified"] = True
    if (event.get("outcome") == "success" and actor_bound and direction in {"left", "right"}
            and start and end and start != end):
        controlled = (event.get("possession_outcome") not in {"lost", "opponent_controlled", "loose", "loose_ball", "out"}
                      and not tags & {"lost", "possession lost", "loose ball", "ball out"})
        if kind == "Penetration":
            event["attacking_position_geometry_verified"] = True
        elif kind in CLAIMS:
            event["candidate_coverage_claim_path_verified"] = True
        elif kind in TRANSFERS and controlled and event.get("pass_receiver_verified") is True:
            event["candidate_coverage_path_verified"] = True
        elif (kind == "Dribble" and controlled and actor.get("position") == "MF" and positive(event.get("epv_delta"))
              and (FIELD_W - end[0] if direction == "left" else end[0]) > FIELD_W / 2):
            context.add("verified_attacking_carry")
    if kind == "Press" and event.get("press_actor_verified"):
        context.add("verified_individual_press")
    if kind == "Duel" and end is None:
        # The original Duel mark identifies the contest point rather than a ball arrow.
        end = start
    if kind in PRESS_TRACKED_EVENTS and event.get("pc_state") == "independent_frames" and start and end:
        before, after = (_verified_team_positions(tagged_pairs, index, team) for index in (0, 1))
        closers = pressure_closers(before, after, start, end)
        if jersey in closers:
            if len(closers) >= 2:
                context.add("cooperative_defence")
            if kind in PRESS_RECOVERIES:
                context.add("press_sequence")
                if event.get("outcome") == "success":
                    companions = sorted({roster[key]["actor_id"] for key in closers if key != jersey
                                         and key in roster and roster[key]["position"] == "DF"
                                         and roster[key]["actor_id"] != actor["actor_id"]})
                    if companions:
                        event["candidate_cooperative_defenders"] = companions
                        diagnostics["candidate_axis_df2_verified_defender_attributions"] += len(companions)
            elif kind == "Press":
                context.add("verified_individual_press")
        if team_press:
            matched = [key for key in sorted(closers) if key in roster]
            if matched:
                event["candidate_press_attributions"] = [
                    {"actor_id": roster[key]["actor_id"], "closed_m": closers[key], "closer_count": len(closers)}
                    for key in matched
                ]
                event["candidate_press_epv_drop"] = pressure_opponent_epv_drop(start, end, geometry["attack_direction"])
                direction = geometry["attack_direction"]
                if direction:
                    event["candidate_press_x_adj"] = FIELD_W - end[0] if direction == "left" else end[0]
            elif closers:
                event["candidate_team_press_issue"] = "closer_not_on_roster"
            else:
                event["candidate_team_press_issue"] = "no_closer" if before.keys() & after.keys() else "identity_unavailable"
    elif team_press and not (start and end):
        event["candidate_team_press_issue"] = "ball_path_unavailable"
    if context:
        event["candidate_axis_context"] = sorted(context)
        diagnostics.update("candidate_axis_" + label for label in context)


def _normalized_event(row, match_id, actor, mapping_source, reference, frames, roster, diagnostics, include_frames):
    kind = EVENT_ALIASES.get(row.get("baseAction"), row.get("baseAction"))
    if not kind:
        return None
    current = _mapping(row.get("fpcCurrent"))
    published = _mapping(row.get("published"))
    tags = _tags(row)
    tags_lower = {tag.lower() for tag in tags}
    if tags_lower & {"failure", "fail"} and tags_lower & {"success", "retained", "possession retained"}:
        diagnostics["conflicting_action_outcome"] += 1
        return None
    kind = "Shot" if str(row.get("action") or "").lower() in SHOT_RESULT else kind
    outcome = _outcome(kind, row.get("action"), tags)
    event = {
        "event_id": row["rowKey"], "clip_id": row["clipKey"], "match_id": match_id, "event_order": row["seq"],
        "request_id": row["requestId"], "physical_match_key": actor["physical_match_key"],
        "event_type": kind, "actor_id": actor["actor_id"], "team": _side(row["teamSide"]), "outcome": outcome,
        "legacy_score": published.get("xfpScore"), "possession_outcome": _possession(tags),
        "provenance": {"input": "fpc_action", "mapping_source": mapping_source, "tags": tags,
                       "dual_source": _mapping(row.get("dual")).get("source")},
        "video": {key: value for key, value in _mapping(row.get("video")).items() if key in VIDEO_FIELDS},
    }
    if kind in {"Shot", "Save"}:
        event["xg"] = _number(current.get("xg"), 0, 1)
        event["xgot"] = _number(current.get("xgot"), 0, 1)
    if kind in MOVEMENTS and outcome == "success":
        event["epv_delta"] = _number(current.get("epv"), -1, 1)
    if kind in TRANSFERS:
        is_chance = bool(tags_lower & {"assist", "key pass"} or str(row.get("action") or "").lower() in {"assist", "key pass"})
        event["chance_tag"] = is_chance
        if is_chance and outcome != "failure":
            event["reception_xg"] = _number(current.get("xrc"), 0, 1)
    if kind == "Block":
        _block_evidence(event, reference[0] if reference else {}, current, diagnostics)
    if kind in CLAIMS and current.get("actionCode") == "S14":
        event["claim_epv"] = _number(current.get("epv"), 0, 1)
    _observed_model_fields(event, row, actor, reference, frames, roster, diagnostics, include_frames)
    return event


def _candidate_team_press_events(event):
    if not event:
        return []
    attributions = event.pop("candidate_press_attributions", ())
    epv = event.pop("candidate_press_epv_drop", None)
    x = event.pop("candidate_press_x_adj", None)
    if not attributions:
        return []
    base = {key: value for key, value in event.items() if key not in {"observation", "legacy_score"}}
    if epv is not None and not all(base.get(field) is not None for field in ("opponent_epv_before", "opponent_epv_after")):
        base.setdefault("opponent_epv_drop", epv)
    if x is not None:
        base["press_x_adj"] = x
    result = []
    for evidence in attributions:
        context = {"verified_individual_press"}
        if evidence["closer_count"] >= 2:
            context.add("cooperative_defence")
        result.append({**base, "actor_id": evidence["actor_id"], "profile_bound": True,
                       "press_actor_verified": True, "axis_context": sorted(context),
                       "candidate_press_attribution": {"basis": "event_bound_ball_path_closure",
                                                        "closed_m": evidence["closed_m"],
                                                        "closer_count": evidence["closer_count"]}})
    return result


def _team_press_scope_issue(row, side, original, jerseys, uncertain, duplicate):
    """Explain which own-team events cannot enter named pressure attribution."""
    if row.get("baseAction") != "Press" or row.get("jersey") or not side or _side(row.get("teamSide")) != side:
        return None
    if uncertain:
        return "identity_uncertain"
    if duplicate:
        return "duplicate_event"
    if not row.get("fpcCurrent"):
        return "raw_event_unavailable"
    if original is None:
        return "missing_original"
    if not jerseys:
        return "roster_unavailable"
    return "eligible"


def _mf3_evidence_reason(event):
    if event.get("outcome") == "failure":
        return "failed_event"
    if event.get("pc_state") != "independent_frames":
        return event.get("pc_evidence_issue") or event.get("pc_state") or "missing_original"
    before, delta = measured_pc(event)
    if before is None:
        return "pc_unavailable"
    if before >= 0:
        return "already_nonnegative"
    return "verified_escape" if positive(delta) else "no_positive_pc_change"


def _sample_summary(all_available, requests, links, rows, profiles, events, radars):
    """Keep source availability separate from the rows eligible for player axes."""
    linked = {row["requestId"] for row in links if row["requestId"] is not None}
    scopes_with_actions = {(row["jobId"], row["side"]) for row in rows if row.get("fpcCurrent")}

    def fpc_key(row):
        return row["fpc_match_id"] or row["jobId"]

    return {
        "scope": "all" if all_available else "selected",
        "requestCount": len({row["requestId"] for row in requests if row["requestId"] is not None}),
        "fpcMatchCount": len({fpc_key(row) for row in links}),
        "fpcMatchesWithActions": len({fpc_key(row) for row in links if (row["jobId"], row["side"]) in scopes_with_actions}),
        "fpcScopeCount": len(links),
        "fpcScopesWithActions": len(scopes_with_actions),
        "linkedRequestCount": len(linked),
        "unlinkedScopeCount": sum(row["requestId"] is None for row in links),
        "publishedRequestCount": len({row["requestId"] for row in links if row["publishedStatus"] == "FOUND"}),
        "physicalMatchCountKnown": len({row["physical_match_key"] for row in links if row["physical_match_key"]}),
        "fpcActionCount": sum(bool(row.get("fpcCurrent")) for row in rows),
        "sourceRowCount": len(rows),
        "matchedActionCount": sum(row["join"] == "matched" for row in rows),
        "replayEventCount": len(events),
        "eventOnlyCount": sum(not row["profile_bound"] for row in events),
        "unlinkedReplayEventCount": sum(row["request_id"] is None for row in events),
        "profileCount": len(profiles),
        "distinctPlayerCount": len({row["player_key"] for row in profiles}),
        "requestsWithProfileEvents": len({e["request_id"] for e in events if e["profile_bound"]}),
        "radarRequestCount": len({row["request_id"] for row in radars}),
    }


def _event_only_actor(row, actor_key, *, uncertain=False):
    side = _side(row.get("teamSide"))
    jersey = row.get("jersey")
    team_press = not jersey and row.get("baseAction") == "Press"
    if not side or not (jersey or team_press):
        return None
    if uncertain:
        source_key = f"uncertain-event:{row['clipKey']}:{row['seq']}"
    else:
        source_key = "team-press" if team_press else f"jersey:{jersey}"
    return {"actor_id": actor_key(f"fpc-event-only:{row['jobId']}:{side}:{source_key}"), "physical_match_key": None}


def _actor_needs_check(row, reference, flagged_ids):
    if row.get("fpcActionId") in flagged_ids:
        return True
    team, jersey = _side(row.get("teamSide")), row.get("jersey")
    if not reference or not team or not jersey:
        return False
    scene = reference[1]
    return any((dot.get("needsCheck") or dot.get("needs_check")) and not dot.get("ghost")
               and _point_team_side(dot, team) == team and validation._norm_jersey(dot.get("number")) == jersey
               for name in ("beforeDots", "afterDots") for dot in _records(scene.get(name)))


def _profile_binding_reason(row, scope, target_uses, side, jersey_issues, uncertain, bound, replayable):
    """Give one actionable attribution status per current FPC action row."""
    if not scope or not scope.target:
        return "no_request_link"
    if target_uses[scope.target] != 1:
        return "duplicate_request_link"
    team = _side(row.get("teamSide"))
    if side is None:
        return "no_verified_team_side"
    if team is None:
        return "event_team_side_missing"
    if team != side:
        return "other_team"
    if uncertain:
        return "jersey_needs_check"
    if not row.get("jersey"):
        return "team_press_without_jersey" if row.get("baseAction") == "Press" else "no_jersey"
    if not bound:
        return jersey_issues.get(row["jersey"], "jersey_mapping_missing")
    return "verified" if replayable else "event_not_replayable"


def _published_score_stats(scores):
    bins = [0] * (len(PUBLISHED_SCORE_BINS) - 1)
    outside = 0
    lower, upper = PUBLISHED_SCORE_BINS[0], PUBLISHED_SCORE_BINS[-1]
    for score in scores:
        if lower <= score <= upper:
            index = min(len(bins) - 1, int((score - lower) // 5))
            bins[index] += 1
        else:
            outside += 1
    return {**validation._quantiles(scores), "bins": bins, "outsideBinRange": outside}


def _published_scope_data(scope, stored):
    """Use the saved request result as ordered, including unattached actions."""
    found = stored.get("status") == "FOUND"
    clips = list(_records(stored.get("clips"))) if found else []
    request, job, side = (scope.get(key) for key in ("requestId", "jobId", "side"))
    resolved = validation._int_or_none(stored.get("resolvedRequestId"))
    group = {**scope, "resolvedRequestId": resolved, "status": stored.get("status") or (
        "BACKEND_UNAVAILABLE" if scope["target"] else "NO_REQUEST_LINK"),
        "requestStatus": stored.get("requestStatus"), "pipelineVersion": stored.get("pipelineVersion"),
        "publishedClipCount": 0, "displayOnlyClipCount": 0}
    observations = []
    for clip_index, clip in enumerate(clips):
        if clip.get("displayOnly") is True:
            group["displayOnlyClipCount"] += 1
            continue
        group["publishedClipCount"] += 1
        for action_index, action in enumerate(_records(clip.get("actions"))):
            published = {field: _number(action.get(field), float("-inf"), float("inf")) for field in PUBLISHED_METRICS}
            published.update(actionCode=action.get("actionCode"), teamSide=_side(action.get("teamSide")),
                             storedIn=action.get("storedIn"), clipPrimary=action.get("clipPrimary"),
                             pipelineVersion=clip.get("pipelineVersion") or stored.get("pipelineVersion"))
            observations.append({"requestId": request, "resolvedRequestId": resolved, "jobId": job, "side": side,
                                 "clipKey": clip.get("clipKey"), "fpcClipKey": clip.get("fpcClipKey"), "seq": action.get("seq"),
                                 "published": published, "_sort": [resolved or request or 0, scope["target"] or "",
                                                                   clip_index, action_index]})
    scores = [row["published"]["xfpScore"] for row in observations if row["published"]["xfpScore"] is not None]
    group.update(publishedActionCount=len(observations), scoredActionCount=len(scores), score=validation._quantiles(scores))
    return group, observations, scores


def load_lab_published(db: Session, request_ids: list[int] | None = None, *, fetcher: validation.PublishedFetcher,
                       job_ids: list[str] | None = None, sides: list[str] | None = None, limit: int | None = None,
                       cursor: str | None = None, fresh_published: bool = True,
                       backend_request_ids: list[int] | None = None) -> dict:
    """Read canonical published observations without FPC event or roster admission gates."""
    filters = validation.parse_filters({"requestIds": request_ids, "jobIds": job_ids, "sides": sides})
    scopes = validation._load_scopes(db, filters)
    refs = [{"target": scope.target, "requestId": scope.request_id, "jobId": scope.job.id, "side": scope.side}
            for scope in scopes]
    requested = {ref["target"] for ref in refs if ref["target"]}
    stored = validation._fetch_published(requested, fetcher, fresh=fresh_published)
    inventory = {request for request in backend_request_ids or () if type(request) is int and request > 0}
    inventory_status = "AVAILABLE" if backend_request_ids is not None else "UNAVAILABLE"
    if job_ids or sides or filters.request_ids:
        inventory_status = "FILTERED"
    if not job_ids and not sides:
        linked_ids = {scope.request_id for scope in scopes}
        resolved_ids = {validation._int_or_none(value.get("resolvedRequestId")) for value in stored.values()
                        if value.get("status") == "FOUND"}
        standalone_ids = set(filters.request_ids) - linked_ids
        if not filters.request_ids:
            standalone_ids.update(inventory)
        missing = sorted(request for request in standalone_ids - resolved_ids if str(request) not in requested)
        refs.extend({"target": str(request), "requestId": request, "jobId": None, "side": None}
                    for request in missing)
        if missing:
            stored.update(validation._fetch_published(map(str, missing), fetcher, fresh=fresh_published))

    observations, scores, groups = [], [], []
    resolved_requests, counted = set(), set()
    by_code = defaultdict(list)
    code_counts = Counter()
    for ref in sorted(refs, key=lambda item: (item["jobId"] is None, item["requestId"] or 0, item["jobId"] or "", item["side"] or "")):
        group, group_rows, group_scores = _published_scope_data(ref, stored.get(ref["target"], {}))
        groups.append(group)
        resolved = group["resolvedRequestId"]
        if resolved and group["status"] == "FOUND":
            resolved_requests.add(resolved)
        publication = ("request", resolved) if resolved else ("target", ref["target"])
        group["countedInAggregate"] = bool(group_rows and publication not in counted)
        if not group["countedInAggregate"]:
            continue
        counted.add(publication)
        observations.extend(group_rows)
        scores.extend(group_scores)
        for row in group_rows:
            saved = row["published"]
            code = saved["actionCode"] or "UNKNOWN"
            code_counts[code] += 1
            if saved["xfpScore"] is not None:
                by_code[code].append(saved["xfpScore"])
    page, next_cursor = [], None
    if limit != 0:
        page, next_cursor = validation._page(observations, key=lambda row: row["_sort"], limit=validation.parse_limit(limit),
                                             cursor=cursor, fingerprint="lab-published:" + filters.fingerprint())
    return {
        "schemaVersion": "xfp-lab-published/v1",
        "summary": {"fpcScopeCount": len(scopes), "groupCount": len(groups),
                    "resolvedRequestCount": len(resolved_requests), "publishedRequestsWithActions": len(counted),
                    "backendInventoryStatus": inventory_status, "backendInventoryCount": len(inventory),
                    "publishedActionCount": len(observations), "scoredActionCount": len(scores),
                    "unscoredActionCount": len(observations) - len(scores),
                    "scopeStatuses": dict(Counter(group["status"] for group in groups)),
                    "score": {**_published_score_stats(scores),
                              "density": score_density((score for score in scores if 0 <= score <= 100),
                                                       scores=PUBLISHED_DENSITY_SCORES)},
                    "binEdges": list(PUBLISHED_SCORE_BINS), "densityScores": list(PUBLISHED_DENSITY_SCORES),
                    "byActionCode": {code: {"actionCount": code_counts[code], **_published_score_stats(by_code[code])}
                                     for code in sorted(code_counts)},
                    "freshPublished": fresh_published},
        "groups": groups, "events": [validation._public(row) for row in page], "nextCursor": next_cursor,
    }


def load_lab_source(db: Session, request_ids: list[int] | None, *, fetcher: validation.PublishedFetcher,
                    actor_key: Callable[[str], str], context_fetcher: ContextFetcher | None = None,
                    include_frames: bool = False, fresh_published: bool = False) -> dict:
    """Collect specified requests or the full readable FPC universe when IDs are absent."""
    all_available = request_ids is None
    if not all_available and (not request_ids or len(request_ids) > MAX_REQUESTS
                              or any(type(value) is not int or value <= 0 for value in request_ids)):
        raise validation.ValidationInputError(f"Provide 1 to {MAX_REQUESTS} valid analysis request IDs.")
    if all_available and include_frames:
        raise validation.ValidationInputError("Raw frame output requires an explicit request selection.")
    selected = sorted(set(request_ids or ()))
    filters = validation.parse_filters({"requestIds": selected} if selected else {})
    collected = validation.collect(db, filters, fetcher, with_coords=True, fresh_published=fresh_published)
    event_limit = MAX_ALL_EVENTS if all_available else MAX_EVENTS
    if len(collected.rows) > event_limit:
        raise validation.ValidationInputError(f"Sample has {len(collected.rows)} rows and exceeds the {event_limit}-row capacity.")
    scopes = {(scope.job.id, scope.side): scope for scope in collected.scopes if scope.target or all_available}
    target_uses = Counter(scope.target for scope in scopes.values() if scope.target)
    contexts = _context(context_fetcher, sorted(target_uses))
    diagnostics = Counter({"join_" + key: count for key, count in Counter(row["join"] for row in collected.rows).items()})
    diagnostics.update(issue for row in collected.rows for issue in row["issues"])
    request_info, profiles, radars, attribution = [], [], [], {}
    scope_identity = {}
    for key, scope in sorted(scopes.items(), key=lambda item: (item[1].request_id or 0, *map(str, item[0]))):
        potential = contexts.get(scope.target) or {}
        stored = _mapping(scope.published)
        resolved = stored.get("resolvedRequestId") or potential.get("resolvedRequestId")
        official = potential if potential.get("status") == "FOUND" and potential.get("resolvedRequestId") == resolved else {}
        if scope.target and not official:
            diagnostics["fineplay_context_unavailable"] += 1
        match_id = str(resolved or scope.target or f"fpc:{scope.job.id}:{scope.side_key}")
        scope_identity[key] = match_id
        raw_meta = _mapping(scope.job.job_metadata)
        physical = official.get("physicalMatchKey")
        info = {"requestId": scope.request_id, "resolvedRequestId": resolved, "match_id": match_id,
                "physical_match_key": physical, "fpc_match_id": raw_meta.get("match_id"),
                "jobId": scope.job.id, "side": scope.side,
                "publishedStatus": stored.get("status") if scope.target else "NO_REQUEST_LINK",
                "pipelineVersion": stored.get("pipelineVersion"), "fineplayContextStatus": "FOUND" if official else "UNAVAILABLE",
                "matchDate": official.get("matchDate") or _mapping(_mapping(raw_meta.get("manifest")).get("match")).get("matchDate"),
                "clipCount": sum(scope.clip_filter(clip) for clip in collected.clips_by_job.get(scope.job.id, ())),
                "publishedClipCount": stored.get("clipCount")}
        request_info.append(info)
        if not scope.target:
            continue
        if target_uses[scope.target] != 1:
            diagnostics["ambiguous_request_source"] += 1
            continue
        roster, jerseys, side, source, jersey_issues = _roster(scope, official, match_id, physical, actor_key, diagnostics)
        attribution[key] = match_id, jerseys, side, source, jersey_issues
        profiles.extend(roster.values())
        radars.extend(_published_radar(official, roster, diagnostics))
    real_scopes = request_info.copy()
    for request_id in sorted(set(selected) - {r["requestId"] for r in request_info}):
        request_info.append({"requestId": request_id, "publishedStatus": "NO_FPC_REQUEST_LINK"})
        diagnostics["no_fpc_request_link"] += 1

    rows = sorted(collected.rows, key=lambda row: row["_sort"])
    originals, frames = _event_links(collected, rows)
    flagged_ids = {action.id for group in collected.actions_by_clip.values() for action in group
                   if _mapping(action.extra).get("needsCheck")}
    row_key_counts = Counter(row["rowKey"] for row in rows)
    actions, events, axis_only = [], [], {}
    raw_event_indexes = {}
    for row in rows:
        scope_key = row["jobId"], row["side"]
        match_id, jerseys, side, source, jersey_issues = attribution.get(
            scope_key, (scope_identity.get(scope_key), {}, None, None, {}),
        )
        actor = jerseys.get(row["jersey"]) if side and _side(row.get("teamSide")) == side else None
        comparable = row["join"] == "matched" and not set(row["issues"]) & {"JERSEY_UNVERIFIABLE", "TEAM_MISMATCH", "JERSEY_MISMATCH"}
        if comparable and _side(_mapping(row.get("published")).get("teamSide")) != _side(row.get("teamSide")):
            comparable = False
        candidate, replayable = None, False
        original = originals.get(row["rowKey"])
        uncertain = _actor_needs_check(row, original, flagged_ids)
        if uncertain:
            actor, comparable = None, False
            diagnostics["fpc_actor_jersey_needs_check"] += 1
        bound = bool(actor)
        raw_key = row.get("fpcActionId") or (row["jobId"], row.get("clipId"), row.get("seq"))
        press_scope = _team_press_scope_issue(row, side, original, jerseys, uncertain, row_key_counts[row["rowKey"]] != 1)
        team_press = press_scope == "eligible"
        if press_scope and not team_press:
            diagnostics["candidate_axis_team_press_skipped_" + press_scope] += 1
        independent = all_available and original is not None and bool(row.get("fpcCurrent"))
        if independent and match_id and not actor:
            actor = _event_only_actor(row, actor_key, uncertain=uncertain)
            source = "original_fpc_uncertain_actor_event_only" if uncertain else "original_fpc_event_only"
            if actor and not row.get("jersey"):
                source = "original_fpc_team_press_event_only"
        if row_key_counts[row["rowKey"]] != 1:
            diagnostics["duplicate_action_key"] += 1
        elif actor and (comparable or row["join"] == "fpcOnly" or independent):
            candidate = _normalized_event(row, match_id, actor, source, original, frames,
                                          jerseys if bound or team_press else {}, diagnostics, include_frames)
            if candidate:
                replayable = True
                candidate["profile_bound"] = bound
                if row.get("published") and not comparable:
                    candidate["legacy_score"] = None
                    diagnostics["fpc_event_without_comparable_published"] += 1
                duplicate = raw_event_indexes.get(raw_key) if all_available else None
                if duplicate is None:
                    raw_event_indexes[raw_key] = len(events)
                    events.append(candidate)
                else:
                    diagnostics["duplicate_fpc_scope_action"] += 1
                    if bound and not events[duplicate]["profile_bound"]:
                        events[duplicate] = candidate
                    else:
                        candidate = None
        elif not actor:
            diagnostics["action_actor_unverified"] += 1
        if row.get("fpcCurrent"):
            diagnostics["profile_binding_current_rows"] += 1
            reason = _profile_binding_reason(row, scopes.get(scope_key), target_uses, side, jersey_issues,
                                             uncertain, bound, replayable)
            diagnostics["profile_binding_" + reason] += 1
        if team_press:
            normalized_press = candidate
            if normalized_press is None:
                # Selected requests historically exclude team-only Press from action replay.
                # Read it only for candidate axis attribution and keep existing action coverage unchanged.
                anonymous_press = {"actor_id": None, "physical_match_key": None}
                normalized_press = _normalized_event(row, match_id, anonymous_press, "original_fpc_team_press_event_only",
                                                     original, frames, jerseys, Counter(), False)
            press = normalized_press if normalized_press is not None else {}
            press_issue = (press.pop("candidate_team_press_issue", None) or press.get("pc_evidence_issue")
                           or press.get("pc_state") or ("unsupported_original" if press else "failed_or_conflicting_event"))
            attributions = _candidate_team_press_events(normalized_press)
            diagnostics["candidate_axis_team_press_attributed" if attributions else "candidate_axis_team_press_unattributed"] += 1
            if not attributions:
                diagnostics["candidate_axis_team_press_" + press_issue] += 1
            for effect in attributions:
                axis_only.setdefault((raw_key, match_id, effect["actor_id"]), effect)
        dual = _mapping(row.get("dual"))
        actions.append({"event_id": row["rowKey"], "match_id": match_id, "clip_id": row["clipKey"],
                        "actor_id": actor["actor_id"] if candidate and comparable else None, "requestId": row["requestId"],
                        "dual": {field: dual.get(field) for field in ("source", "sceneIndex", "sceneRowIndex", "before", "after")},
                        "side": row["side"], "event_type": row.get("baseAction"), "join": row["join"],
                        "issues": row["issues"], "published": row.get("published"), "fpcCurrent": row.get("fpcCurrent"),
                        "video": {key: value for key, value in _mapping(row.get("video")).items() if key in VIDEO_FIELDS}})
    diagnostics["candidate_axis_only_press_observations"] = len(axis_only)
    midfielders = {(profile["match_id"], profile["actor_id"]) for profile in profiles if profile["position"] == "MF"}
    for event in events:
        if not event.get("profile_bound") or (event["match_id"], event["actor_id"]) not in midfielders:
            continue
        if event["event_type"] in MOVEMENTS:
            diagnostics["candidate_axis_mf3_considered"] += 1
            diagnostics["candidate_axis_mf3_" + _mf3_evidence_reason(event)] += 1
        if "press_sequence" in event.get("candidate_axis_context", ()):
            diagnostics["candidate_axis_mf6_verified_recovery_sequence"] += 1
    diagnostics["candidate_axis_mf6_team_press_player_attributions"] = sum(
        (event["match_id"], event["actor_id"]) in midfielders for event in axis_only.values()
    )
    return {"events": events, "profiles": profiles, "requests": request_info,
            "candidate_axis_only_events": list(axis_only.values()),
            "summary": _sample_summary(all_available, request_info, real_scopes, rows, profiles, events, radars),
            "published": {"events": actions, "profiles": radars}, "diagnostics": dict(diagnostics)}
