"""Candidate-only axis evidence from a bound football event and its original geometry."""

from math import dist, isfinite

from .fpa import FIELD_H, FIELD_W, PRESS_BALL_PATH_RADIUS_M, PRESS_MIN_MOVE_M, _epv_state_value


PENALTY_AREA_DEPTH_M = 16.5
PENALTY_AREA_HALF_WIDTH_M = 20.16
KEEPER_SWEEPS = {"Intercept", "Cutout", "Acquisition", "Tackle", "Clear"}
PRESS_RECOVERIES = {"Tackle", "Cutout", "Intercept"}
PRESS_TRACKED_EVENTS = PRESS_RECOVERIES | {"Press", "Duel"}


def _coordinate(value):
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        return None
    x, y = value
    if not all(type(v) in (int, float) and isfinite(v) for v in value):
        return None
    return (x, y) if 0 <= x <= FIELD_W and 0 <= y <= FIELD_H else None


def _attacking_x(x, direction):
    return FIELD_W - x if direction == "left" else x


def location_context(event, position):
    """Return contexts that can be proven without identifying players in the frames."""
    kind = event["event_type"]
    if event.get("outcome") == "failure":
        return set()
    context = set()
    tags = {tag.casefold() for tag in (event.get("provenance") or {}).get("tags", ())}
    if kind == "Duel" and "aerial" in tags:
        context.add("aerial_duel")

    observation = event.get("observation") or {}
    direction = observation.get("attack_direction")
    if direction not in {"left", "right"}:
        return context
    stop = _coordinate((event.get("intervention_x_adj"), event.get("intervention_y")))
    if stop:
        x, y = stop
        if kind == "Acquisition" and x <= FIELD_W / 2:
            context.add("own_half")
        if position == "GK" and kind in KEEPER_SWEEPS and x <= FIELD_W / 2 and (
            x > PENALTY_AREA_DEPTH_M or abs(y - FIELD_H / 2) > PENALTY_AREA_HALF_WIDTH_M
        ):
            context.add("gk_sweep")

    location = None
    if kind == "Penetration":
        location = _coordinate(observation.get("end_xy"))
    elif kind == "Be Fouled":
        location = _coordinate(observation.get("start_xy"))
    if location and _attacking_x(location[0], direction) > FIELD_W / 2:
        context.add("attacking_move")
    return context


def pressure_closers(before, after, ball_start, ball_end):
    """Identify teammates that move toward the same documented opponent ball path."""
    if ball_start is None or ball_end is None:
        return {}
    closers = {}
    for jersey in before.keys() & after.keys():
        initial, final = before[jersey], after[jersey]
        initial_gap = dist(initial, ball_start)
        final_gap = dist(final, ball_end)
        # A nearby stationary player does not get credit when the ball moves toward them.
        towards_end = dist(initial, ball_end) - final_gap
        approach = initial_gap - final_gap
        if (initial_gap <= 2 * PRESS_BALL_PATH_RADIUS_M and final_gap <= PRESS_BALL_PATH_RADIUS_M
                and min(approach, towards_end) >= PRESS_MIN_MOVE_M):
            closers[jersey] = round(min(approach, towards_end), 3)
    return closers


def pressure_opponent_epv_drop(start, end, direction):
    """Measure the opposing threat change along the tagged pressure event itself."""
    if not (start and end and direction in {"left", "right"}):
        return None
    before, after = (_epv_state_value(FIELD_W - _attacking_x(x, direction), y) for x, y in (start, end))
    return round(before - after, 4) if before is not None and after is not None else None
