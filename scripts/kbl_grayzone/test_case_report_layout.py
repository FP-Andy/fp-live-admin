import unittest
from pathlib import Path
from unittest.mock import patch

import case_report_layout as layout
import report_inputs


class FakeFont:
    """한 글자를 글자 크기만큼으로 재는 글꼴 — 배포 시험에는 회사 글꼴이 없다."""
    def __init__(self,size):self.size=size
    def getlength(self,text):return len(text)*self.size
    def getbbox(self,text):return (0,0,len(text)*self.size,self.size)


def fake_font(folder,size,bold=False):return FakeFont(size)


def clip(length):
    event={'id':'review-1','number':1,'requestingTeam':'시험홈','requestType':'파울','reviewDurationSeconds':60}
    case={'title':'시험홈 vs 시험원정','date':'2026-12-24','events':[event]}
    commentary={'targetExplanation':'가'*40,'viewComment':'나'*60,'difficultyFactors':'라'*40,'callingReferee':'최초 콜 심판 미기재',
        'comparison':'','context':'마'*40,'assessment':'다'*length}
    return case,event,commentary


class LayoutFitTests(unittest.TestCase):
    def measure(self,length):
        case,event,commentary=clip(length)
        with patch.object(layout,'font_at',side_effect=fake_font):return layout.clip_layout(case,event,commentary,3,Path('.'))

    def test_photo_shrinks_before_the_page_is_refused(self):
        rows=[self.measure(n) for n in range(0,1400,20)]
        self.assertEqual((rows[0]['photoHeight'],rows[0]['overLines']),(layout.PHOTO_H,0))
        self.assertTrue(any(layout.PHOTO_MIN_H<=r['photoHeight']<layout.PHOTO_H and r['overLines']==0 for r in rows))
        self.assertGreater(rows[-1]['overLines'],0)
        over=[r['overLines'] for r in rows];self.assertEqual(over,sorted(over))
        self.assertTrue(all(r['photoHeight']==layout.PHOTO_MIN_H for r in rows if r['overLines']))

    def test_message_names_every_clip_that_is_too_long(self):
        text=layout.fit_message([(2,1),(4,3)])
        self.assertIn('판독 2 약 1줄',text);self.assertIn('판독 4 약 3줄',text)


class ComposeWordingTests(unittest.TestCase):
    def test_reversed_decision_uses_the_right_particle(self):
        for reason,expected in (('선언','‘선언’으로 번복'),('취소','‘취소’로 번복'),('골','‘골’로 번복')):
            self.assertIn(expected,report_inputs.compose({'recordedDecision':'번복','recordedReason':reason},{}))


if __name__=='__main__':unittest.main()
