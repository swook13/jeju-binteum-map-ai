"""제주데이터허브 Open API 클라이언트 — 읽기 전용, 디스크 캐시, 이름 조각 분할 수집.

- 인증키는 환경변수 JEJU_PROJECT_KEY 로만 받는다(제출물에 키를 넣지 않는다).
  개발 중에는 `--key-file` 로 키가 든 파일 경로를 줄 수 있다.
- 요청: GET https://open.jejudatahub.net/api/proxy/{dataKey}/{projectKey}?파라미터
- 실측으로 확인한 제약(2026-11-18)
    · 한 번에 limit 100까지(120부터 HTTP 500), 페이지 넘기기 매개변수는 없다.
    · 데이터별 하루 1,000회 호출 한도.
    · companyName 필터는 부분 일치 → 이름 조각으로 나눠 받고 중복을 제거한다.
    · 날짜는 YYYYMMDD. 일별 기상은 2025년 날짜가 비어 있다(2024년 이전은 나온다).
- 같은 요청은 캐시에 저장해 재사용한다(호출 한도 절약, API 장애 대비).

사용:  python -I src/hub_client.py sync            (키는 .env 또는 환경변수 JEJU_PROJECT_KEY, 약 15분)
       python -I src/hub_client.py sync --key-file <키 파일> --only pop_local,weather --start 20240902 --end 20240929
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, deque
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import envfile  # noqa: E402

envfile.load_env()   # .env의 JEJU_PROJECT_KEY·AGENT_CACHE_DIR 등을 아래 상수보다 먼저 반영한다

BASE_URL = "https://open.jejudatahub.net/api/proxy"
MAX_LIMIT = 100
DEFAULT_CACHE = Path(os.environ.get("AGENT_CACHE_DIR") or Path.home() / ".jeju_agent_cache")

DATASETS = {
    "pharmacy": {"key": "taD8a8t1atabta1Dtt1tta6bt16ab16a", "title": "약국 정보", "id": 861},
    "hospital": {"key": "tbb1D1a1559at91ababaata1abtba58a", "title": "병·의원 정보", "id": 859},
    "pop_local": {"key": "Daaa1t3at3tt8a8DD3t55538t35Dab1t", "title": "읍면동 단위 내국인 유동인구", "id": 583},
    "pop_foreign_long": {"key": "1aabbD515b0t9ataDD055551D5b0t1t1", "title": "읍면동 단위 외국인 장기체류 유동인구", "id": 590},
    "pop_foreign_short": {"key": "t18b1bttt8abaDt51b8aat85ttaa8t5b", "title": "읍면동 단위 외국인 단기체류 유동인구", "id": 589},
    "weather_daily": {"key": "1aD5taat1attaa51Db1511b51ab9Da19", "title": "일별 기상 정보", "id": 579},
    "weather_station": {"key": "t1bab75a555a15715btaa7a5abaa1aab", "title": "기상관측소 정보", "id": 578},
    "bus_stop": {"key": "DD11ab6a6t11D16baaa1a2tD26ata161", "title": "버스 정류소 기본 정보", "id": 612},
    "bus_riders": {"key": "1b1ta1a1ba6t6a1ttt3bD6b1tb1t1D3t", "title": "일일 정류소별 버스 이용자 정보", "id": 613},
}
PLACE_SEEDS = ["약국", "의원", "병원", "제주", "서귀포", "한림", "애월", "조천", "구좌", "성산", "표선", "남원", "안덕",
               "대정", "한경", "이도", "일도", "삼도", "용담", "연동", "노형", "외도", "이호", "도두", "아라", "오라",
               "화북", "삼양", "건입", "동홍", "서홍", "대륜", "대천", "중문", "예래", "송산", "정방", "중앙", "천지",
               "효돈", "영천", "한의원", "치과", "내과", "정형", "소아", "피부", "안과", "산부인과"]


class HubError(RuntimeError):
    pass


class QuotaError(HubError):
    """데이터별 하루 호출 한도(1,000회)에 가까워 스스로 멈출 때."""


class HubClient:
    DAILY_CAP = 900   # 허브의 데이터별 하루 한도 1,000회보다 낮게 잡아 멈춘다(캐시된 요청은 세지 않는다)

    def __init__(self, project_key: str | None = None, cache_dir: Path | str | None = None,
                 offline: bool = False, pause: float = 0.25):
        self.key = (project_key or os.environ.get("JEJU_PROJECT_KEY", "")).strip()
        self.cache_dir = Path(cache_dir or DEFAULT_CACHE)
        self.offline = offline
        self.pause = pause
        self.network_calls = 0
        self._used: dict[str, int] = {}

    def _used_24h(self, dataset: str) -> int:
        """최근 24시간 안에 네트워크로 받아 캐시에 새로 쓴 요청 수(데이터별)."""
        if dataset not in self._used:
            folder, cutoff = self.cache_dir / dataset, time.time() - 24 * 3600
            self._used[dataset] = sum(1 for f in folder.glob("*.json") if f.stat().st_mtime >= cutoff) if folder.exists() else 0
        return self._used[dataset]

    def _path(self, dataset: str, params: dict) -> Path:
        blob = json.dumps([dataset, params], sort_keys=True, ensure_ascii=False)
        return self.cache_dir / dataset / (hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16] + ".json")

    def _fetch(self, dataset: str, params: dict) -> dict:
        url = f"{BASE_URL}/{DATASETS[dataset]['key']}/{self.key}?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": "jeju-data-agent/0.1", "Accept": "application/json"})
        last = ""
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return json.loads(r.read().decode("utf-8", "replace"))
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}"
                if e.code < 500:
                    break
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, http.client.HTTPException) as e:
                last = type(e).__name__
            time.sleep(1.5 * (attempt + 1))
        # 오류 메시지에 주소(=키)를 넣지 않는다
        raise HubError(f"{DATASETS[dataset]['title']} 호출 실패({last}) 요청={json.dumps(params, ensure_ascii=False)}")

    def query(self, dataset: str, **params) -> dict:
        """반환: {totCnt, hasMore, data, cached}. 같은 요청은 캐시에서 읽는다."""
        params = {k: v for k, v in params.items() if v not in (None, "")}
        params["limit"] = min(int(params.get("limit", MAX_LIMIT)), MAX_LIMIT)
        path = self._path(dataset, params)
        if path.exists():
            out = json.loads(path.read_text(encoding="utf-8"))
            out["cached"] = True
            return out
        if self.offline or not self.key:
            raise HubError("캐시에 없는 요청입니다. 인증키(JEJU_PROJECT_KEY)를 설정하거나 먼저 sync를 실행하세요.")
        if self._used_24h(dataset) >= self.DAILY_CAP:
            raise QuotaError(f"{DATASETS[dataset]['title']}: 최근 24시간 호출이 {self.DAILY_CAP}회에 닿아 멈춥니다(하루 한도 1,000회). 내일 다시 실행하면 이어서 받습니다.")
        time.sleep(self.pause)
        raw = self._fetch(dataset, params)
        out = {"totCnt": raw.get("totCnt"), "hasMore": raw.get("hasMore"), "data": raw.get("data") or [], "cached": False}
        self.network_calls += 1
        self._used[dataset] = self._used_24h(dataset) + 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out


def daterange(start: str, end: str):
    d, e = date(int(start[:4]), int(start[4:6]), int(start[6:])), date(int(end[:4]), int(end[4:6]), int(end[6:]))
    while d <= e:
        yield d.strftime("%Y%m%d")
        d += timedelta(days=1)


def harvest_by_name(client: HubClient, dataset: str, base: dict, seeds=PLACE_SEEDS, max_calls: int = 250, log=print):
    """이름(부분 일치) 조각으로 나눠 받아 중복을 제거한다. 허브가 알려 준 총건수에 닿을 때까지
    (큐가 비면) 지금까지 본 이름의 남은 글자를 드문 글자부터 모두 시도한다. 반환: (행 목록, 기대 총건수)."""
    expected = client.query(dataset, **base, limit=1).get("totCnt") or 0
    seen: dict[str, dict] = {}
    tried: set[str] = set()
    queue = deque(seeds)
    chars: Counter = Counter()
    calls, swept, stopped = 0, False, ""
    while len(seen) < expected and calls < max_calls:
        if not queue:
            if swept:
                break
            swept = True
            queue.extend(sorted((c for c in chars if c not in tried), key=lambda c: chars[c]))
            if not queue:
                break
        tok = queue.popleft()
        if tok in tried:
            continue
        tried.add(tok)
        try:
            res = client.query(dataset, **base, companyName=tok)
        except QuotaError as e:
            stopped = str(e)
            break
        calls += 1
        rows = res["data"]
        for r in rows:
            seen.setdefault(json.dumps(r, sort_keys=True, ensure_ascii=False), r)
            for ch in r.get("companyName") or "":
                if "가" <= ch <= "힣":
                    chars[ch] += 1
        if (res.get("totCnt") or 0) > len(rows):  # 잘렸으면 이 조각을 더 잘게 나눈다
            grams: Counter = Counter()
            for r in rows:
                n = r.get("companyName") or ""
                for size in (2, 3):
                    for i in range(len(n) - size + 1):
                        g = n[i:i + size]
                        if tok in g and g != tok and g not in tried:
                            grams[g] += 1
            for g, _ in reversed(grams.most_common(15)):
                queue.appendleft(g)
        elif not swept:  # 아직 쓰지 않은 글자도 후보에 넣는다
            for ch, _ in chars.most_common(40):
                if ch not in tried and ch not in queue:
                    queue.append(ch)
    log(f"  {DATASETS[dataset]['title']}: {len(seen)}/{expected}건 수집 (조각 {len(tried)}개, 이번 호출 {calls}회, 네트워크 호출 누계 {client.network_calls}회)")
    if stopped:
        log("  ⚠ " + stopped)
    return list(seen.values()), expected


def fetch_pop_local(client: HubClient, start: str, end: str, log=print) -> list[dict]:
    """읍면동 단위 내국인 유동인구: 하루씩 페이지네이션(7콜/일)으로 받는다(하루 약 688행)."""
    rows: list[dict] = []
    for d in daterange(start, end):
        chunk, total = fetch_all_pages(client, "pop_local", {"startDate": d, "endDate": d}, max_pages=10, log=lambda *_: None)
        rows += chunk
        log(f"  내국인 유동인구 {d}: {len(chunk)}/{total}행")
    return rows


def fetch_pop_foreign(client: HubClient, dataset: str, start: str, end: str, emds: list[str], log=print) -> list[dict]:
    """외국인 유동인구: 읍면동별로 받고, 100행을 넘으면 날짜 구간을 반으로 나눠 다시 받는다."""
    rows: list[dict] = []

    def one(e: str, s: str, t: str):
        res = client.query(dataset, startDate=s, endDate=t, emd=e)
        if (res.get("totCnt") or 0) > len(res["data"]) and s != t:
            days = list(daterange(s, t))
            mid = len(days) // 2
            one(e, days[0], days[mid - 1] if mid else days[0])
            one(e, days[mid], days[-1])
        else:
            rows.extend(res["data"])
    for e in emds:
        one(e, start, end)
    log(f"  {DATASETS[dataset]['title']}: {len(rows)}행 (읍면동 {len(emds)}곳)")
    return rows


def fetch_all_pages(client: HubClient, dataset: str, base: dict | None = None, max_pages: int = 60, log=print) -> tuple[list[dict], int]:
    """number=1..N 페이지네이션을 지원하는 허브 API(버스 정류소 등)를 끝까지 받는다."""
    rows: list[dict] = []
    expected = 0
    for page in range(1, max_pages + 1):
        res = client.query(dataset, **(base or {}), limit=MAX_LIMIT, number=page)
        if page == 1:
            expected = res.get("totCnt") or 0
        chunk = res["data"]
        rows.extend(chunk)
        if not res.get("hasMore") or not chunk:
            break
    log(f"  {DATASETS[dataset]['title']}: {len(rows)}/{expected}건 수집")
    return rows, expected


SEASON_LOCAL_CYCLES = {
    "2023-24": {
        "autumn": ("20231016", "20231022"),
        "winter": ("20240115", "20240121"),
        "spring": ("20240415", "20240421"),
        "summer": ("20240715", "20240721"),
    },
    "2024-25": {
        "autumn": ("20241014", "20241020"),
        "winter": ("20250113", "20250119"),
        "spring": ("20250407", "20250413"),
        "summer": ("20250714", "20250720"),
    },
    "2025-26": {
        "autumn": ("20251013", "20251019"),
        "winter": ("20260112", "20260118"),
        "spring": ("20260406", "20260412"),
        "summer": ("20260713", "20260719"),
    },
}
SEASON_FSHORT_CYCLES = {
    "2023-24": {
        "autumn": ("20231020", "20231022"),
        "winter": ("20240119", "20240121"),
        "spring": ("20240419", "20240421"),
        "summer": ("20240719", "20240721"),
    },
    "2024-25": {
        "autumn": ("20241018", "20241020"),
        "winter": ("20250117", "20250119"),
        "spring": ("20250411", "20250413"),
        "summer": ("20250718", "20250720"),
    },
    "2025-26": {
        "autumn": ("20251017", "20251019"),
        "winter": ("20260116", "20260118"),
        "spring": ("20260410", "20260412"),
        "summer": ("20260717", "20260719"),
    },
}
SEASON_WEATHER_CYCLES = {
    "2022": {
        "winter": ("20220108", "20220121"),
        "spring": ("20220408", "20220421"),
        "summer": ("20220708", "20220721"),
        "autumn": ("20221008", "20221021"),
    },
    "2023": {
        "winter": ("20230108", "20230121"),
        "spring": ("20230408", "20230421"),
        "summer": ("20230708", "20230721"),
        "autumn": ("20231008", "20231021"),
    },
    "2024": {
        "winter": ("20240108", "20240121"),
        "spring": ("20240408", "20240421"),
        "summer": ("20240708", "20240721"),
        "autumn": ("20241008", "20241021"),
    },
}
SEASON_LOCAL_PERIODS = SEASON_LOCAL_CYCLES["2025-26"]
SEASON_FSHORT_PERIODS = SEASON_FSHORT_CYCLES["2025-26"]
SEASON_WEATHER_PERIODS = SEASON_WEATHER_CYCLES["2024"]
BUS_RIDERS_DATES = {
    "summer": "20250715",
    "autumn": "20251015",
    "winter": "20260115",
    "spring": "20260415",
}


def fetch_bus_riders_seasons(client: HubClient, log=print) -> None:
    """허브 613(일일 정류소별 버스 이용자 정보) 4계절 정상 대표일과 2026-07 급감 이상치 메타를 저장한다."""
    rows: list[dict] = []
    counts: dict[str, int] = {}
    for sname, dt in BUS_RIDERS_DATES.items():
        chunk, exp = fetch_all_pages(client, "bus_riders", {"startDate": dt, "endDate": dt}, max_pages=90, log=lambda *_: None)
        counts[sname] = exp or len(chunk)
        for r in chunk:
            r["_season"] = sname
            rows.append(r)
        log(f"  4계절 버스 이용자({sname} {dt}): {len(chunk)}/{exp}행")
    anomaly_res = client.query("bus_riders", startDate="20260715", endDate="20260715", limit=5, number=1)
    anomaly_cnt = int(anomaly_res.get("totCnt") or 0)
    note = (
        f"4계절 대표일(2025-07-15/10-15, 2026-01-15/04-15) 전수 수집 {counts}; "
        f"2026-07-15 totCnt={anomaly_cnt}(허브 공지 '데이터 변경 ~2026.12초' 급감 이상치 검증)"
    )
    save_snapshot(client.cache_dir, "bus_riders_seasons", rows, sum(counts.values()), note)


def fetch_seasons(client: HubClient, log=print) -> None:
    """3개년 4계절 내국인·외국인 유동인구(2023-10~2026-07)와 3개년 4계절 기상(2022~2024)을 스냅샷으로 저장한다."""
    pl_rows: list[dict] = []
    for cycle, periods in SEASON_LOCAL_CYCLES.items():
        for sname, (s, e) in periods.items():
            for d in daterange(s, e):
                chunk, _ = fetch_all_pages(client, "pop_local", {"startDate": d, "endDate": d}, max_pages=10, log=lambda *_: None)
                for r in chunk:
                    r["_season"] = sname
                    r["_cycle"] = cycle
                    pl_rows.append(r)
        log(f"  4계절 내국인 유동인구({cycle}): 누계 {len(pl_rows)}행")
    save_snapshot(client.cache_dir, "pop_local_seasons", pl_rows, None, "2023-10~2026-07 3개년 4계절 각 7일(총 84일)")

    pf_rows: list[dict] = []
    pf_skipped: list[str] = []
    for cycle, periods in SEASON_FSHORT_CYCLES.items():
        for sname, (s, e) in periods.items():
            for d in daterange(s, e):
                try:
                    chunk, _ = fetch_all_pages(client, "pop_foreign_short", {"startDate": d, "endDate": d}, max_pages=10, log=lambda *_: None)
                except HubError as exc:
                    pf_skipped.append(d)
                    log(f"  [건너뜀] 외국인 단기 {d}: {exc}")
                    continue
                for r in chunk:
                    r["_season"] = sname
                    r["_cycle"] = cycle
                    pf_rows.append(r)
        log(f"  4계절 외국인 단기 유동인구({cycle}): 누계 {len(pf_rows)}행")
    pf_note = "2023-10~2026-07 3개년 4계절 각 3일(총 36일)" + (f" · Hub HTTP 500 제외: {','.join(pf_skipped)}" if pf_skipped else "")
    save_snapshot(client.cache_dir, "pop_foreign_short_seasons", pf_rows, None, pf_note)

    w_rows: list[dict] = []
    for cycle, periods in SEASON_WEATHER_CYCLES.items():
        for sname, (s, e) in periods.items():
            for d in daterange(s, e):
                for r in client.query("weather_daily", searchDate=d)["data"]:
                    r["_season"] = sname
                    r["_cycle"] = cycle
                    w_rows.append(r)
        log(f"  4계절 일별 기상({cycle}): 누계 {len(w_rows)}행")
    save_snapshot(client.cache_dir, "weather_seasons", w_rows, None, "2022~2024 3개년 4계절 각 14일(총 168일)")


def save_snapshot(cache_dir: Path, name: str, rows: list[dict], expected: int | None, note: str = "") -> Path:
    out = Path(os.environ.get("AGENT_SNAPSHOT_DIR") or cache_dir / "snapshots")
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{name}.json"
    meta = {"name": name, "fetched": date.today().isoformat(), "rows": len(rows), "expected": expected, "note": note}
    path.write_text(json.dumps({"meta": meta, "data": rows}, ensure_ascii=False), encoding="utf-8")
    return path


def cmd_sync(args) -> int:
    key = ""
    if args.key_file:
        key = Path(args.key_file).read_text(encoding="utf-8").strip()
    client = HubClient(project_key=key or None, cache_dir=args.cache_dir)
    if not client.key:
        print("인증키가 없습니다. JEJU_PROJECT_KEY 또는 --key-file 을 지정하세요.")
        return 2
    log = print
    start, end = args.start, args.end
    only = {s.strip() for s in (args.only or "").split(",") if s.strip()}
    default_items = {"pharmacy", "hospital", "pop_local", "weather", "bus", "seasons", "bus_riders"}
    unknown = only - (default_items | {"station", "pop_foreign"})
    if unknown:
        print(f"알 수 없는 항목: {sorted(unknown)} (pharmacy, hospital, pop_local, weather, bus, seasons, bus_riders, station, pop_foreign 중에서 고르세요)")
        return 2
    want = lambda n: n in (only or default_items)   # noqa: E731
    print(f"수집 구간 {start}~{end} · 캐시 {client.cache_dir}" + (f" · 항목 {sorted(only)}" if only else ""))
    try:
        if want("station"):
            st = client.query("weather_station")
            save_snapshot(client.cache_dir, "weather_station", st["data"], st.get("totCnt"))
            print(f"  관측소 {len(st['data'])}/{st.get('totCnt')}곳")
        if want("bus"):
            bus_rows, bus_exp = fetch_all_pages(client, "bus_stop", {}, max_pages=55, log=log)
            save_snapshot(client.cache_dir, "bus_stations", bus_rows, bus_exp, "제주 전체 버스 정류소(612)")
        if want("bus_riders"):
            fetch_bus_riders_seasons(client, log=log)
        if want("seasons"):
            fetch_seasons(client, log=log)
        for name in ("pharmacy", "hospital"):
            if want(name):
                rows, exp = harvest_by_name(client, name, {"openStatus": "영업/정상"}, max_calls=args.max_calls, log=log)
                save_snapshot(client.cache_dir, name, rows, exp, "영업/정상만, 이름 조각 분할 수집")
        local = None
        if want("pop_local"):
            local = fetch_pop_local(client, start, end, log=log)
            save_snapshot(client.cache_dir, "pop_local", local, None, f"{start}~{end}")
        if want("pop_foreign"):   # 기본 항목이 아니므로 --only pop_foreign 으로 요청했을 때만 받는다
            if local is None:
                local = json.loads((client.cache_dir / "snapshots" / "pop_local.json").read_text(encoding="utf-8"))["data"]
            emds = sorted({r["emd"] for r in local})
            for name in ("pop_foreign_long", "pop_foreign_short"):
                rows = fetch_pop_foreign(client, name, start, end, emds, log=log)
                save_snapshot(client.cache_dir, name, rows, None, f"{start}~{end}")
        if want("weather"):
            weather = []
            for d in daterange(start, end):
                weather += client.query("weather_daily", searchDate=d)["data"]
            save_snapshot(client.cache_dir, "weather_daily", weather, None, f"{start}~{end}")
            print(f"  일별 기상 {len(weather)}행")
    except QuotaError as e:
        print("⚠ " + str(e))
        return 3
    print(f"완료 · 네트워크 호출 {client.network_calls}회 · 스냅샷 {client.cache_dir / 'snapshots'}")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("sync", help="허브 데이터를 받아 캐시·스냅샷으로 저장")
    sp.add_argument("--key-file", help="인증키가 한 줄로 든 파일(개발용). 없으면 환경변수 사용")
    sp.add_argument("--cache-dir", help="캐시 폴더(기본: 사용자 홈의 .jeju_agent_cache)")
    sp.add_argument("--start", default="20240902", help="유동인구·기상 시작일 YYYYMMDD(기본 20240902)")
    sp.add_argument("--end", default="20240929", help="유동인구·기상 종료일 YYYYMMDD(기본 20240929, 4주)")
    sp.add_argument("--only", help="일부만 받기(쉼표 구분). 기본은 pharmacy,hospital,pop_local,weather,bus,seasons,bus_riders. 선택 항목: station,pop_foreign")
    sp.add_argument("--max-calls", type=int, default=700, help="약국·병의원 이름 조각 수집에 쓸 최대 호출 수(기본 700)")
    args = ap.parse_args()
    return cmd_sync(args)


if __name__ == "__main__":
    sys.exit(main())
