"""Experimental v2 model combinations shared by the action and FW1 replay."""

from statistics import NormalDist

from ..xfp_score import raw_to_percentile, shot_outcome_shape, shot_placement_quality


ACTION_SIGMA = 4
ACTION_HALF_WIDTH = 10
ACTION_NORMAL = NormalDist(sigma=ACTION_SIGMA)
ACTION_LOW_CDF = ACTION_NORMAL.cdf(-ACTION_HALF_WIDTH)


def score_at_rank(center, rank):
    if rank <= 0:
        return center - ACTION_HALF_WIDTH
    if rank >= 1:
        return center + ACTION_HALF_WIDTH
    return center + ACTION_NORMAL.inv_cdf(ACTION_LOW_CDF + rank * (1 - 2 * ACTION_LOW_CDF))


def combine_defense_epv_ranks(base, progression):
    """Give verified denied progression 35% of remaining EPV rank headroom."""
    if base is None or progression is None:
        return progression if base is None else base
    return base + 0.35 * progression * (1 - base)


def block_defense_threat(xg):
    """Use the known opposing shot origin for the upper-tail block adjustment."""
    if not 0.20 < xg <= 1:
        return None
    return min(1, (xg - 0.20) / (0.45 - 0.20))


def shot_preview_score(shot, center, *, ordered):
    """Reproduce the common-v1 shot bands used by the verified FW1 replay."""
    result, xg = shot["action"], shot["xg"]
    rank = raw_to_percentile("G1", xg, "goal")
    if rank is None:
        return None
    if result in {"Blocked Shot", "Shot"} and ordered:
        offset = score_at_rank(0, rank)
        return center + (offset if offset <= 0 else 0.30 * offset)
    if (result == "Goal" or (ordered and result == "Shot On Target")) and 0 < xg <= 1:
        xgot = shot.get("xgot")
        placement = shot_placement_quality(shot) if type(xgot) in (int, float) and 0 < xgot <= 1 else None
        difficulty = 0.12 / (0.12 + xg)
        rank = 0.70 * difficulty + 0.30 * (0.50 if placement is None else placement)
    elif result in {"Goal", "Shot On Target"}:
        xgot = shot.get("xgot")
        if isinstance(xgot, (int, float)) and 0 < xgot <= 1:
            rank = shot_outcome_shape(shot)
    return score_at_rank(center, rank)
