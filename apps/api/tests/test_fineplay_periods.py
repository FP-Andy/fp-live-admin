"""구간 카드(H-2, 2026-12-03) — 저장·복원, 결과 JSON 직렬화, 사라진 클립 처리.

카드는 영상에 굽지 않고 결과 JSON 최상위 periods 로만 나간다:
    "periods": [{"beforeClipKey": "fpc-459-002", "kind": "FIRST_HALF", "label": "전반전"}]

Run: PYTHONPATH=apps/api:apps/api/tests python -m unittest test_fineplay_periods -v
"""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fineplay_append_clips as base  # noqa: E402
from app import fineplay_periods as periods  # noqa: E402
from app import highlight_jobs as jobs  # noqa: E402
from app.fineplay_plan import prepare_payload  # noqa: E402
from app.models import HighlightJob  # noqa: E402

RID = base.RID


def key(n: int) -> str:
    return f"fpc-{RID}-{n:03d}"


class RuleTests(unittest.TestCase):
    def test_normalize_defaults_one_line_and_cut(self):
        self.assertEqual(periods.normalize({"kind": "second_half"}), {"kind": "SECOND_HALF", "label": "후반전"})
        self.assertEqual(periods.normalize({"kind": "Q3", "label": ""}), {"kind": "Q3", "label": "3쿼터"})
        self.assertEqual(periods.normalize({"kind": "CUSTOM", "label": "결승\n 토너먼트"}),
                         {"kind": "CUSTOM", "label": "결승 토너먼트"})
        self.assertEqual(periods.normalize({"kind": "CUSTOM", "label": "가나다라마바사아자차카타파하"})["label"],
                         "가나다라마바사아자차카타")
        self.assertIsNone(periods.normalize({"kind": "CUSTOM", "label": "  "}))
        self.assertEqual(periods.normalize({"kind": "WHATEVER", "label": "승부차기"}),
                         {"kind": "CUSTOM", "label": "승부차기"})
        self.assertIsNone(periods.normalize(None))

    def test_clean_list_drops_blank_keys_and_duplicates(self):
        out = periods.clean_list([
            {"beforeClipKey": "a", "kind": "FIRST_HALF"},
            {"beforeClipKey": "a", "kind": "SECOND_HALF"},
            {"beforeClipKey": "", "kind": "Q1"},
            {"beforeClipKey": "b", "kind": "CUSTOM", "label": ""},
            "junk",
        ])
        self.assertEqual(out, [{"beforeClipKey": "a", "kind": "FIRST_HALF", "label": "전반전"}])

    def test_attach_serializes_and_drops_missing_clip_with_warning(self):
        payload = {"clips": [{"clipKey": "c-1"}, {"clipKey": "c-2"}]}
        meta = {"periods": [{"beforeClipKey": "c-1", "kind": "FIRST_HALF", "label": "전반전"},
                            {"beforeClipKey": "c-9", "kind": "SECOND_HALF", "label": "후반전"}]}
        warnings = periods.attach(payload, meta)
        self.assertEqual(json.loads(json.dumps(payload, ensure_ascii=False))["periods"],
                         [{"beforeClipKey": "c-1", "kind": "FIRST_HALF", "label": "전반전"}])
        self.assertEqual(len(warnings), 1)
        self.assertIn("c-9", warnings[0])

    def test_attach_without_cards_sends_no_key(self):
        payload = {"clips": [{"clipKey": "c-1"}], "periods": [{"beforeClipKey": "old"}]}
        self.assertEqual(periods.attach(payload, {}), [])
        self.assertNotIn("periods", payload)

    def test_prepare_payload_attaches_even_for_basic_and_records_warnings(self):
        meta = {"plan": {"tier": "basic"},
                "periods": [{"beforeClipKey": "c-1", "kind": "Q1"}, {"beforeClipKey": "gone", "kind": "Q2"}]}
        payload = prepare_payload({"clips": [{"clipKey": "c-1", "teamView": {"x": 1}}]}, meta)
        self.assertEqual(payload["periods"], [{"beforeClipKey": "c-1", "kind": "Q1", "label": "1쿼터"}])
        self.assertNotIn("teamView", payload["clips"][0])
        self.assertEqual(len(meta[periods.WARNINGS_META]), 1)
        prepare_payload({"clips": [{"clipKey": "c-1"}]}, {**meta, "periods": meta["periods"][:1]})

    def test_after_render_rules(self):
        entries = [(key(1), {"period": {"kind": "FIRST_HALF", "label": "전반전"}}), (key(2), {"period": None}),
                   (key(3), {"period": {"kind": "SECOND_HALF", "label": "후반전"}})]
        # 태깅 화면 일반 생성 — 통째로 바꾼다(옛 키의 카드는 번호가 다시 매겨져 틀린 자리라 버린다)
        meta = {"periods": [{"beforeClipKey": key(9), "kind": "Q1", "label": "1쿼터"}],
                periods.FROM_ENTRIES_META: True}
        jobs._fineplay_periods_after_render(meta, entries, append=False)
        self.assertEqual([p["beforeClipKey"] for p in meta["periods"]], [key(1), key(3)])
        self.assertNotIn(periods.FROM_ENTRIES_META, meta)
        # 키를 유지하는 재편집(표시 없음) — 저장된 카드를 그대로 둔다
        meta = {"periods": [{"beforeClipKey": key(9), "kind": "Q1", "label": "1쿼터"}]}
        jobs._fineplay_periods_after_render(meta, [(key(1), {})], append=False)
        self.assertEqual([p["beforeClipKey"] for p in meta["periods"]], [key(9)])
        # 클립 추가 — 저장된 카드에 새 클립 카드를 더한다
        jobs._fineplay_periods_after_render(meta, entries[2:], append=True)
        self.assertEqual([p["beforeClipKey"] for p in meta["periods"]], [key(9), key(3)])


