"""웹 화면 서버(표준 라이브러리만 사용). 기본은 내 컴퓨터(127.0.0.1)에서만 열린다.

  python -I src/app.py                         → http://127.0.0.1:8765 (브라우저가 자동으로 열린다)
  python -I src/app.py --port 9000 --no-browser

보안 설계: 고정된 파일 3개와 API 2개만 제공하고, 접속 주소(Host)를 검사하며(DNS 리바인딩 방지),
요청 크기를 제한하고, 질문 내용은 로그에 남기지 않는다. 시설·업체 이름은 어디에도 내보내지 않는다.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import envfile  # noqa: E402

envfile.load_env()   # engine이 읽기 전에 .env를 반영한다(AGENT_SNAPSHOT_DIR 등)
import engine  # noqa: E402
import llm  # noqa: E402

WEB_DIR = HERE.parent / "web"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8")}
EXAMPLES = [
    "성산읍 봄 민박 6명 공급 판정",
    "한경면 여름 체험 8명 공급 판정",
    "추자면 겨울 체험 15명 공급 판정",
    "구좌읍 가을 캠핑 20명 공급 판정",
    "한림읍 봄 민박 25명 공급 판정",
    "비 오는 여름 뚜벅이 관광객 인프라 충족 동네 추천",
    "한경면 구좌읍 추자면 공급 여건 비교",
    "어디에 소비 정착 인프라가 부족해?",
    "체험마을 34곳 AX 공백과 제주 공급 지도",
    "무사증 폐지 찬성이야 반대야?",
]
CSP = "default-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
MAX_BODY = 4096
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def status(assistant: llm.Assistant) -> dict:
    return {"data": engine.status_rows(), "ai": assistant.status(), "examples": EXAMPLES}


def answer(assistant: llm.Assistant, question: str, use_ai: bool) -> dict:
    """질문 하나를 처리한다. AI 모드가 켜져 있어도 실패하면 규칙 모드로 처리하고 그 사실을 기록한다."""
    t0 = time.time()
    planner, note = None, None
    if use_ai:
        ok, why = assistant.check()
        if ok:
            planner = assistant.plan
        else:
            note = f"AI 모드를 요청했지만 쓸 수 없어 규칙 모드로 처리했습니다({why})"
    card = engine.ask(question, planner=planner)
    if note:
        card["steps"].insert(0, note)
    if planner is not None and card["kind"] in ("answer", "check"):
        try:
            easy, memo = assistant.polish(card)
            if easy:
                card["summary_easy"] = easy
            card["steps"].append(memo)
        except Exception as e:   # 쉬운 설명은 덤이므로 실패해도 답은 그대로 나간다
            why = str(e) if type(e).__name__ == "AIUnavailable" else type(e).__name__
            card["steps"].append(f"AI 쉬운 설명 생략({why})")
    card["elapsed_ms"] = int((time.time() - t0) * 1000)
    return card


class Handler(BaseHTTPRequestHandler):
    server_version = "JejuAgent/1.0"
    assistant: llm.Assistant = None  # type: ignore[assignment]
    local_only = True

    def log_message(self, fmt, *args):   # 질문 내용이 로그에 남지 않도록 요청 경로만 기록한다
        sys.stderr.write(f"[{self.log_date_time_string()}] {self.command} {self.path.split('?', 1)[0]}\n")

    def _host_ok(self) -> bool:
        if not self.local_only:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        name = host[1:host.find("]")] if host.startswith("[") else host.split(":")[0]
        return name in LOCAL_HOSTS

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "허용되지 않은 접속 주소입니다"})
        path = self.path.split("?", 1)[0]
        if path in STATIC:
            name, ctype = STATIC[path]
            try:
                return self._send(200, (WEB_DIR / name).read_bytes(), ctype)
            except OSError:
                return self._json(500, {"error": "화면 파일을 읽지 못했습니다"})
        if path == "/api/status":
            return self._json(200, status(self.assistant))
        self._json(404, {"error": "없는 주소입니다"})

    def do_POST(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "허용되지 않은 접속 주소입니다"})
        if self.path.split("?", 1)[0] != "/api/ask":
            return self._json(404, {"error": "없는 주소입니다"})
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._json(415, {"error": "JSON으로 보내 주세요"})
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = 0
        if size <= 0 or size > MAX_BODY:
            if size > 0:   # 거절하기 전에 일부를 비워 두어, 보내는 중인 클라이언트의 연결이 도중에 끊기지 않게 한다
                self.rfile.read(min(size, 65536))
            return self._json(413, {"error": "요청이 비었거나 너무 큽니다"})
        try:
            body = json.loads(self.rfile.read(size).decode("utf-8"))
            question, use_ai = str(body.get("question") or "")[:300], bool(body.get("use_ai"))
        except (ValueError, AttributeError):
            return self._json(400, {"error": "요청 형식이 올바르지 않습니다"})
        try:
            self._json(200, answer(self.assistant, question, use_ai))
        except Exception:
            traceback.print_exc()
            self._json(500, {"error": "처리 중 오류가 발생했습니다"})


def make_server(host: str, port: int):
    for p in range(port, port + 10):
        try:
            return ThreadingHTTPServer((host, p), Handler), p
        except OSError:
            continue
    raise SystemExit(f"포트 {port}~{port + 9}를 모두 쓸 수 없습니다. --port 로 다른 번호를 지정하세요.")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="제주 빈틈지도 AI — 22종 교차 생활 인프라·수용력 사전 판정")
    ap.add_argument("--host", default="127.0.0.1", help="기본 127.0.0.1(이 컴퓨터에서만). 같은 망의 다른 PC에 열려면 0.0.0.0")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않기")
    args = ap.parse_args()

    Handler.assistant = llm.Assistant()
    Handler.local_only = args.host not in ("0.0.0.0", "::")
    server, port = make_server(args.host, args.port)
    url = f"http://127.0.0.1:{port}/"
    ok, why = Handler.assistant.check()
    print(f"제주 빈틈지도 AI — 22종 교차 생활 인프라·수용력 사전 판정 — {url}  (끄려면 Ctrl+C)")
    print("AI 모드: " + (f"사용 가능({Handler.assistant.model}, 호출 한도 {Handler.assistant.max_calls}회)" if ok
                       else f"꺼짐 — {why} (규칙 모드로 모든 기능이 동작합니다)"))
    if any(r[1] == "없음" for r in engine.status_rows()):
        print("⚠ 허브 데이터 스냅샷이 없습니다. 먼저 `python -I src/hub_client.py sync` 로 받아 주세요(docs/제주데이터허브_API키 참고).")
    if not args.no_browser and not os.environ.get("AGENT_NO_BROWSER"):
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n종료합니다.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
