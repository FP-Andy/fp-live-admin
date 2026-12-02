"""PSD 글자 색 — 줄에 색이 없으면 문서 기본 글자 스타일 색(보통 검정)을 쓴다.

2026-12 SUFA 승강 PO 시안: 대회명 레이어의 스타일 줄에 FillColor 가 없고 기본 스타일이
검정이었는데, 종전 코드는 흰색으로 정해 흰 띠 위 대회명이 안 보였다.
"""
import unittest

from app.highlight_template_editor import _text_style


class FakeLayer:
    def __init__(self, run_sheet, sheets, normal=0, transform=(1.0,)):
        self.engine_dict = {"StyleRun": {"RunArray": [{"StyleSheet": run_sheet}]}}
        self.resource_dict = {"StyleSheetSet": sheets, "TheNormalStyleSheet": normal}
        self.transform = transform


def sheet(fill):
    return {"Name": "표준 RGB", "StyleSheetData": {"FillColor": {"Values": fill}} if fill else {}}


class TextColorTest(unittest.TestCase):
    def test_run_color_wins(self):
        layer = FakeLayer({"StyleSheetData": {"FontSize": 43, "FillColor": {"Values": [1, 0.973, 0.973, 0.973]}}},
                          [sheet([1, 0, 0, 0])])
        self.assertEqual(_text_style(layer)["color"], "#F8F8F8")

    def test_missing_run_color_uses_document_default(self):
        # PO 시안 그대로 — 줄엔 색이 없고 기본 스타일이 검정.
        layer = FakeLayer({"StyleSheetData": {"FontSize": 60}}, [sheet([1, 0, 0, 0])])
        self.assertEqual(_text_style(layer)["color"], "#000000")

    def test_parent_sheet_preferred(self):
        layer = FakeLayer({"Parent": 1, "StyleSheetData": {"FontSize": 60}},
                          [sheet([1, 0, 0, 0]), sheet([1, 0, 0, 0.133])], normal=0)
        self.assertEqual(_text_style(layer)["color"], "#000022")

    def test_nothing_readable_falls_back_to_black_not_white(self):
        layer = FakeLayer({"StyleSheetData": {"FontSize": 60}}, [])
        self.assertEqual(_text_style(layer)["color"], "#000000")

    def test_broken_engine_data_still_returns_style(self):
        class Broken:
            engine_dict = {}
            resource_dict = {}
            transform = (1.0,)
        style = _text_style(Broken())
        self.assertEqual(style["color"], "#000000")
        self.assertEqual(style["size"], 40)


if __name__ == "__main__":
    unittest.main()
