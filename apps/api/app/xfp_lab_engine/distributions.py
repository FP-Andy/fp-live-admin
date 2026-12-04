"""Measured score summaries with shared bins and a reflected density curve."""

from collections import Counter, defaultdict
from functools import lru_cache
from math import exp, fsum, sqrt


BIN_WIDTH = 5
BIN_EDGES = tuple(range(50, 101, BIN_WIDTH))
ACTION_CALIBRATION_BIN_WIDTH = 2
ACTION_CALIBRATION_BIN_EDGES = tuple(range(50, 101, ACTION_CALIBRATION_BIN_WIDTH))
SHAPE_MIN_COUNT = 20
DENSITY_BANDWIDTH = 2
DENSITY_STEP = 0.5
DENSITY_SCORES = tuple(BIN_EDGES[0] + index * DENSITY_STEP
                       for index in range(round((BIN_EDGES[-1] - BIN_EDGES[0]) / DENSITY_STEP) + 1))


@lru_cache(maxsize=512)
def _reflected_kernel(score, scores):
    """Return a Gaussian and its mirrors at the two ends of the scoring scale."""
    left_mirror, right_mirror = 2 * scores[0] - score, 2 * scores[-1] - score
    return tuple(exp(-0.5 * ((x - score) / DENSITY_BANDWIDTH) ** 2)
                 + exp(-0.5 * ((x - left_mirror) / DENSITY_BANDWIDTH) ** 2)
                 + exp(-0.5 * ((x - right_mirror) / DENSITY_BANDWIDTH) ** 2)
                 for x in scores)


def score_density(values, *, scores=DENSITY_SCORES, missing_at_floor=0):
    weighted_scores = Counter(values)
    if missing_at_floor:
        weighted_scores[scores[0]] += missing_at_floor
    if not weighted_scores:
        return []
    density = [0.0] * len(scores)
    for score, count in weighted_scores.items():
        for i, height in enumerate(_reflected_kernel(score, scores)):
            density[i] += count * height
    # Trapezoidal area across the reported grid gives density per one score point.
    area = DENSITY_STEP * (fsum(density) - 0.5 * (density[0] + density[-1]))
    return [round(point / area, 8) for point in density]


