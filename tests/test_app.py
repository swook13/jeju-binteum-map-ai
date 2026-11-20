"""웹 서버 시험 — 임시 포트에서 서버를 띄워 실제 HTTP로 호출한다(네트워크 밖으로 나가지 않는다)."""
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import app  # noqa: E402
import engine  # noqa: E402


class FakeAssistant:
    def __init__(self, ok=True):
        self.ok = ok

    def check(self):
        return (self.ok, "사용 가능" if self.ok else "꺼짐(시험)")

    def status(self):
        return {"available": self.ok, "reason": "", "model": "fake", "calls": 0, "max_calls": 10, "tokens_in": 0, "tokens_out": 0}

    def plan(self, q):
        return {"tool": "explain_foreigner_counts", "args": {}}

    def polish(self, card):
        return None, "AI 쉬운 설명 생략: 시험"


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.Handler.assistant = FakeAssistant(ok=False)
        app.Handler.local_only = True
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def call(self, path, body=None, headers=None, raw=None):
        data = raw if raw is not None else (json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None)
        h = {"Content-Type": "application/json"} if data is not None else {}
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_static_files_and_headers(self):
        for path, ctype in (("/", "text/html"), ("/app.css", "text/css"), ("/app.js", "text/javascript")):
            code, headers, body = self.call(path)
            self.assertEqual(code, 200, path)
            self.assertIn(ctype, headers["Content-Type"])
            self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertTrue(body)

    def test_status_shape(self):
        code, _, body = self.call("/api/status")
        d = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(set(d), {"data", "ai", "examples"})
        self.assertGreaterEqual(len(d["examples"]), 5)

    def test_ask_returns_card(self):
        code, _, body = self.call("/api/ask", {"question": "무사증 폐지 찬성이야 반대야?", "use_ai": False})
        card = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(card["kind"], "guard")
        self.assertIn("elapsed_ms", card)

    def test_ai_requested_but_unavailable_is_recorded(self):
        code, _, body = self.call("/api/ask", {"question": "제주 외국인 수가 왜 여러 개야?", "use_ai": True})
        card = json.loads(body)
        self.assertEqual(code, 200)
        self.assertTrue(any("규칙 모드로 처리했습니다" in s and "꺼짐(시험)" in s for s in card["steps"]))

    def test_rejects_bad_requests(self):
        self.assertEqual(self.call("/", headers={"Host": "evil.example.com"})[0], 403)
        self.assertEqual(self.call("/api/ask", raw=b"x", headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.call("/api/ask", raw=b'{"question":')[0], 400)
        self.assertEqual(self.call("/api/ask", raw=b"")[0], 413)
        self.assertEqual(self.call("/api/ask", raw=b"x" * 5000)[0], 413)
        self.assertEqual(self.call("/nothing")[0], 404)
        self.assertEqual(self.call("/../src/app.py")[0], 404)

    def test_non_utf8_body_is_rejected_not_crashed(self):
        code, _, _ = self.call("/api/ask", raw="한림읍".encode("cp949"))
        self.assertEqual(code, 400)


class AnswerFlow(unittest.TestCase):
    def test_ai_path_adds_polish_note(self):
        # 허브 데이터·엑셀 없이도 돌도록 도구를 가짜 카드로 바꿔 끼운다(처음 받은 컴퓨터에서도 시험이 통과해야 한다)
        stub = lambda: engine.make_card("check", "시험 카드", "요약 3", None, [], [], [], [])
        with mock.patch.dict(engine.TOOLS["explain_foreigner_counts"], {"fn": stub}):
            card = app.answer(FakeAssistant(ok=True), "아무 질문", True)
        self.assertEqual(card["route"]["mode"], "AI")
        self.assertTrue(any("AI 쉬운 설명" in s for s in card["steps"]))
        self.assertNotIn("summary_easy", card)   # 검증 실패 시 싣지 않는다

    def test_rule_mode_has_no_ai_notes(self):
        card = app.answer(FakeAssistant(ok=True), "무사증 찬성", False)
        self.assertEqual(card["kind"], "guard")


if __name__ == "__main__":
    unittest.main()