class PeriodFlowTests(base.AppendProduceTests):
    """클립 추가 픽스처(#459 모양: 16클립, 001·008 지움)를 그대로 쓴다. 부모 테스트는 다시 돌리지 않는다."""

    def _meta(self):
        with base.fixture.SessionLocal() as db:
            return dict(db.get(HighlightJob, self.job_id).job_metadata or {})

    def test_put_get_saves_on_job_metadata_and_rejects_unknown_clip(self):
        url = f"/api/highlight/fineplay-jobs/{self.job_id}/periods"
        r = self.client.put(url, json={"periods": [
            {"beforeClipKey": key(2), "kind": "FIRST_HALF", "label": ""},
            {"beforeClipKey": key(10), "kind": "CUSTOM", "label": "후반 시작"}]})
        self.assertEqual(r.status_code, 200, r.text)
        # 다른 작업자·다른 PC — 서버에서 다시 읽어도 같다
        got = self.client.get(url).json()
        self.assertEqual(got["periods"], [
            {"beforeClipKey": key(2), "kind": "FIRST_HALF", "label": "전반전"},
            {"beforeClipKey": key(10), "kind": "CUSTOM", "label": "후반 시작"}])
        self.assertEqual(self._meta()["periods"], got["periods"])
        # 지운 클립(001)·없는 클립은 저장하지 않는다
        r = self.client.put(url, json={"periods": [{"beforeClipKey": key(1), "kind": "FIRST_HALF"}]})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(self.client.get(url).json()["periods"]), 2)
        # 비우기
        self.assertEqual(self.client.put(url, json={"periods": []}).status_code, 200)
        self.assertEqual(self.client.get(url).json()["periods"], [])

    def test_send_carries_periods_and_drops_card_of_deleted_clip(self):
        with base.fixture.SessionLocal() as db:
            job = db.get(HighlightJob, self.job_id)
            meta = dict(job.job_metadata or {})
            # 002 앞 카드 + 클립 검수에서 지운 001 앞에 남은 카드
            meta["periods"] = [{"beforeClipKey": key(1), "kind": "FIRST_HALF", "label": "전반전"},
                               {"beforeClipKey": key(10), "kind": "SECOND_HALF", "label": "후반전"}]
            job.job_metadata = meta
            db.commit()
        payload = self._send()
        self.assertEqual(payload["periods"], [{"beforeClipKey": key(10), "kind": "SECOND_HALF", "label": "후반전"}])
        self.assertIn(key(10), [c["clipKey"] for c in payload["clips"]])
        warnings = self.client.get(f"/api/highlight/fineplay-jobs/{self.job_id}/periods").json()["warnings"]
        self.assertEqual(len(warnings), 1)
        self.assertIn(key(1), warnings[0])

    def test_send_without_cards_has_no_periods_key(self):
        self.assertNotIn("periods", self._send())

    def test_append_new_clip_card_gets_its_key_after_render(self):
        url = f"/api/highlight/fineplay-jobs/{self.job_id}/periods"
        self.client.put(url, json={"periods": [{"beforeClipKey": key(2), "kind": "FIRST_HALF"}]})
        # 후반 시작 새 클립(V2 1~8초) 앞에 '후반전' 카드 — 키는 아직 모른다
        body = {"append": True, "clips": [
            {"start": 1.0, "end": 8.0, "team": "home", "sourceVideoId": base.V2, "isGoal": False,
             "scoreBefore": [0, 0], "scoreAfter": [0, 0], "period": {"kind": "SECOND_HALF", "label": ""}},
            {"start": 182.0, "end": 190.0, "team": "home", "sourceVideoId": base.V1, "isGoal": False,
             "scoreBefore": [0, 0], "scoreAfter": [0, 0]}]}
        with base.patch("app.main.highlight_default_storage", return_value=self.storage):
            r = self.client.post(f"/api/highlight/fineplay-jobs/{self.job_id}/produce", json=body)
        self.assertEqual(r.status_code, 200, r.text)
        new_keys = r.json()["clip_keys"]  # 시간 순: V1 182초 → 019, V2 1초 → 020
        self._render()
        stored = self.client.get(url).json()["periods"]
        self.assertEqual(stored, [{"beforeClipKey": key(2), "kind": "FIRST_HALF", "label": "전반전"},
                                  {"beforeClipKey": new_keys[1], "kind": "SECOND_HALF", "label": "후반전"}])
        payload = self._send()
        self.assertEqual([p["beforeClipKey"] for p in payload["periods"]], [key(2), new_keys[1]])


# 부모(클립 추가) 테스트는 그 파일에서 돈다 — 여기서 다시 돌리지 않는다.
for _name in [n for n in dir(base.AppendProduceTests) if n.startswith("test_")]:
    setattr(PeriodFlowTests, _name, None)

if __name__ == "__main__":
    unittest.main()