def _distribution(values, *, missing_at_floor=0, matches=None):
    """Measure a sample; any supplied unobserved floor values are counted separately upstream."""
    count = len(values) + missing_at_floor
    bins = [0] * (len(BIN_EDGES) - 1)
    bins[0] = missing_at_floor
    stats = {"count": count, "mean": None, "median": None, "stdev": None, "skew": None,
             "kurtosis": None, "min": None, "max": None, "bins": bins, "density": []}
    if matches is not None:
        stats["matchCount"] = len(matches)
    if not count:
        return stats

    lower = BIN_EDGES[0]
    for score in values:
        index = min(len(bins) - 1, int((score - lower) // BIN_WIDTH))
        bins[index] += 1
    average = (fsum(values) + missing_at_floor * lower) / count
    deviations = [score - average for score in values]
    floor_deviation = lower - average
    spread = sqrt((fsum(delta**2 for delta in deviations) + missing_at_floor * floor_deviation**2) / count)
    ordered = sorted(values)
    left, right = (count - 1) // 2 - missing_at_floor, count // 2 - missing_at_floor
    median = ((ordered[left] if left >= 0 else lower) + (ordered[right] if right >= 0 else lower)) / 2
    stats.update(mean=round(average, 4), median=round(median, 4), stdev=round(spread, 4),
                 min=ordered[0] if ordered and not missing_at_floor else lower,
                 max=ordered[-1] if ordered else lower,
                 density=score_density(values, missing_at_floor=missing_at_floor))
    if count >= SHAPE_MIN_COUNT and spread:
        def standardized_moment(power):
            return round((fsum((delta / spread)**power for delta in deviations)
                          + missing_at_floor * (floor_deviation / spread)**power) / count, 4)

        stats.update(skew=standardized_moment(3), kurtosis=standardized_moment(4))
    return stats


def _action_distribution(values, *, center, matches):
    bins = [0] * (len(ACTION_CALIBRATION_BIN_EDGES) - 1)
    for score in values:
        index = int((score - ACTION_CALIBRATION_BIN_EDGES[0]) // ACTION_CALIBRATION_BIN_WIDTH)
        bins[min(len(bins) - 1, index)] += 1
    return {"targetMean": center, "calibrationBins": bins, **_distribution(values, matches=matches)}


class ReplayDistributions:
    def __init__(self, *, include_related=False):
        self.include_related = include_related
        self.action_scores = defaultdict(list)
        self.shot_scores = defaultdict(list)
        self.axis_display = defaultdict(list)
        self.axis_raw = defaultdict(list)
        self.axis_unobserved = defaultdict(int)
        self.axis_provisional = defaultdict(int)
        self.axis_qualified = defaultdict(int)
        self.axis_profiled_players = defaultdict(set)
        self.axis_scored_players = defaultdict(set)
        self.axis_related_scores = defaultdict(list)
        self.axis_related_players = defaultdict(set)
        self.action_matches = defaultdict(set)
        self.shot_matches = defaultdict(set)
        self.axis_observed_matches = defaultdict(set)
        self.axis_unobserved_matches = defaultdict(set)
        self.axis_related_matches = defaultdict(set)
        self.position_matches = defaultdict(set)
        self.position_radar_means = defaultdict(list)
        self.position_ovrs = defaultdict(list)

    def add_action(self, effect, *, match):
        code = effect["code"]
        self.action_scores[code].append(effect["effect_score"])
        self.action_matches[code].add(match)
        if code == "G-SHOT":
            outcome = effect["outcome"]
            self.shot_scores[outcome].append(effect["effect_score"])
            self.shot_matches[outcome].add(match)

    def add_axis(self, row, *, player, match):
        axis = row["axis_id"]
        if player is not None:
            self.axis_profiled_players[axis].add(player)
        if row["direct_evidence"] == 0:
            self.axis_unobserved[axis] += 1
            self.axis_unobserved_matches[axis].add(match)
            if self.include_related and row.get("score_basis") == "RELATED":
                self.axis_related_scores[axis].append(row["display_score"])
                self.axis_related_matches[axis].add(match)
                if player is not None:
                    self.axis_related_players[axis].add(player)
            return
        if player is not None:
            self.axis_scored_players[axis].add(player)
        self.axis_observed_matches[axis].add(match)
        self.axis_display[axis].append(row["display_score"])
        self.axis_raw[axis].append(row["score"])
        if row["status"] == "OBSERVED":
            self.axis_qualified[axis] += 1
        else:
            self.axis_provisional[axis] += 1

    def add_profile(self, position, rows, *, match, ovr):
        floor = BIN_EDGES[0]
        self.position_matches[position].add(match)
        # Use direct display scores and the same missing-axis floor as the profile comparison.
        self.position_radar_means[position].append(
            fsum(row["display_score"] if row["direct_evidence"] else floor for row in rows) / len(rows)
        )
        if ovr is not None:
            self.position_ovrs[position].append(ovr)

    def result(self, action_config, axes, axis_target):
        actions = {code: _action_distribution(self.action_scores[code], center=center, matches=self.action_matches[code])
                   for code, center in action_config["means"].items()}
        actions["G-SHOT"]["byOutcome"] = {
            outcome: _action_distribution(self.shot_scores[outcome], center=center, matches=self.shot_matches[outcome])
            for outcome, center in action_config["shot_outcomes"].items()
        }
        axis_distributions = {}
        for axis in axes:
            axis_id = axis["id"]
            observed = self.axis_display[axis_id]
            missing = self.axis_unobserved[axis_id]
            observed_matches = self.axis_observed_matches[axis_id]
            profiled_players = len(self.axis_profiled_players[axis_id])
            scored_players = len(self.axis_scored_players[axis_id])
            axis_distributions[axis_id] = {
                "targetMean": axis_target, "observedCount": len(observed), "unobservedCount": missing,
                "provisionalCount": self.axis_provisional[axis_id], "qualifiedCount": self.axis_qualified[axis_id],
                "playerCoverage": {"profiledPlayers": profiled_players, "scoredPlayers": scored_players,
                                   "unscoredPlayers": profiled_players - scored_players},
                "observed": _distribution(observed, matches=observed_matches),
                "rawObserved": _distribution(self.axis_raw[axis_id], matches=observed_matches),
                "withUnobservedAs50": _distribution(
                    observed, missing_at_floor=missing, matches=observed_matches | self.axis_unobserved_matches[axis_id]),
            }
            if self.include_related:
                result = axis_distributions[axis_id]
                related = self.axis_related_scores[axis_id]
                related_only_players = len(self.axis_related_players[axis_id] - self.axis_scored_players[axis_id])
                scorable_players = scored_players + related_only_players
                related_matches = self.axis_related_matches[axis_id]
                result.update(scorableCount=len(observed) + len(related), relatedOnlyCount=len(related),
                              withRelated=_distribution(observed + related, matches=observed_matches | related_matches),
                              relatedOnly=_distribution(related, matches=related_matches))
                result["playerCoverage"].update(relatedOnlyPlayers=related_only_players, scorablePlayers=scorable_players,
                                                remainingUnscoredPlayers=profiled_players - scorable_players)
        positions = {}
        for position in dict.fromkeys(axis["position"] for axis in axes):
            means, ovrs = self.position_radar_means[position], self.position_ovrs[position]
            positions[position] = {"playerMatchCount": len(means), "matchCount": len(self.position_matches[position]),
                                   "sixAxisMean": round(fsum(means) / len(means), 4) if means else None,
                                   "ovrMean": round(fsum(ovrs) / len(ovrs), 4) if ovrs else None, "ovrCount": len(ovrs)}
        return {"binEdges": list(BIN_EDGES), "densityScores": list(DENSITY_SCORES),
                "actionCalibrationBinEdges": list(ACTION_CALIBRATION_BIN_EDGES),
                "densityBandwidth": DENSITY_BANDWIDTH, "densityMethod": "reflected_gaussian",
                "actions": actions, "axes": axis_distributions, "positions": positions}
