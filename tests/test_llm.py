"""AI 보조 모듈 시험 — 실제 API를 부르지 않는다(가짜 응답으로 검증 로직만 시험).

AI가 다시 쓴 문장은 (1) 카드에 없는 숫자가 있으면 (2) 요약의 숫자가 빠지면 (3) 쟁점 표현이 있으면 버려진다.
"""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import engine  # noqa: E402
import llm  # noqa: E402

CARD = {
    "kind": "answer", "title": "읍면동 생활 시설 비교",
    "summary": "한림읍 약국은 8곳이고 노형동은 33곳입니다. 인구 1만 명당 4.5곳과 7.9곳입니다(추정).",
    "table": {"head": ["지역", "약국"], "rows": [["한림읍", 8], ["노형동", 33]]},
    "cautions": ["수집률이 100%가 아니므로 순위는 바뀔 수 있습니다."], "sources": [], "coverage": ["약국 309건 수집"], "steps": [],
}


class Numbers(unittest.TestCase):
    def test_numbers_in(self):
        self.assertEqual(llm.numbers_in("491,039명 +4% 4.5곳"), {"491039", "4", "4.5"})

    def test_parse_json_object(self):
        self.assertEqual(llm.parse_json_object('설명 {"tool": null, "args": {}} 끝')["tool"], None)
        for bad in ("", "json 아님", "[1,2]"):
            with self.assertRaises(ValueError):
                llm.parse_json_object(bad)


class RewriteVerification(unittest.TestCase):
    def check(self, text):
        return llm.verify_rewrite(CARD, text)[0]

    def test_accepts_faithful_rewrite(self):
        self.assertTrue(self.check("한림읍 약국은 8곳, 노형동은 33곳이에요. 인구 1만 명당으로는 4.5곳과 7.9곳으로 추정됩니다."))

    def test_rejects_new_number(self):
        self.assertFalse(self.check("한림읍 약국은 8곳, 노형동은 33곳입니다. 4.5곳과 7.9곳이며 전국 평균은 12곳입니다."))

    def test_rejects_missing_summary_number(self):
        self.assertFalse(self.check("한림읍 약국은 8곳이고 노형동은 33곳입니다."))

    def test_rejects_rounding(self):
        self.assertFalse(self.check("한림읍 약국은 8곳, 노형동은 33곳, 1만 명당 약 5곳과 8곳입니다."))

    def test_rejects_politics_links_and_length(self):
        base = "한림읍 약국은 8곳, 노형동은 33곳, 1만 명당 4.5곳과 7.9곳입니다. "
        self.assertFalse(self.check(base + "이 정책에 찬성합니다."))
        self.assertFalse(self.check(base + "자세한 내용은 https://example.com 에서 보세요."))
        self.assertFalse(self.check(base + "가" * 900))
        self.assertFalse(self.check(""))


class FakeAssistant(llm.Assistant):
    """네트워크 없이 _ask만 바꿔 끼운 시험용."""

    def __init__(self, replies):
        super().__init__(model="fake-model", max_calls=3)
        self.replies = list(replies)
        self._client = object()   # 키·SDK 점검을 건너뛴다

    def _ask(self, system, user, max_tokens):
        if self.calls >= self.max_calls:
            raise llm.AIUnavailable(f"AI 호출 한도({self.max_calls}회)에 도달했습니다")
        self.calls += 1
        return self.replies.pop(0)


class AssistantFlow(unittest.TestCase):
    def test_plan_parses_and_caches(self):
        a = FakeAssistant(['{"tool": "compare_regions", "args": {"units": ["한림읍"]}}'])
        self.assertEqual(a.plan("한림읍 약국")["tool"], "compare_regions")
        self.assertEqual(a.plan("한림읍   약국")["tool"], "compare_regions")   # 공백만 다르면 캐시
        self.assertEqual(a.calls, 1)

    def test_plan_with_garbage_is_unavailable(self):
        with self.assertRaises(llm.AIUnavailable):
            FakeAssistant(["JSON이 아닙니다"]).plan("질문")

    def test_call_limit_stops_ai(self):
        a = FakeAssistant(['{"tool": null, "args": {}}'] * 5)
        for i in range(3):
            a.plan(f"질문 {i}")
        with self.assertRaises(llm.AIUnavailable):
            a.plan("질문 4")

    def test_polish_returns_none_when_verification_fails(self):
        a = FakeAssistant(["한림읍 약국은 100곳입니다."])
        text, memo = a.polish(CARD)
        self.assertIsNone(text)
        self.assertIn("생략", memo)

    def test_polish_skips_guard_and_help_cards(self):
        a = FakeAssistant([])
        self.assertEqual(a.polish({"kind": "guard", "title": "", "summary": ""})[0], None)

    def test_ai_plan_is_validated_by_engine(self):
        a = FakeAssistant(['{"tool": "compare_regions", "args": {"units": ["화성시"]}}'])
        card = engine.ask("제주 외국인 수가 왜 여러 개야?", planner=a.plan)
        self.assertEqual(card["route"]["mode"], "규칙")   # 허용 범위를 벗어난 계획은 버리고 규칙 모드로
        self.assertTrue(any("규칙 모드로 처리" in s for s in card["steps"]))

    def test_prompts_are_filled(self):
        text = llm.planner_system()
        self.assertNotIn("{{", text)
        for name in engine.TOOLS:
            self.assertIn(name, text)
        self.assertIn("노형동", text)


class Availability(unittest.TestCase):
    def test_reports_reason_without_key(self):
        old = os.environ.pop("ANTHROPIC_API_KEY", None)
        try:
            ok, why = llm.Assistant().check()
            self.assertFalse(ok)
            self.assertTrue(why)
        finally:
            if old is not None:
                os.environ["ANTHROPIC_API_KEY"] = old


if __name__ == "__main__":
    unittest.main()
