""".env 파일을 읽어 환경변수로 넣는 작은 도구(표준 라이브러리만 사용).

- 이미 설정된 환경변수는 덮어쓰지 않는다. 값이 빈 줄(KEY=)은 무시한다.
- 값은 화면·로그에 출력하지 않는다.
"""
from __future__ import annotations

import os
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / ".env"


def load_env(path: Path | str | None = None) -> list[str]:
    """읽어서 새로 설정한 변수 이름 목록을 돌려준다(값은 돌려주지 않는다)."""
    p = Path(path) if path else DEFAULT_PATH
    if not p.is_file():
        return []
    applied = []
    for raw in p.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip("\"'")
        if key and value and key not in os.environ:
            os.environ[key] = value
            applied.append(key)
    return applied
