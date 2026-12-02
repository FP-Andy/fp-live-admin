"""Summarize evidence used by the replay without exposing event or player rows."""

from collections import Counter, defaultdict

from .actions import DENIED_PROGRESSION, MODEL


class EvidenceCoverage:
    def __init__(self, models):
        self.models = models
        self.by_event_type = defaultdict(self._bucket)
        self.by_position = defaultdict(self._bucket)

    def _bucket(self):
        return {"eventCount": 0, "scoredEventCount": 0,
                "models": {model: {"scoredEventCount": 0, "primaryEventCount": 0, "preservedEventCount": 0,
                                   "basisCounts": Counter(), "unscoredReasons": Counter()}
                           for model in self.models}}

    def add_event(self, kind, position, effects, summary, missing):
        bases = defaultdict(set)
        primary = None
        for effect in effects:
            basis = effect["basis"]
            model = MODEL[basis]
            bases[model].add(basis)
            if DENIED_PROGRESSION in effect:
                bases[model].add(DENIED_PROGRESSION)
            if effect["code"] == summary.get("primary"):
                primary = model
        for bucket in (self.by_event_type[kind], self.by_position[position or "UNASSIGNED"]):
            bucket["eventCount"] += 1
            bucket["scoredEventCount"] += bool(effects)
            for model, used_bases in bases.items():
                bucket["models"][model]["scoredEventCount"] += 1
                bucket["models"][model]["basisCounts"].update(used_bases)
            if primary is not None:
                bucket["models"][primary]["primaryEventCount"] += 1
            if summary.get("pc_preserved"):
                bucket["models"]["PC"]["preservedEventCount"] += 1
            for reason in missing:
                bucket["models"][reason["modelId"]]["unscoredReasons"][reason["reason"]] += 1

    def result(self, positions, profile_counts, axes, *, excluded_count):
        for position in positions:
            group = self.by_position[position]
            by_axis = {key: stats for key, stats in axes.items() if key.startswith(position)}
            group["profileCount"] = profile_counts[position]
            group["axisIds"] = list(by_axis)
            for field in ("observed", "unobserved", "provisional", "qualified"):
                group[field + "AxisCount"] = sum(axis[field + "Count"] for axis in by_axis.values())
        return {"byEventType": dict(self.by_event_type), "byPosition": dict(self.by_position),
                "excludedEventCount": excluded_count}
