"""처음 쓰는 사람을 위한 실행 도우미: 패키지 확인 → .env 만들기 → 허브 데이터 확인 → 화면 실행.

run.bat이 호출한다. 한글 안내와 로직은 모두 여기(파이썬)에 두고, run.bat은 영문(ASCII)만 쓴다
(한글이 든 배치 파일은 cmd가 줄 중간에서 잘라 읽는 문제가 있어 피한다).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))


def say(msg: str = "") -> None:
    print(msg, flush=True)


def ensure_packages() -> bool:
    try:
        import openpyxl  # noqa: F401
        return True
    except ImportError:
        say("필요한 패키지 openpyxl 을 설치합니다...")
        result = subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")])
        if result.returncode != 0:
            say("[오류] 패키지 설치에 실패했습니다. 인터넷 연결과 pip 설정을 확인하세요.")
            return False
        return True


def ensure_env() -> None:
    env, example = ROOT / ".env", ROOT / ".env.example"
    if env.exists() or not example.exists():
        return
    shutil.copyfile(example, env)
    say(".env 파일을 만들었습니다. 메모장이 열리면 JEJU_PROJECT_KEY= 뒤에 허브 프로젝트 키를 붙여 넣고 저장하세요.")
    say("키를 받는 방법은 docs 폴더의 제주데이터허브_API키.md 를 보세요. (키 없이도 이미 받은 데이터가 있으면 화면은 열립니다)")
    try:
        subprocess.run(["notepad", str(env)])
    except OSError:
        say("메모장을 열지 못했습니다. .env 파일을 직접 편집하세요.")


def ask_yes_no(prompt: str) -> bool:
    try:
        return input(prompt + " [Y/n] ").strip().lower() in ("", "y", "yes")
    except EOFError:
        return False


def run_python(script: str, *args: str) -> int:
    return subprocess.run([sys.executable, "-I", "-X", "utf8", str(SRC / script), *args]).returncode


def main() -> int:
    if not ensure_packages():
        return 1
    ensure_env()
    import engine   # .env를 읽은 뒤에 불러와야 AGENT_SNAPSHOT_DIR 등이 반영된다
    if not engine.data_ready():
        say()
        say("허브 데이터가 아직 없습니다. 지금 받을까요? 약 20~25분이 걸리고 허브 7종(3개년 4계절 포함)을 받습니다.")
        if ask_yes_no("받으시겠어요?"):
            if run_python("hub_client.py", "sync") != 0:
                say("[오류] 데이터 받기를 끝내지 못했습니다. 위 메시지를 확인하세요.")
                return 1
        else:
            say("건너뜁니다. 화면은 열리지만 데이터를 받기 전에는 질문에 답하지 못합니다.")
    return run_python("app.py")


if __name__ == "__main__":
    sys.exit(main())
