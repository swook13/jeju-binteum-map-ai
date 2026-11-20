"""선택 기능 — Claude(공식 `anthropic` SDK)로 두 가지만 돕는다.

 1) plan(질문)   : 어떤 도구를 어떤 인자로 부를지 JSON으로 고른다. 엔진이 허용 목록으로 다시 검사한다.
 2) polish(카드) : 근거 카드를 쉬운 말로 다시 설명한다. 카드에 없는 숫자가 있거나 요약의 숫자가 빠지면 버린다.

원칙
 · AI는 숫자를 만들지 않는다. 숫자는 engine.py의 코드가 계산하고, AI가 쓴 문장은 검증을 통과해야 화면에 나간다.
 · 키·SDK·네트워크가 없거나 호출이 실패하면 규칙 모드로 돌아간다(엔진이 처리).
 · 키는 환경변수 ANTHROPIC_API_KEY로만 받고 저장·출력하지 않는다. 호출 횟수 상한은 LLM_MAX_CALLS(기본 200).
 · 거절(refusal)·응답 잘림은 서버 폴백 대신 규칙 모드로 처리한다.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import engine  # noqa: E402

PROMPT_DIR = HERE.parent / "prompts"
DEFAULT_MODEL = "claude-opus-5-5"
NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
MAX_REWRITE_CHARS = 900


class AIUnavailable(RuntimeError):
    """AI를 쓸 수 없는 이유(키·SDK 없음, 한도, 거절, 네트워크 등). 메시지는 사용자에게 그대로 보여 줄 수 있다."""


def numbers_in(text: str) -> set[str]:
    """글 속 숫자를 쉼표를 뺀 문자열 집합으로 돌려준다. 예: '491,039명 +4%' → {'491039', '4'}"""
    return {m.replace(",", "") for m in NUM.findall(text or "")}


def card_text(card: dict) -> str:
    """AI에게 줄 카드 내용(제목·요약·표·한계)."""
    parts = [f"제목: {card['title']}", f"요약: {card['summary']}"]
    t = card.get("table")
    if t:
        parts.append("표: " + " | ".join(str(h) for h in t["head"]))
        parts += [" | ".join(str(c) for c in r) for r in t["rows"][:15]]
    if card.get("cautions"):
        parts += ["한계:"] + [f"- {c}" for c in card["cautions"]]
    return "\n".join(parts)


def verify_rewrite(card: dict, text: str) -> tuple[bool, str]:
    """AI가 다시 쓴 문장이 카드와 어긋나지 않는지 검사한다. 반환: (통과 여부, 이유)."""
    text = (text or "").strip()
    if not text:
        return False, "빈 응답"
    if len(text) > MAX_REWRITE_CHARS:
        return False, "너무 깁니다"
    if "```" in text or "http" in text.lower():
        return False, "허용되지 않은 형식(코드블록·링크)"
    allowed = numbers_in(json.dumps(card, ensure_ascii=False))
    extra = numbers_in(text) - allowed
    if extra:
        return False, f"카드에 없는 숫자가 있습니다: {sorted(extra)[:3]}"
    missing = numbers_in(card["summary"]) - numbers_in(text)
    if missing:
        return False, f"요약의 숫자가 빠졌습니다: {sorted(missing)[:3]}"
    if engine.SENSITIVE.search(text):
        return False, "정치·쟁점 표현이 들어 있습니다"
    return True, "통과"


def parse_json_object(text: str) -> dict:
    s = (text or "").strip()
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("JSON을 찾지 못했습니다")
    obj = json.loads(s[i:j + 1])
    if not isinstance(obj, dict):
        raise ValueError("JSON 객체가 아닙니다")
    return obj


def _tools_text() -> str:
    lines = []
    for name, spec in engine.TOOLS.items():
        args = ", ".join(f"{k}: {v}" for k, v in spec["args"].items()) or "없음"
        lines.append(f"- {name}: {spec['doc']} / 인자: {args}")
    return "\n".join(lines)


def planner_system() -> str:
    text = (PROMPT_DIR / "planner.txt").read_text(encoding="utf-8")
    return text.replace("{{TOOLS}}", _tools_text()).replace("{{UNITS}}", ", ".join(engine.UNITS))


def polish_system() -> str:
    return (PROMPT_DIR / "polish.txt").read_text(encoding="utf-8")


class Assistant:
    def __init__(self, model: str | None = None, max_calls: int | None = None):
        self.model = model or os.environ.get("LLM_MODEL") or DEFAULT_MODEL
        try:
            self.max_calls = int(max_calls or os.environ.get("LLM_MAX_CALLS") or 200)
        except ValueError:
            self.max_calls = 200
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self._client = None
        self._sdk = None
        self._plans: dict[str, dict] = {}
        self._lock = threading.Lock()

    # ── 상태 ──────────────────────────────────────────────────────────────────────
    def check(self) -> tuple[bool, str]:
        try:
            self._get_client()
        except AIUnavailable as e:
            return False, str(e)
        if self.calls >= self.max_calls:
            return False, f"AI 호출 한도({self.max_calls}회)에 도달했습니다"
        return True, "사용 가능"

    def status(self) -> dict:
        ok, why = self.check()
        return {"available": ok, "reason": why, "model": self.model, "calls": self.calls, "max_calls": self.max_calls,
                "tokens_in": self.tokens_in, "tokens_out": self.tokens_out}

    # ── 호출 ──────────────────────────────────────────────────────────────────────
    def _get_client(self):
        if self._client is not None:
            return self._client
        try:
            import anthropic
        except ImportError:
            raise AIUnavailable("anthropic 패키지가 없습니다(pip install -r requirements-llm.txt)")
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise AIUnavailable("ANTHROPIC_API_KEY가 설정되지 않았습니다(.env 파일 확인)")
        self._sdk = anthropic
        self._client = anthropic.Anthropic(timeout=30.0, max_retries=1)
        return self._client

    def _ask(self, system: str, user: str, max_tokens: int) -> str:
        client = self._get_client()
        a = self._sdk
        with self._lock:
            if self.calls >= self.max_calls:
                raise AIUnavailable(f"AI 호출 한도({self.max_calls}회)에 도달했습니다")
            self.calls += 1
        try:
            resp = client.messages.create(
                model=self.model, max_tokens=max_tokens, system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": "low"},
            )
        except a.AuthenticationError:
            raise AIUnavailable("AI 키가 올바르지 않습니다")
        except a.PermissionDeniedError:
            raise AIUnavailable("AI 키에 이 모델을 쓸 권한이 없습니다")
        except a.NotFoundError:
            raise AIUnavailable(f"모델 이름을 찾을 수 없습니다: {self.model}")
        except a.BadRequestError as e:
            raise AIUnavailable(f"AI 요청 오류(모델 설정·잔액 확인): {str(getattr(e, 'message', ''))[:80]}")
        except a.RateLimitError:
            raise AIUnavailable("AI 사용량 제한에 걸렸습니다. 잠시 뒤 다시 시도하세요")
        except a.APITimeoutError:
            raise AIUnavailable("AI 응답이 늦어 규칙 모드로 처리합니다")
        except a.APIConnectionError:
            raise AIUnavailable("AI 서버에 연결하지 못했습니다(방화벽·인터넷 확인)")
        except a.APIStatusError as e:
            raise AIUnavailable(f"AI 서버 오류({e.status_code})")
        usage = getattr(resp, "usage", None)
        if usage is not None:
            with self._lock:
                self.tokens_in += getattr(usage, "input_tokens", 0) or 0
                self.tokens_out += getattr(usage, "output_tokens", 0) or 0
        if resp.stop_reason == "refusal":
            raise AIUnavailable("AI가 이 요청을 거절했습니다")
        if resp.stop_reason == "max_tokens":
            raise AIUnavailable("AI 응답이 잘렸습니다")
        return next((b.text for b in resp.content if b.type == "text"), "")

    # ── 기능 ──────────────────────────────────────────────────────────────────────
    def plan(self, question: str) -> dict:
        """질문 → {'tool': 이름|None, 'args': {...}}. 엔진이 clean_plan으로 다시 검사한다."""
        key = " ".join(question.split())
        with self._lock:
            if key in self._plans:
                return self._plans[key]
        text = self._ask(planner_system(), question, 2000)
        try:
            plan = parse_json_object(text)
        except ValueError:   # json.JSONDecodeError도 ValueError의 하위 클래스
            raise AIUnavailable("AI 응답을 JSON으로 읽지 못했습니다")
        with self._lock:
            self._plans[key] = plan
        return plan

    def polish(self, card: dict) -> tuple[str | None, str]:
        """카드 → (쉬운 설명 또는 None, 검증 결과 메모). 검증에 실패한 문장은 돌려주지 않는다."""
        if card.get("kind") not in ("answer", "check"):
            return None, "쉬운 설명 대상이 아닙니다"
        text = self._ask(polish_system(), card_text(card), 3000)
        ok, why = verify_rewrite(card, text)
        return (text.strip(), "AI 쉬운 설명: 숫자 검증 통과") if ok else (None, f"AI 쉬운 설명 생략: {why}")
