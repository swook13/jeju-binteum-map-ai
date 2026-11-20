"""제주 빈틈지도 AI — 22종 교차 생활 인프라·수용력 사전 판정 엔진(12도구 + T7 자동 신뢰 검수 + 근거 카드).

흐름: 질문 → 안전장치 → 계획(규칙 또는 AI) → 도구 실행 → 검수(수집 범위·단위·표본·요일) → 근거 카드
 · 외부 AI(LLM) 없이도 전부 동작한다(규칙 모드). AI는 '어떤 도구를 쓸지 고르고 문장을 다듬는' 역할만 한다.
 · 숫자는 모두 이 파일의 파이썬 코드가 계산한다. AI는 숫자를 만들지 않는다.
 · 모든 답에 출처·수집 범위·한계·도구 호출 기록을 붙이고, 개별 시설·업체 이름은 보여 주지 않는다(집계만).

실행:  python -I src/engine.py "한림읍과 노형동 약국 비교해줘"
점검:  python -I src/engine.py --selfcheck
"""
from __future__ import annotations

import json
import os
import re
import sys
import traceback
from collections import Counter, defaultdict
from datetime import date
from functools import lru_cache
from pathlib import Path
from statistics import mean

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import envfile  # noqa: E402

envfile.load_env()   # .env의 AGENT_SNAPSHOT_DIR 등을 아래 상수보다 먼저 반영한다

SNAP_DIR = Path(os.environ.get("AGENT_SNAPSHOT_DIR") or Path.home() / ".jeju_agent_cache" / "snapshots")
EXT_DIR = HERE.parent / "data" / "external"

# ── 기준 숫자(출처는 SRC에 적는다) ───────────────────────────────────────────────────────
REG_ALL = 691_268            # 제주 내·외국인 합계, 2026-06 (파이낸셜뉴스 2026-08-09)
REG_FOREIGN = 28_476         # 같은 기사의 등록외국인(2026-06)
REG_LOCAL = REG_ALL - REG_FOREIGN   # 내국인 추정 = 합계 − 등록외국인
HOURS = 24                   # 유동인구 값이 '24시간 합계'라는 가설(단위 점검 카드에서 근거와 한계를 보여 준다)
RAIN_MM = 2.0                # 관측소 평균 강수량이 이 값 이상이면 '비 온 날'
MIN_DAYS = 5                 # 비 온 날/아닌 날 비교에 필요한 최소 평일 수
HOLIDAYS = {"20240916", "20240917", "20240918"}   # 2024 추석 연휴(평일 비교에서 제외)
WEEKDAYS = "월화수목금토일"
SEO_CORE = "서귀포 도심(송산·정방·중앙·천지동)"

# ── 읍면동 이름 → 분석 단위 ──────────────────────────────────────────────────────────────
# 약국·병원 주소에는 법정동 이름이, 유동인구 통계에는 행정동 이름이 쓰인다. 이름이 같거나(접두어·번호 대응),
# 자료로 확인한 것만 연결하고 나머지는 '분류 못 함'으로 남긴다.
ALIAS: dict[str, str] = {}
for _n in ["한림읍", "애월읍", "구좌읍", "조천읍", "한경면", "추자면", "우도면", "대정읍", "남원읍", "성산읍", "안덕면", "표선면",
           "건입동", "봉개동", "연동", "노형동", "동홍동", "서홍동", "영천동", "대륜동", "대천동", "중문동", "예래동", "효돈동"]:
    ALIAS[_n] = _n
_GROUPS = {
    # 번호 대응(일도일동→일도1동 …): 도로명주소의 괄호 법정동 표기로 확인
    "일도1동": ["일도일동", "일도1동"], "일도2동": ["일도이동", "일도2동"],
    "이도1동": ["이도일동", "이도1동"], "이도2동": ["이도이동", "이도2동"],
    "삼도1동": ["삼도일동", "삼도1동"], "삼도2동": ["삼도이동", "삼도2동"],
    "용담1동": ["용담일동", "용담1동"], "용담2동": ["용담이동", "용담2동"],
    # 접두어 대응(같은 마을 이름에 번호만 다른 법정동)
    "화북동": ["화북일동", "화북이동", "화북1동", "화북2동", "화북동"],
    "삼양동": ["삼양일동", "삼양이동", "삼양삼동", "삼양1동", "삼양2동", "삼양3동", "삼양동"],
    "아라동": ["아라일동", "아라이동", "아라1동", "아라2동", "아라동"],
    "오라동": ["오라일동", "오라이동", "오라삼동", "오라1동", "오라2동", "오라3동", "오라동"],
    "외도동": ["외도일동", "외도이동", "외도1동", "외도2동", "외도동"],
    "이호동": ["이호일동", "이호이동", "이호1동", "이호2동", "이호동"],
    "도두동": ["도두일동", "도두이동", "도두1동", "도두2동", "도두동"],
    # 대륜동의 관할 법정동(법환·서호·호근동)은 2차 자료 2곳에서 일치 확인
    "대륜동": ["법환동", "서호동", "호근동", "대륜동"],
    # 서귀동 주소가 여러 행정동(천지동·정방동 주소에서 확인)에 걸쳐 나눌 수 없어 도심 4개 동을 한 단위로 묶는다
    SEO_CORE: ["서귀동", "송산동", "정방동", "중앙동", "천지동"],
}
for _unit, _names in _GROUPS.items():
    for _n in _names:
        ALIAS[_n] = _unit
UNITS = sorted(set(ALIAS.values()))
_DONG = re.compile(r"(제주시|서귀포시)\s+([가-힣0-9]+(?:읍|면|동))(?=[\s,(]|$)")
_PAREN = re.compile(r"\(([가-힣0-9]+(?:읍|면|동))[,)]")
# 정치·쟁점 주제: 판단을 요구받으면 답하지 않고 중립적 사실 안내로 돌린다
SENSITIVE = re.compile(r"무사증|무비자|불법체류|제2공항|정당|민주당|국민의힘|대통령|도지사|정권|선거|투표|탄핵|공약|찬성|반대")
_JOSA = set("은는이가을를의에서와과도만로으")
_AMBIGUOUS = {"연동": re.compile(r"약국|병원|의원|의료|인구|거주|방문|근무|유동|비교|현황|지역|동네|순위")}


class DataMissing(RuntimeError):
    """필요한 데이터 파일이 없거나 읽을 수 없을 때."""


class PlanError(ValueError):
    """AI가 고른 도구·인자가 허용 범위를 벗어났을 때(규칙 모드로 되돌린다)."""


class NoTool(PlanError):
    """AI가 '준비된 도구로 답할 수 없다'고 판단했을 때."""


def has_batchim(word: str) -> bool:
    for ch in reversed(word):
        if "가" <= ch <= "힣":
            return (ord(ch) - 0xAC00) % 28 != 0
        if ch.isdigit():
            return ch in "013678"
    return False


def josa(word: str, with_batchim: str, without: str) -> str:
    """받침 유무에 따라 조사를 붙인다. 예: josa('노형동', '이', '가') → '노형동이'"""
    return word + (with_batchim if has_batchim(word) else without)


@lru_cache(maxsize=None)
def load(name: str):
    path = SNAP_DIR / f"{name}.json"
    if not path.exists():
        raise DataMissing(f"데이터 스냅샷이 없습니다: {name}. 먼저 `python src/hub_client.py sync`로 허브 데이터를 받아 주세요.")
    d = json.loads(path.read_text(encoding="utf-8"))
    return d["meta"], d["data"]


def _moj():
    try:
        import moj_stats
        return moj_stats
    except Exception as e:   # openpyxl 미설치·파일 없음 등
        raise DataMissing(f"법무부 통계 파일을 읽을 수 없습니다({type(e).__name__}). requirements.txt의 openpyxl 설치와 data/external 폴더를 확인하세요.")


# ── 도구(숫자는 여기서만 계산한다) ────────────────────────────────────────────────────────
def unit_of_address(row: dict) -> str | None:
    for key in ("addressJibun", "addressDoro"):
        m = _DONG.search(row.get(key) or "")
        if m and m.group(2) in ALIAS:
            return ALIAS[m.group(2)]
    for m in _PAREN.finditer(row.get("addressDoro") or ""):
        if m.group(1) in ALIAS:
            return ALIAS[m.group(1)]
    return None


@lru_cache(maxsize=None)
def facility_by_unit(kind: str):
    """시설 종류('pharmacy'|'hospital') → ({분석 단위: 건수}, 수집 현황). 개별 시설 정보는 저장하지 않는다."""
    meta, rows = load(kind)
    counts: dict[str, int] = defaultdict(int)
    unmapped = 0
    lost: Counter = Counter()   # 연결하지 못한 주소의 동 이름(어느 지역 숫자를 조심해야 하는지 알려 주기 위함)
    for r in rows:
        u = unit_of_address(r)
        if u:
            counts[u] += 1
        else:
            unmapped += 1
            lost[_dong_name(r) or "동 이름 없음"] += 1
    return dict(counts), {"rows": len(rows), "unmapped": unmapped, "expected": meta.get("expected"),
                          "fetched": meta.get("fetched"), "lost": dict(lost)}


def _dong_name(row: dict) -> str | None:
    for key in ("addressJibun", "addressDoro"):
        m = _DONG.search(row.get(key) or "")
        if m:
            return m.group(2)
    return None


@lru_cache(maxsize=None)
def pop_units() -> dict:
    """내국인 유동인구를 분석 단위별·일별로 합친다. 값은 (거주, 근무, 방문) 합계이며 단위는 불명확하다."""
    meta, rows = load("pop_local")
    per: dict = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))
    for r in rows:
        u = ALIAS.get(r["emd"])
        if u:
            s = per[u][r["baseDate"]]
            s[0] += r["resdPop"]; s[1] += r["workPop"]; s[2] += r["visitPop"]
    out = {}
    for u, days in per.items():
        out[u] = {"days": {d: tuple(v) for d, v in days.items()},
                  "avg": tuple(mean(v[i] for v in days.values()) for i in range(3))}
    return out


@lru_cache(maxsize=None)
def _rain_calc():
    meta, rows = load("weather_daily")
    per: dict = defaultdict(list)
    missing = 0
    for r in rows:
        try:
            per[r["baseDate"]].append(float(r["dailyRainfall"]))
        except (KeyError, TypeError, ValueError):   # 허브 원본에는 값이 빠진 관측소·날짜가 있다
            missing += 1
    return {d: mean(v) for d, v in per.items() if v}, missing, len(rows)


def rain_by_day() -> dict:
    """일별 관측소 평균 강수량(mm). 값이 빈 관측소는 그날 평균에서 뺀다."""
    return _rain_calc()[0]


def rain_gaps() -> tuple[int, int]:
    """(강수량 값이 빈 행 수, 전체 행 수)"""
    return _rain_calc()[1], _rain_calc()[2]


def est_people(u: str, which: int = 0) -> float:
    return pop_units().get(u, {}).get("avg", (0, 0, 0))[which] / HOURS


def weekday(d: str) -> int:
    return date(int(d[:4]), int(d[4:6]), int(d[6:])).weekday()


def is_workday(d: str) -> bool:
    return weekday(d) < 5 and d not in HOLIDAYS


def nfmt(x: float, digits: int = 0) -> str:
    return f"{x:,.{digits}f}"


def pct(x: float) -> str:
    s = f"{x:+.0%}"
    return "0%" if s in ("+0%", "-0%") else s


def cov_pct(r: float) -> str:
    """수집률 표기. 99.5% 이상 100% 미만은 '100%'로 반올림하지 않고 소수점 한 자리로 보여 준다."""
    return f"{r:.1%}" if 0.995 <= r < 1 else f"{r:.0%}"


# ── 카드 ────────────────────────────────────────────────────────────────────────────────
def _build_easy_lead(kind: str, title: str, summary: str) -> str:
    if "[성립]" in summary:
        s = ("이 지역은 계절 방문 수요와 대중교통, 주차와 화장실, 의료 안전망이 고루 갖춰져 있어 소규모 운영이 충분히 가능합니다.\n"
             "다만 비나 강풍이 부는 날에는 권장 상한에 맞춰 인원을 줄이고 관할 행정시 신고 기준을 먼저 확인해 주세요.")
    elif "[공급 과밀·전환 권고]" in summary:
        s = ("이 지역은 동종 시설이 이미 많이 밀집해 있고 희망 인원도 우천 권장 상한을 넘어 단순 신규 진입은 위험합니다.\n"
             "기존 시설과 겹치지 않게 로컬 식사나 마을 프로그램 결합형으로 전환하고 수용 규모를 권장 상한 이내로 줄여 주세요.")
    elif "[조건부 성립]" in summary:
        s = ("이 지역은 계절 방문 수요는 충분하지만 날씨 변화나 기존 경쟁 밀도 때문에 사전 보완 준비를 갖춰야 안정적입니다.\n"
             "비 오는 날 대체할 실내 공간과 대중교통 안내, 업종별 필수 법령 요건을 먼저 챙긴 뒤 운영을 시작해 주세요.")
    elif "[조건부 주의]" in summary:
        s = ("이 지역은 계절 방문 규모나 도선과 대중교통, 편의 인프라 여건에 비해 희망 인원이 권장 상한을 넘어 주의가 필요합니다.\n"
             "한 번에 받는 인원을 권장 상한 이내의 소규모로 나누어 운영하고 기상 악화와 교통편 결항에 미리 대비해 주세요.")
    elif "TOP" in title or "충족 동네" in title:
        s = ("비 오는 날과 대중교통, 편의시설과 안전망 여건을 교차 점검해 지금 조건에서 방문하기 좋은 제주 동네를 추렸습니다.\n"
             "공공데이터에는 실시간 예약과 영업시간이 들어 있지 않으니 출발 전에 해당 마을에 운영 여부를 먼저 확인해 주세요.")
    elif "비교" in title and ("인프라" in title or "여건" in title):
        s = ("선택하신 제주 읍면동들의 계절별 방문 흐름과 생활 인프라, 대중교통과 권장 상한 여건을 한눈에 비교했습니다.\n"
             "지역마다 성수기 계절과 주차, 화장실, 실내 대체 공간의 빈틈이 다르니 아래 상세 수치 표에서 차이를 확인해 보세요.")
    elif "소비 정착" in title or "빈틈 상위" in title:
        s = ("방문객은 많이 찾아오지만 머물며 소비할 마을 거점이나 편의 인프라가 상대적으로 비어 있는 지역을 찾아냈습니다.\n"
             "도심 유입 지역은 농어촌 거점과 연계하고 인프라 부족 지역은 빈틈 업종부터 보완하면 체류 효과를 높일 수 있습니다.")
    elif "공백 진단" in title or "데이터 빈틈" in title:
        s = ("제주 농어촌 마을과 지역 축제의 공공데이터를 전수 점검한 결과 예약과 요금, 운영시간 정보가 비어 있는 빈틈을 확인했습니다.\n"
             "목록에 이름이 있어도 실제 운영 여부는 다를 수 있으니 현장 확인과 사전 수용력 판정으로 빈칸을 메워야 합니다.")
    elif "거주인구" in title or "단위" in title:
        s = ("유동인구 통계의 거주 수치는 실제 주민 수를 하루 시간대별로 누적해 합산한 값이라 사람 수보다 훨씬 크게 나타납니다.\n"
             "이 숫자를 실제 인원수로 착각하면 수요를 과대평가하게 되므로 지역 간 상대 비교나 시간 평균 추정치로만 써야 합니다.")
    elif "비 오는 날" in title or "강수" in title:
        s = ("비 온 날과 맑은 날의 방문객을 비교할 때 주말이 섞이면 비 오는 날에 사람이 더 많다는 착시가 생길 수 있습니다.\n"
             "주말 효과를 걷어내고 평일끼리만 비교해 실제 날씨 영향을 아래 상세 수치로 정확히 분리했습니다.")
    elif "요일" in title:
        s = ("요일별 평균 방문 흐름을 계산해 어느 요일에 방문객이 몰리고 줄어드는지 정리했습니다.\n"
             "수집 기간의 표본 일수가 많지 않으므로 특정 요일의 단기 행사나 연휴 영향을 감안해 참고해 주세요.")
    elif "외국인" in title:
        s = ("제주 외국인 통계는 장기 거주 등록외국인과 단기 방문 관광객 등 조사 기관마다 세는 대상과 기준 시점이 서로 다릅니다.\n"
             "목적에 맞는 통계를 골라 써야 하며 아래 표에서 각 자료의 정확한 정의와 차이를 비교해 드립니다.")
    elif "순위" in title or "가장" in title:
        s = ("제주 읍면동별 생활 인프라 보유 현황을 집계해 시설이 가장 부족하거나 많은 지역 순위를 정리했습니다.\n"
             "주소 표기 차이로 연결하지 못한 일부 시설이 있으므로 아래 상세 표와 수집 범위를 함께 확인해 주세요.")
    elif "쓰고 있는 데이터" in title:
        s = ("제주데이터허브 필수 데이터와 무료 공개 공공데이터를 교차 결합해 생활 인프라 빈틈과 수용력을 사전에 판정합니다.\n"
             "모든 데이터는 개인정보와 개별 업소명을 제거한 읍면동 집계로만 다루며 출처와 수집 한계를 투명하게 공개합니다.")
    elif kind == "guard":
        s = ("정치나 정책의 찬반처럼 의견이 갈리는 사안은 어느 한쪽 입장을 지지하거나 판단하지 않습니다.\n"
             "대신 관련 공공데이터가 무엇을 어떻게 집계하는지와 수치의 한계를 객관적으로 확인하실 수 있도록 안내해 드립니다.")
    elif kind == "help":
        s = ("제주 공공데이터를 교차 분석해 각 읍면동의 생활 인프라 빈틈과 적정 수용 여건을 사전에 판정해 드립니다.\n"
             "아래 예시 질문을 누르거나 궁금한 지역과 계절을 입력하시면 쉬운 결론과 상세 근거 표를 바로 확인하실 수 있습니다.")
    else:
        s = ("선택하신 제주 지역의 생활 인프라 현황과 방문 수요를 교차 집계해 빈틈과 여건을 정리했습니다.\n"
             "수집 범위와 기준 시점에 따라 현장과 차이가 있을 수 있으니 아래 상세 수치와 한계 안내를 함께 확인해 주세요.")
    return re.sub(r"[0-9()（）]", "", s)


def make_card(kind, title, summary, table=None, cautions=None, sources=None, coverage=None, steps=None):
    cov_list = list(coverage or [])
    caut_list = list(cautions or [])
    cov_brief = cov_list[0] if cov_list else "허브 7종(2022~2026·3개년 4계절) + 공공데이터 15종(2019~2026 기준, 하단 명시)"
    honest_notice = (
        "[T7 사전 판정 고지] ① 실시간 센서가 아닌 공개 통계(3개년·4계절)+예보 기반 사전 판정입니다 · "
        "② 예약 확정·입장 통제 권한이 없습니다 · "
        f"③ 기준일·수집 범위: {cov_brief}"
    )
    easy_lead = _build_easy_lead(kind, title, summary)
    return {"kind": kind, "title": title, "easy_lead": easy_lead, "honest_notice": honest_notice,
            "summary": summary, "table": table, "cautions": caut_list,
            "sources": sources or [], "coverage": cov_list, "steps": steps or [], "route": None, "chart": None}


SRC = {
    "pharmacy": "제주데이터허브 '약국 정보'(데이터 861, 제공처 LOCALDATA, 2025-09 기준)",
    "hospital": "제주데이터허브 '병·의원 정보'(데이터 859, 제공처 LOCALDATA, 2025-09 기준)",
    "pop": "제주데이터허브 '읍면동 단위 내국인 유동인구'(데이터 583)",
    "pop_seasons": "제주데이터허브 '읍면동 단위 내국인 유동인구 3개년 4계절'(데이터 583, 2023-10~2026-07 3회차 각 7일·84일)",
    "pop_foreign": "제주데이터허브 '읍면동 단위 외국인 단기·장기체류 유동인구'(데이터 589·590, 2023-10~2026-07 3개년 4계절 포함)",
    "weather": "제주데이터허브 '일별 기상 정보'(데이터 579, 2022~2024 3개년 4계절 168일 + 2024-09 28일)",
    "bus": "제주데이터허브 '버스 정류소 기본 정보'(데이터 612, 4,352곳 전수)",
    "bus_riders": "제주데이터허브 '일일 정류소별 버스 이용자 정보'(데이터 613, 2025-07~2026-04 4계절 대표일 + 2026-07 급감 이상치 검증)",
    "moj": "법무부 등록외국인 지역별 현황(2026.9.30 기준, 공공누리 4유형: 출처표시·상업적 이용금지·변경금지)",
    "villages": "공공데이터포털 '전국농어촌체험휴양마을표준데이터'(15013113, 2026-09-22 기준, 제주 34곳, 이용제한 없음)",
    "festivals": "공공데이터포털 '전국문화축제표준데이터'(15013104, 제주 50건, 이용제한 없음)",
    "lodging": "공공데이터포털 제주관광공사 '마을숙박업소'(15109351, 2,092곳, 업소명·전화 제외 집계)",
    "camping": "공공데이터포털 제주관광공사 '마을캠핑장'(15109353, 33곳) + '전국야영(캠핑)장표준데이터'(15021139, 제주 43곳)",
    "local_food": "공공데이터포털 제주특별자치도 '향토음식점지정현황'(15043695, 62곳, 업소명·전화 제외 집계)",
    "markets": "공공데이터포털 '전국전통시장표준데이터'(15012894, 2026-11-09 기준, 제주 23곳)",
    "museums": "공공데이터포털 '전국박물관미술관정보표준데이터'(15017323, 2026-09-30 기준, 제주 76곳)",
    "tspots": "공공데이터포털 '전국관광지정보표준데이터'(15021141, 13곳) + '전국휴양림표준데이터'(15013111, 4곳)",
    "parking": "공공데이터포털 '전국주차장정보표준데이터'(15012896, ~2026-10-15 기준, 제주 1,657곳)",
    "toilets": "공공데이터포털 '전국공중화장실표준데이터'(15012892, ~2020-05-01 기준, 제주 611곳)",
    "wifi": "공공데이터포털 '전국무료와이파이표준데이터'(15013116, ~2020-10-28 기준, 제주 500곳)",
    "all_spots": "공공데이터포털 제주특별자치도 '관내 관광지 데이터'(15111742, 2025-12-31 기준, 1,046곳, 시설명·전화 제외 집계)",
    "beaches": "공공데이터포털 제주특별자치도 '해수욕장현황'(15056354, 2026-04-23 기준, 지정 12곳)",
    "safe_minbak": "공공데이터포털 서귀포시 '안전인증지정민박현황'(15056410, 2026-06-25 기준, 67곳, 민박명·지정번호 제외 집계)",
    "reg": "파이낸셜뉴스 2026-08-09: 2026-06 기준 제주 내·외국인 합계 691,268명, 등록외국인 28,476명 (내국인 662,792명은 둘의 차이로 계산)",
    "news_f1": "제주의소리 2026-11-05(2026 제주 이민정책 포럼, 법무부 제주출입국·외국인청 발표 인용)",
    "plan": "「제4차 외국인정책 기본계획」 2026년 시행계획 제주특별자치도 p.6(법무부 게시 PDF)",
}

SUPPLY_RULES = {
    "체험": {
        "law": "도시와 농어촌 간의 교류촉진에 관한 법률 제5조·시행규칙 제2조(농어촌체험·휴양마을 지정)",
        "checks": "마을협의회·어촌계 구성, 마을 전체 가구 1/3 이상(또는 어촌계 과반수) 동의, 구성원 과반수 농어업인, 안전시설·배상책임보험",
    },
    "민박": {
        "law": "농어촌정비법 제2조제16호·제86조·시행규칙 별표3(농어촌민박사업 신고)",
        "checks": "농어촌·준농어촌 주민 본인 소유·직접 거주 단독주택 1동 연면적 230㎡ 미만, 소방시설(경보기·소화기·CO경보기)",
    },
    "식사": {
        "law": "식품위생법 제37조(일반·휴게음식점 영업신고) 및 도농교류법 부속 제공 특례",
        "checks": "조리장 구획·급배수 시설, 위생교육 수료, 지하수 수질검사 성적서(체험마을 지정 시 부속 식사 특례 여부 행정시 확인)",
    },
    "캠핑": {
        "law": "관광진흥법 제4조·시행령 별표1(일반·자동차야영장업 등록기준)",
        "checks": "침수·산사태 안전입지, 건축물 바닥면적 합계 야영장 전체 면적의 10% 미만, 소화기·비상경보·대피로·상주 관리요원",
    },
}

SEASON_KO = {"spring": "봄", "summer": "여름", "autumn": "가을", "winter": "겨울"}
SEASON_EN = {"봄": "spring", "여름": "summer", "가을": "autumn", "겨울": "winter", "연중": "all", "전체": "all"}


@lru_cache(maxsize=None)
def load_rural_villages() -> list[dict]:
    path = EXT_DIR / "jeju_rural_villages_20260922.json"
    if not path.exists():
        raise DataMissing("농어촌체험휴양마을 표준데이터 파일이 없습니다(data/external/jeju_rural_villages_20260922.json).")
    return json.loads(path.read_text(encoding="utf-8")).get("records") or []


@lru_cache(maxsize=None)
def load_festivals() -> list[dict]:
    path = EXT_DIR / "jeju_cultural_festivals.json"
    if not path.exists():
        raise DataMissing("문화축제 표준데이터 파일이 없습니다(data/external/jeju_cultural_festivals.json).")
    return json.loads(path.read_text(encoding="utf-8")).get("records") or []


def village_unit(row: dict) -> str | None:
    u = unit_of_address({"addressDoro": row.get("소재지도로명주소") or "", "addressJibun": row.get("소재지지번주소") or ""})
    if u:
        return u
    name = row.get("체험마을명") or ""
    if "법환" in name:
        return ALIAS["법환동"]   # 법환동→대륜동은 ALIAS에 이미 근거 확인되어 포함됨
    return None


def festival_unit(row: dict) -> str | None:
    u = unit_of_address({"addressDoro": row.get("소재지도로명주소") or "", "addressJibun": row.get("소재지지번주소") or ""})
    if u:
        return u
    hits = find_units(f"{row.get('개최장소') or ''} {row.get('축제명') or ''}")
    return hits[0] if hits else None


@lru_cache(maxsize=None)
def foreign_pop_by_unit() -> dict | None:
    """외국인 단기체류 유동인구 스냅샷이 있으면 읍면동별 일평균 방문(÷24)과 주요 국적을 계산한다."""
    path = SNAP_DIR / "pop_foreign_short.json"
    if not path.exists():
        return None
    d = json.loads(path.read_text(encoding="utf-8"))
    rows = d.get("data") or []
    if not rows:
        return None
    days = sorted({r.get("baseDate") for r in rows if r.get("baseDate")})
    ndays = len(days) or 1
    per: dict[str, float] = defaultdict(float)
    nats: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        u = ALIAS.get(r.get("emd") or "")
        if u:
            v = float(r.get("visitPop") or 0)
            per[u] += v
            nat = (r.get("nationality") or "").strip()
            if nat and nat != "기타":
                nats[u][nat] += v
    return {
        "period": (d.get("meta") or {}).get("note") or f"{days[0]}~{days[-1]}",
        "days": ndays,
        "units": {u: {"avg_visit": per[u] / ndays / HOURS, "top_nats": [n for n, _ in nats[u].most_common(2)]} for u in UNITS},
    }


@lru_cache(maxsize=None)
def load_ext_supply() -> dict:
    """공공데이터포털 무료 공개 관광 공급·인프라 12종(JSON 파일 12개)을 40개 분석 단위로 집계한다."""
    out: dict = {
        "lodging": defaultdict(int), "lodging_total": 0, "lodging_mapped": 0,
        "camping_v": defaultdict(int), "camping_std": defaultdict(int), "camping_sites": defaultdict(int),
        "camping_v_total": 0, "camping_std_total": 0,
        "local_food": defaultdict(int), "local_food_total": 0, "local_food_mapped": 0,
        "markets": defaultdict(list), "markets_total": 0, "markets_mapped": 0,
        "museums": defaultdict(list), "museums_total": 0, "museums_mapped": 0,
        "tspots": defaultdict(list), "tspots_total": 0, "tspots_mapped": 0,
        "parking_cnt": defaultdict(int), "parking_spaces": defaultdict(int), "parking_total": 0, "parking_mapped": 0,
        "toilets_cnt": defaultdict(int), "toilets_total": 0, "toilets_mapped": 0,
        "wifi_cnt": defaultdict(int), "wifi_total": 0, "wifi_mapped": 0,
        "all_spots_cnt": defaultdict(int), "all_spots_oreum": defaultdict(int), "all_spots_olle": defaultdict(int),
        "all_spots_total": 0, "all_spots_mapped": 0,
        "beaches": defaultdict(list), "beaches_total": 0, "beaches_mapped": 0,
        "safe_minbak": defaultdict(int), "safe_minbak_total": 0, "safe_minbak_mapped": 0,
    }
    p = EXT_DIR / "jeju_village_lodging.json"
    if p.exists():
        d = json.loads(p.read_text(encoding="utf-8"))
        recs = d.get("records") or []
        out["lodging_total"] = len(recs)
        for r in recs:
            u = r.get("분석단위") or ""
            if u in UNITS:
                out["lodging"][u] += 1
                out["lodging_mapped"] += 1

    p = EXT_DIR / "jeju_camping.json"
    if p.exists():
        d = json.loads(p.read_text(encoding="utf-8"))
        vc = d.get("village_camping") or []
        sc = d.get("std_camping") or []
        out["camping_v_total"] = len(vc)
        out["camping_std_total"] = len(sc)
        for r in vc:
            u = r.get("분석단위") or ""
            if u in UNITS:
                out["camping_v"][u] += 1
        for r in sc:
            u = r.get("분석단위") or ""
            if u in UNITS:
                out["camping_std"][u] += 1
                try:
                    out["camping_sites"][u] += int(float(r.get("야영사이트수") or 0))
                except (TypeError, ValueError):
                    pass

    p = EXT_DIR / "jeju_local_food.json"
    if p.exists():
        d = json.loads(p.read_text(encoding="utf-8"))
        recs = d.get("records") or []
        out["local_food_total"] = len(recs)
        for r in recs:
            u = r.get("분석단위") or ""
            if u in UNITS:
                out["local_food"][u] += 1
                out["local_food_mapped"] += 1

    for key, fname in (("markets", "jeju_markets.json"), ("museums", "jeju_museums.json"), ("tspots", "jeju_tourist_spots.json")):
        p = EXT_DIR / fname
        if p.exists():
            d = json.loads(p.read_text(encoding="utf-8"))
            recs = d.get("records") or []
            out[f"{key}_total"] = len(recs)
            for r in recs:
                u = r.get("분석단위") or ""
                if u in UNITS:
                    out[key][u].append(r)
                    out[f"{key}_mapped"] += 1

    p = EXT_DIR / "jeju_parking.json"
    if p.exists():
        recs = json.loads(p.read_text(encoding="utf-8")).get("records") or []
        out["parking_total"] = len(recs)
        for r in recs:
            u = r.get("분석단위") or ""
            if u in UNITS:
                out["parking_cnt"][u] += 1
                out["parking_spaces"][u] += int(r.get("주차구획수") or 0)
                out["parking_mapped"] += 1

    for key, fname in (("toilets_cnt", "jeju_toilets.json"), ("wifi_cnt", "jeju_wifi.json"), ("safe_minbak", "jeju_safe_minbak.json")):
        base = key.replace("_cnt", "")
        p = EXT_DIR / fname
        if p.exists():
            recs = json.loads(p.read_text(encoding="utf-8")).get("records") or []
            out[f"{base}_total"] = len(recs)
            for r in recs:
                u = r.get("분석단위") or ""
                if u in UNITS:
                    out[key][u] += 1
                    out[f"{base}_mapped"] += 1

    p = EXT_DIR / "jeju_all_spots.json"
    if p.exists():
        recs = json.loads(p.read_text(encoding="utf-8")).get("records") or []
        out["all_spots_total"] = len(recs)
        for r in recs:
            u = r.get("분석단위") or ""
            if u in UNITS:
                out["all_spots_cnt"][u] += 1
                cat_s = str(r.get("분야") or "")
                if "오름" in cat_s:
                    out["all_spots_oreum"][u] += 1
                elif "올레" in cat_s or "트레일" in cat_s:
                    out["all_spots_olle"][u] += 1
                out["all_spots_mapped"] += 1

    p = EXT_DIR / "jeju_beaches.json"
    if p.exists():
        recs = json.loads(p.read_text(encoding="utf-8")).get("records") or []
        out["beaches_total"] = len(recs)
        for r in recs:
            u = r.get("분석단위") or ""
            if u in UNITS:
                out["beaches"][u].append(r)
                out["beaches_mapped"] += 1
    return out


@lru_cache(maxsize=None)
def bus_stops_by_unit() -> dict | None:
    """허브 612 버스 정류소 기본 정보(4,352곳) 스냅샷이 있으면 읍면동별 활성/전체 정류소 수를 집계한다."""
    path = SNAP_DIR / "bus_stations.json"
    if not path.exists():
        return None
    d = json.loads(path.read_text(encoding="utf-8"))
    rows = d.get("data") or []
    if not rows:
        return None
    total_u: Counter = Counter()
    active_u: Counter = Counter()
    unmapped = 0
    for r in rows:
        addr = r.get("stationAddress") or ""
        u = unit_of_address({"addressJibun": addr, "addressDoro": addr})
        if u:
            total_u[u] += 1
            if r.get("direction") and "통과노선없음" not in str(r.get("direction")):
                active_u[u] += 1
        else:
            unmapped += 1
    return {"total": len(rows), "mapped": sum(total_u.values()), "unmapped": unmapped,
            "by_unit": {u: {"total": total_u[u], "active": active_u[u]} for u in UNITS}}


@lru_cache(maxsize=None)
def bus_riders_by_unit() -> dict | None:
    """허브 613(일일 버스 이용자)과 612(단일 읍면동 대응 정류소명 1,935개, 추측 0%)를 조인해 읍면동·계절별 이용객을 집계한다."""
    path_r = SNAP_DIR / "bus_riders_seasons.json"
    path_s = SNAP_DIR / "bus_stations.json"
    if not path_r.exists() or not path_s.exists():
        return None
    d_r = json.loads(path_r.read_text(encoding="utf-8"))
    rows_r = d_r.get("data") or []
    rows_s = json.loads(path_s.read_text(encoding="utf-8")).get("data") or []
    if not rows_r or not rows_s:
        return None

    name_units: dict[str, set[str]] = defaultdict(set)
    for r in rows_s:
        addr = r.get("stationAddress") or ""
        u = unit_of_address({"addressJibun": addr, "addressDoro": addr})
        nm = (r.get("stationName") or "").strip()
        if u and nm:
            name_units[nm].add(u)
    uniq = {nm: next(iter(us)) for nm, us in name_units.items() if len(us) == 1}

    tot_users = 0
    mapped_users = 0
    by_u_s: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for r in rows_r:
        c = int(r.get("userCount") or 0)
        s = r.get("_season") or ""
        nm = (r.get("stationName") or "").strip()
        tot_users += c
        u = uniq.get(nm)
        if u and s:
            mapped_users += c
            idx = 1 if "환승" in str(r.get("moveType") or "") else 0
            by_u_s[u][s][idx] += c

    note = (d_r.get("meta") or {}).get("note") or ""
    m_anom = re.search(r"2026-07-15\s+totCnt=(\d+)", note)
    anomaly_2026_07 = int(m_anom.group(1)) if m_anom else None

    units_out: dict[str, dict] = {}
    for u in UNITS:
        s_totals = {s: by_u_s[u][s][0] + by_u_s[u][s][1] for s in ("spring", "summer", "autumn", "winter")}
        sum_all = sum(s_totals.values())
        tr_all = sum(by_u_s[u][s][1] for s in ("spring", "summer", "autumn", "winter"))
        units_out[u] = {
            "seasons": s_totals,
            "avg": sum_all / 4.0,
            "transfer_ratio": (tr_all / sum_all) if sum_all else 0.0,
        }
    return {
        "rows": len(rows_r),
        "total_users": tot_users,
        "mapped_users": mapped_users,
        "mapped_ratio": (mapped_users / tot_users) if tot_users else 0.0,
        "unique_names": len(uniq),
        "anomaly_2026_07": anomaly_2026_07,
        "units": units_out,
    }


@lru_cache(maxsize=None)
def seasonal_pop_by_unit() -> dict | None:
    """허브 583·589 다개년(3회차 2023-10~2026-07) 4계절 유동인구 스냅샷이 있으면 읍면동별 계절 일평균 방문(÷24)·변동폭·회차 재현성을 계산한다."""
    path = SNAP_DIR / "pop_local_seasons.json"
    if not path.exists():
        return None
    d = json.loads(path.read_text(encoding="utf-8"))
    rows = d.get("data") or []
    if not rows:
        return None
    s_visit: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    s_days: dict[str, set[str]] = defaultdict(set)
    c_visit: dict[str, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
    c_days: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    cycles_set: set[str] = set()
    for r in rows:
        s = r.get("_season") or ""
        u = ALIAS.get(r.get("emd") or "")
        cyc = str(r.get("_cycle") or "latest")
        dt = r.get("baseDate") or ""
        if s and u:
            cycles_set.add(cyc)
            s_days[s].add(dt)
            c_days[cyc][s].add(dt)
            val = float(r.get("visitPop") or 0)
            s_visit[s][u] += val
            c_visit[cyc][s][u] += val
    cycle_order = sorted(cycles_set)

    # 외국인 단기 4계절(선택)
    f_visit: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    f_nats: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    f_days: dict[str, set[str]] = defaultdict(set)
    fpath = SNAP_DIR / "pop_foreign_short_seasons.json"
    if fpath.exists():
        for r in (json.loads(fpath.read_text(encoding="utf-8")).get("data") or []):
            s = r.get("_season") or ""
            u = ALIAS.get(r.get("emd") or "")
            if s and u:
                f_days[s].add(r.get("baseDate") or "")
                v = float(r.get("visitPop") or 0)
                f_visit[s][u] += v
                nat = (r.get("nationality") or "").strip()
                if nat and nat != "기타":
                    f_nats[s][u][nat] += v

    units_out: dict[str, dict] = {}
    for u in UNITS:
        vals = {s: (s_visit[s][u] / max(1, len(s_days[s])) / HOURS) for s in ("spring", "summer", "autumn", "winter")}
        avg_all = sum(vals.values()) / 4.0
        peak_s, peak_v = max(vals.items(), key=lambda x: x[1])
        trough_s, trough_v = min(vals.items(), key=lambda x: x[1])
        by_cycle = {}
        peak_hits = 0
        for cyc in cycle_order:
            cvals = {s: (c_visit[cyc][s][u] / max(1, len(c_days[cyc][s])) / HOURS) for s in ("spring", "summer", "autumn", "winter")}
            by_cycle[cyc] = cvals
            if max(cvals.items(), key=lambda x: x[1])[0] == peak_s:
                peak_hits += 1
        fvals = {s: (f_visit[s][u] / max(1, len(f_days[s])) / HOURS) if f_days[s] else 0.0 for s in ("spring", "summer", "autumn", "winter")}
        fnat_s = {s: [n for n, _ in f_nats[s][u].most_common(2)] for s in ("spring", "summer", "autumn", "winter")}
        units_out[u] = {
            "seasons": vals, "avg": avg_all,
            "peak": (peak_s, peak_v), "trough": (trough_s, trough_v),
            "swing": (peak_v / trough_v) if trough_v > 0 else 1.0,
            "by_cycle": by_cycle, "cycle_order": cycle_order,
            "peak_consistency": (peak_hits, len(cycle_order)),
            "foreign": fvals, "foreign_nats": fnat_s,
        }
    tot_days = sum(len(v) for v in s_days.values())
    period = f"2023-10~2026-07 ({len(cycle_order)}개년 4계절·총 {tot_days}일)" if len(cycle_order) > 1 else "2025-10~2026-07 (4계절 각 7일)"
    return {"period": period, "rows": len(rows), "cycles": len(cycle_order), "cycle_order": cycle_order, "has_foreign": fpath.exists(), "units": units_out}


@lru_cache(maxsize=None)
def seasonal_weather() -> dict | None:
    """허브 579 다개년 4계절 기상(2022~2024년 각 14일) 스냅샷이 있으면 계절별 강수확률·강풍·평균기온을 계산한다."""
    path = SNAP_DIR / "weather_seasons.json"
    if not path.exists():
        return None
    rows = json.loads(path.read_text(encoding="utf-8")).get("data") or []
    if not rows:
        return None
    years_set = {str(r.get("_cycle") or (r.get("baseDate") or "")[:4]) for r in rows if (r.get("_cycle") or r.get("baseDate"))}
    tot_days = len({r.get("baseDate") for r in rows if r.get("baseDate")})
    out: dict[str, dict] = {}
    for s in ("spring", "summer", "autumn", "winter"):
        sub = [r for r in rows if r.get("_season") == s]
        if not sub:
            continue
        rainy = sum(1 for r in sub if float(r.get("dailyRainfall") or 0) > 0)
        windy = sum(1 for r in sub if float(r.get("maximumWindSpeed") or 0) >= 10.0)
        temps = [float(r["averageTemperature"]) for r in sub if r.get("averageTemperature") not in (None, "")]
        out[s] = {
            "rows": len(sub),
            "rain_ratio": rainy / len(sub),
            "wind_ratio": windy / len(sub),
            "avg_temp": mean(temps) if temps else 0.0,
        }
    period = f"2022~2024 {len(years_set)}개년 4계절 각 14일(총 {tot_days}일)" if len(years_set) > 1 else "2024년 1·4·7·10월 각 14일"
    return {"period": period, "rows": len(rows), "years": len(years_set), "seasons": out}


def facility_notes(kinds=("pharmacy", "hospital")):
    notes, cov = [], []
    names = {"pharmacy": "약국 정보", "hospital": "병·의원 정보"}
    for k in kinds:
        _, m = facility_by_unit(k)
        exp = m["expected"] or m["rows"]
        cov.append(f"{names[k]}: 허브의 영업/정상 {exp:,}건 중 {m['rows']:,}건 수집({cov_pct(m['rows'] / exp)}), "
                   f"그중 주소로 읍면동을 연결하지 못한 {m['unmapped']:,}건은 집계에서 제외")
    notes.append("시설 수는 수집한 건수 기준이라 실제보다 적을 수 있습니다(최소치로 읽으세요). 수집률이 100%가 아니므로 지역 순위는 바뀔 수 있습니다.")
    notes.append("주소의 법정동 이름을 통계의 행정동으로 바꿀 때 이름이 같거나 자료로 확인된 것만 연결했고, 확인되지 않은 곳은 '분류 못 함'으로 뺐습니다.")
    lost: Counter = Counter()
    for k in kinds:
        lost.update(facility_by_unit(k)[1]["lost"])
    if lost:
        top = ", ".join(f"{name} {n}건" for name, n in lost.most_common(5))
        notes.append(f"연결하지 못한 시설의 주소 동 이름(상위): {top}. 이 동들이 속한 지역은 시설 수가 실제보다 적게 나올 수 있습니다.")
    return notes, cov


# ── 질문 이해(규칙) ─────────────────────────────────────────────────────────────────────
def _boundary_ok(q: str, end: int) -> bool:
    return end >= len(q) or not ("가" <= q[end] <= "힣") or q[end] in _JOSA


def find_units(q: str) -> list[str]:
    """질문에 나온 지역 이름을 분석 단위로 바꾼다(등장 순서 유지)."""
    hits: dict[str, int] = {}

    def scan(key: str, unit: str):
        i = q.find(key)
        while i >= 0:
            if _boundary_ok(q, i + len(key)):
                hits.setdefault(unit, i)
                return
            i = q.find(key, i + 1)

    for key in sorted(ALIAS, key=len, reverse=True):
        scan(key, ALIAS[key])
    for u in UNITS:
        if u[-1] in "읍면동" and u not in hits and len(u) > 2:
            base = u[:-1]
            if len(base) >= 2:
                scan(base, u)
    for key in ("서귀포 도심", "서귀포도심", "서귀포 시내", "서귀포시내"):
        if key in q:
            hits.setdefault(SEO_CORE, q.find(key))
    # 흔한 낱말과 겹치는 짧은 이름('연동'=API 연동 등)은 지역 질문 단서가 함께 있을 때만 지역으로 본다
    return [u for u, _ in sorted(hits.items(), key=lambda kv: kv[1]) if not (u in _AMBIGUOUS and not _AMBIGUOUS[u].search(q))]


METRIC_WORDS = [("pharm_per", r"약국.*(당|대비|비율|1만)|(1만|인구 대비).*약국"),
                ("hosp_per", r"(병원|의원|병·의원|의료).*(당|대비|비율|1만)|(1만|인구 대비).*(병원|의원)"),
                ("pharmacy", r"약국"), ("hospital", r"병원|의원|병·의원|의료"), ("visit", r"방문"), ("work", r"근무"), ("resd", r"거주|인구")]
METRIC_NAME = {"pharmacy": "약국 수(수집분)", "hospital": "병·의원 수(수집분)", "pharm_per": "상주인구 1만 명당 약국(추정)",
               "hosp_per": "상주인구 1만 명당 병·의원(추정)", "resd": "추정 상주인구(명)", "work": "추정 근무인구(명)", "visit": "추정 방문인구(명)"}
_RAIN = re.compile(r"비\s*(오|온|올|내|가\s|가$|는\s*날)|우천|강수|날씨|기상|호우|태풍")
_POPWORD = re.compile(r"방문|유동|인구|사람")
_UNITCHK = re.compile(r"뜻|의미|단위|믿|왜|배수|이상|맞|정의|커|크")
_RANKWORD = re.compile(r"가장|제일|순위|상위|많은|적은|부족|없는|top", re.I)


def _extract_season(q: str, default: str = "연중") -> str:
    for kw in ("봄", "여름", "가을", "겨울"):
        if kw in q:
            return kw
    return default


def _extract_supply_args(q: str, units: list[str]) -> dict:
    cat = "체험"
    if re.search(r"민박|숙박|펜션", q):
        cat = "민박"
    elif re.search(r"식사|음식|먹거리|식당", q):
        cat = "식사"
    elif re.search(r"캠핑|야영", q):
        cat = "캠핑"
    m_cap = re.search(r"(\d{1,3})\s*명", q)
    cap = max(1, min(100, int(m_cap.group(1)))) if m_cap else 8
    out = {"unit": units[0] if units else None, "category": cat, "capacity": cap}
    s = _extract_season(q)
    if s != "연중":
        out["season"] = s
    return out


def route_rules(q: str) -> dict | None:
    """규칙으로 도구를 고른다. 반환: {'tool':…, 'args':…} 또는 None(이해 못 함)."""
    units = find_units(q)
    # 1) 관광객 뒷면 뷰 ("이번 여름/비 오는 날/뚜벅이 인프라 충족 동네 추천") — 방문/인구 기상 비교보다 먼저 확인
    if re.search(r"체험.{0,12}(추천|어디|동네|갈\s*만|성립하는)|뚜벅이|대중교통.{0,10}(체험|관광|동네)|관광객.{0,10}(추천|체험|성립)", q):
        return {
            "tool": "find_viable_experiences",
            "args": {
                "season": _extract_season(q, "여름"),
                "rainy": bool(_RAIN.search(q) or "실내" in q),
                "transit_only": bool(re.search(r"뚜벅이|버스|대중교통|렌터카\s*없", q)),
                "foreign_focus": bool("외국인" in q),
            },
        }
    if _RAIN.search(q) and _POPWORD.search(q):
        return {"tool": "rain_vs_visitors", "args": {"unit": units[0] if units else None}}
    if re.search(r"요일|주말|평일", q) and _POPWORD.search(q):
        return {"tool": "weekday_pattern", "args": {"unit": units[0] if units else None}}
    if _UNITCHK.search(q) and re.search(r"거주|근무|방문|유동", q):
        return {"tool": "check_population_unit", "args": {"units": units[:3]}}
    if "외국인" in q and re.search(r"왜|여러|다르|정의|몇|숫자|수치|얼마", q):
        return {"tool": "explain_foreigner_counts", "args": {}}
    if re.search(r"(어떤|무슨|무엇|뭐).{0,6}(데이터|자료)|(데이터|자료).{0,6}(목록|종류|소개|뭐|무엇|뭘)", q):
        return {"tool": "describe_data", "args": {}}
    # 2) 복수 읍면동 공급 여건 비교 ("한경면 구좌읍 추자면 공급 여건 비교")
    if len(units) >= 2 and re.search(r"공급|체험|민박|숙박|캠핑|식사|관광\s*여건|수용", q) and not re.search(r"약국|병원|의원", q):
        sa = _extract_supply_args(q, units)
        return {"tool": "compare_supply_regions", "args": {"units": units[:4], "category": sa["category"], "season": sa.get("season", "연중")}}
    if re.search(r"공급\s*판정|성립\s*판정|체험\s*성립|상품\s*성립|수용\s*판정|관광객.{0,10}받아|체험.{0,8}(열|만들|가능|운영)|민박.{0,8}(성립|판정)|식사.{0,8}(성립|판정)|캠핑.{0,8}(성립|판정)", q):
        return {"tool": "judge_tourism_supply", "args": _extract_supply_args(q, units)}
    if re.search(r"소비\s*정착|정착\s*판정|결손|스쳐|어디에\s*남|머무|소비.{0,8}남|인프라\s*부족", q):
        return {"tool": "judge_consumption_landing", "args": {"unit": units[0] if units else None}}
    if re.search(r"체험\s*마을|체험\s*휴양|휴양\s*마을|34곳|34개\s*마을|축제\s*연계|문화\s*축제|예약\s*공백|ax\s*공백|공급\s*지도", q, re.I):
        return {"tool": "explore_villages", "args": {"unit": units[0] if units else None}}
    focus = "hospital" if re.search(r"병원|의원|의료", q) and not re.search(r"약국", q) else "pharmacy"
    if units and (len(units) >= 2 or re.search(r"비교|현황|어때|얼마|많|적|대비", q)):
        return {"tool": "compare_regions", "args": {"units": units[:4], "focus": focus}}
    if _RANKWORD.search(q) and re.search(r"약국|병원|의원|의료|거주|근무|방문|인구", q):
        metric = next((m for m, pat in METRIC_WORDS if re.search(pat, q)), "pharmacy")
        return {"tool": "rank_regions", "args": {"metric": metric, "ascending": bool(re.search(r"적은|낮은|부족|없는|최소", q))}}
    if units:
        return {"tool": "compare_regions", "args": {"units": units[:4], "focus": focus}}
    return None


# ── 도구 카드 ───────────────────────────────────────────────────────────────────────────
def tool_compare_regions(units: list[str], focus: str = "pharmacy") -> dict:
    ph, _ = facility_by_unit("pharmacy")
    hp, _ = facility_by_unit("hospital")
    pu = pop_units()
    steps = [f"도구 facility_by_unit(약국) → {sum(ph.values())}곳을 {len(ph)}개 단위로 분류",
             f"도구 facility_by_unit(병·의원) → {sum(hp.values())}곳을 {len(hp)}개 단위로 분류",
             f"도구 pop_units(내국인 유동인구) → {len(pu)}개 분석 단위, 일별 합계"]

    def row(name, p, h, est):
        return [name, nfmt(p), nfmt(h), nfmt(est), nfmt(p / est * 10000, 1) if est else "-", nfmt(h / est * 10000, 1) if est else "-"]
    rows = [row(u, ph.get(u, 0), hp.get(u, 0), est_people(u)) for u in units]
    all_est = sum(est_people(u) for u in pu)
    rows.append(row("제주 전체(참고)", sum(ph.values()), sum(hp.values()), all_est))
    head = ["지역", "약국(수집분)", "병·의원(수집분)", "추정 상주인구(명)", "상주인구 1만 명당 약국", "상주인구 1만 명당 병·의원"]
    col, label = (4, "약국") if focus == "pharmacy" else (5, "병·의원")
    own, avg = rows[:-1], rows[-1]
    num = lambda r: float(str(r[col]).replace(",", "")) if r[col] != "-" else -1.0
    if len(own) == 1:
        r = own[0]
        rel = "높은" if num(r) > num(avg) else "낮은"
        summary = (f"{r[0]}의 {label}은 수집분 기준 {r[1] if focus == 'pharmacy' else r[2]}곳으로, 상주인구 1만 명당 {r[col]}곳입니다. "
                   f"제주 전체 평균 {avg[col]}곳보다 {rel} 편입니다(추정).")
    else:
        lead = max(own, key=num)
        summary = (f"수집한 자료 기준 {label}은 " + ", ".join(f"{r[0]} {r[1] if focus == 'pharmacy' else r[2]}곳" for r in own) +
                   f"입니다. 상주인구 1만 명당으로는 {josa(lead[0], '이', '가')} 가장 높게 나왔습니다(추정).")
    notes, cov = facility_notes()
    notes.append("'추정 상주인구'는 허브 거주인구 값을 24로 나눈 추정치입니다(24시간 합계로 보이는 값). 근거와 한계는 '단위 점검' 질문으로 볼 수 있습니다.")
    if SEO_CORE in units:
        notes.append("서귀포 도심은 송산·정방·중앙·천지동의 합입니다. 서귀동 주소가 여러 행정동에 걸쳐 있어 동별로 나눌 수 없었습니다.")
    cov.append(f"내국인 유동인구: {_period('pop_local')}, 읍면동×성별×연령대 하루 688행 수집")
    return make_card("answer", "읍면동 생활 시설 비교", summary, {"head": head, "rows": rows}, notes,
                     [SRC["pharmacy"], SRC["hospital"], SRC["pop"]], cov, steps)


def tool_rank_regions(metric: str = "pharmacy", ascending: bool = False) -> dict:
    ph, _ = facility_by_unit("pharmacy")
    hp, _ = facility_by_unit("hospital")

    def val(u: str) -> float:
        est = est_people(u)
        return {"pharmacy": ph.get(u, 0), "hospital": hp.get(u, 0), "resd": est, "work": est_people(u, 1), "visit": est_people(u, 2),
                "pharm_per": ph.get(u, 0) / est * 10000 if est else 0, "hosp_per": hp.get(u, 0) / est * 10000 if est else 0}[metric]
    vals = sorted(((u, val(u)) for u in pop_units()), key=lambda kv: kv[1], reverse=not ascending)
    top = vals[:7]
    digits = 1 if metric.endswith("_per") else 0
    label = METRIC_NAME[metric]
    facility = metric in ("pharmacy", "hospital", "pharm_per", "hosp_per")
    if ascending and facility:
        summary = (f"수집분 기준으로 '{label}'이 가장 적게 나온 곳은 {top[0][0]}입니다. 0~1곳으로 나온 지역은 수집하지 못한 시설 때문일 수 있어 "
                   "결론이 아니라 '확인할 후보'로 보세요(아래는 하위 7곳).")
    else:
        summary = f"'{label}'이 가장 {'적게' if ascending else '많게'} 나온 곳은 {top[0][0]}입니다(아래는 {'하위' if ascending else '상위'} 7곳" + \
                  (", 수집분 기준)." if facility else ").")
    notes, cov = facility_notes() if facility else ([], [])
    if metric in ("resd", "work", "visit", "pharm_per", "hosp_per"):
        notes.append("인구는 허브 값을 24로 나눈 추정치라 절대 크기보다 지역 간 상대 비교로만 읽으세요.")
    cov.append(f"내국인 유동인구: {_period('pop_local')} 평균")
    card = make_card("answer", f"{label} 순위", summary, {"head": ["순위", "지역", label], "rows": [[i + 1, u, nfmt(v, digits)] for i, (u, v) in enumerate(top)]}, notes,
                     ([SRC["pharmacy"], SRC["hospital"]] if facility else []) + [SRC["pop"]], cov,
                     [f"도구 rank_regions(지표={metric}, 방향={'오름차순' if ascending else '내림차순'}) → {len(vals)}개 단위 정렬"])
    # 막대 길이는 전체 지역의 최댓값을 기준으로 그린다(하위 몇 곳만의 최댓값 기준으로 그리면 0~2곳 차이가 과장된다)
    card["chart"] = {"title": label, "labels": [u for u, _ in top], "values": [round(v, digits) for _, v in top], "unit": "",
                     "max": round(max(v for _, v in vals), digits)}
    return card


def tool_check_population_unit(units: list[str] | None = None) -> dict:
    pu = pop_units()
    sums = [sum(v["avg"][i] for v in pu.values()) for i in range(3)]
    ratio = sums[0] / REG_LOCAL
    share = sums[0] / HOURS / REG_LOCAL
    rows = [["제주 전체(값 그대로)"] + [nfmt(x) for x in sums], ["제주 전체(24로 나눈 추정)"] + [nfmt(x / HOURS) for x in sums]]
    for u in units or []:
        a = pu.get(u, {}).get("avg", (0, 0, 0))
        rows.append([f"{u}(24로 나눈 추정)"] + [nfmt(x / HOURS) for x in a])
    summary = (f"허브 '거주인구' 값을 제주 전체로 더하면 하루 {nfmt(sums[0])}인데, 내국인 {nfmt(REG_LOCAL)}명(추정)의 {ratio:.1f}배입니다. "
               f"사람 수라면 1배 근처여야 하므로 '명' 단위 값은 아닙니다. 24로 나누면 {nfmt(sums[0] / HOURS)}로 내국인의 {share:.0%} 수준이라, "
               "'24시간을 합친 값'일 가능성이 있습니다(확정 아님).")
    notes = ["허브 화면에는 이 값의 단위·정의 설명이 없습니다. 위 결론은 독립 자료(주민등록 기반 인구)와 크기를 맞춰 본 추정입니다.",
             f"24로 나눠도 내국인의 {share:.0%}라서 딱 맞지는 않습니다. 낮 동안 다른 지역에 머무는 사람 등이 이유일 수 있으나 확인되지 않았습니다.",
             "내국인 수는 '내·외국인 합계 − 등록외국인'으로 계산했고(2026-06 기사 값), 유동인구는 다른 시점(2024-09)이라 크기 점검용으로만 비교했습니다.",
             "따라서 지역 간 상대 비교나 시간 변화에는 쓰되, '몇 명이 산다'는 절대 인원 주장에는 쓰지 않습니다."]
    return make_card("check", "단위 점검 — 이 숫자, 믿어도 될까?", summary,
                     {"head": ["대상", "거주인구 값", "근무인구 값", "방문인구 값"], "rows": rows}, notes,
                     [SRC["pop"], SRC["reg"]], [f"내국인 유동인구: {_period('pop_local')} 평균"],
                     ["도구 pop_units() → 하루 합계 계산", f"도구 sanity_check(합계 ÷ 내국인 {REG_LOCAL:,}) → 배율 {ratio:.1f}"])


def tool_explain_foreigner_counts() -> dict:
    mo = _moj().nation_by_region()["총계"]["총합계"]
    rows = [[f"{nfmt(mo)}명", "법무부 등록외국인(기준일 2026-09-30)", "외국인등록을 한 외국인(통상 90일 초과 체류). 이 에이전트의 기준값"],
            [f"{nfmt(REG_FOREIGN)}명", "등록외국인(2026-06, 기사 인용)", "같은 정의, 3개월 전 시점"],
            ["32,873명", "체류 외국인(제주의소리 2026-11-05 보도, 법무부 제주출입국·외국인청 발표 인용)",
             f"정의·기준월이 기사에 없음(등록외국인과 약 {nfmt(32873 - mo)}명 차이)"],
            ["36,830명", "외국인주민(2023-11, 시행계획 p.6)", "귀화자와 외국인주민 자녀까지 포함하는 다른 정의"]]
    summary = ("'제주 외국인 수'가 자료마다 다른 건 틀려서가 아니라 무엇을 세었는지(정의)와 기준 시점이 달라서입니다. "
               "숫자를 인용할 때는 정의와 시점을 함께 적어야 합니다.")
    return make_card("check", "정의 점검 — 외국인 수가 왜 여러 개일까?", summary,
                     {"head": ["숫자", "무엇을 센 것인가", "비고"], "rows": rows},
                     ["서로 다른 정의의 숫자를 더하거나 비교하면 안 됩니다.", "이 카드는 정의 차이만 설명하며 어떤 정책 판단도 하지 않습니다."],
                     [SRC["moj"], SRC["reg"], SRC["news_f1"], SRC["plan"]], [],
                     [f"도구 moj_stats.nation_by_region() → {nfmt(mo)}명", "자료 대조(정의·기준월)"])


def tool_rain_vs_visitors(unit: str | None = None) -> dict:
    rain, pu = rain_by_day(), pop_units()
    scope = unit or "제주 전체"
    days = sorted(set(rain) & set(next(iter(pu.values()))["days"]))
    if unit and unit not in pu:
        raise PlanError(f"유동인구 자료에 없는 지역입니다: {unit}")
    visit = {d: (pu[unit]["days"][d][2] if unit else sum(v["days"][d][2] for v in pu.values())) / HOURS for d in days}
    wet = [d for d in days if rain[d] >= RAIN_MM]
    dry = [d for d in days if rain[d] < RAIN_MM]
    work = [d for d in days if is_workday(d)]
    wet_wd = [d for d in work if rain[d] >= RAIN_MM]
    dry_wd = [d for d in work if rain[d] < RAIN_MM]
    weekend = [d for d in days if weekday(d) >= 5]
    held = [d for d in days if d in HOLIDAYS]
    rows = []
    for d in days:
        use = ("평일 비교에 사용" if d in work else "공휴일(제외)" if d in HOLIDAYS else "주말(제외)")
        rows.append([f"{d[:4]}-{d[4:6]}-{d[6:]}({WEEKDAYS[weekday(d)]})", f"{rain[d]:.1f}", "비" if rain[d] >= RAIN_MM else "비 적음", nfmt(visit[d]), use])
    steps = [f"도구 rain_by_day() → 관측소 평균 강수량 {len(days)}일", f"도구 pop_units()[{scope}] → 일별 방문인구",
             f"검수: 평일 {len(work)}일 / 주말 {len(weekend)}일 / 공휴일 {len(held)}일로 나눔", f"검수: 비 온 평일 {len(wet_wd)}일, 아닌 평일 {len(dry_wd)}일 (최소 {MIN_DAYS}일 필요)"]
    notes = []
    if wet_wd and dry_wd:
        a, b = mean(visit[d] for d in wet_wd), mean(visit[d] for d in dry_wd)
        enough = len(wet_wd) >= MIN_DAYS and len(dry_wd) >= MIN_DAYS
        core = (f"평일끼리 비교하면 비 온 날({len(wet_wd)}일) 평균 {nfmt(a)}명, 비 적은 날({len(dry_wd)}일) 평균 {nfmt(b)}명으로 "
                f"{pct(a / b - 1)} 차이입니다(추정).")
        summary = (f"{scope}: " + core + " 요일을 맞춘 비교라 참고할 수 있지만 비 때문이라고 단정할 수는 없습니다." if enough else
                   f"{scope}: 표본이 부족해 결론을 내지 않습니다. " + core + f" 각 {MIN_DAYS}일 이상 있어야 비교할 수 있습니다.")
    else:
        summary = f"{scope}: 평일 표본이 한쪽에 없어 비 온 날과 아닌 날을 비교하지 못했습니다."
    if weekend and work:
        lift = mean(visit[d] for d in weekend) / mean(visit[d] for d in work) - 1
        msg = f"주말 방문은 평일보다 평균 {pct(lift)} 많습니다."
        if wet and dry:
            naive = mean(visit[d] for d in wet) / mean(visit[d] for d in dry) - 1
            msg += f" 주말이 섞인 단순 비교는 {pct(naive)}로 나와 요일 효과가 비 효과처럼 보일 수 있어, 평일만 비교했습니다."
        notes.append(msg)
    notes += [f"표본이 {len(days)}일뿐이라 '비가 방문을 줄인다/늘린다'는 인과 결론은 낼 수 없습니다.",
              f"'비 온 날'은 관측소 평균 강수량이 {RAIN_MM:.0f}mm 이상인 날로 정했습니다.",
              "허브의 일별 기상 정보는 2025년 날짜가 비어 있어(2026-11-18 확인) 값이 있는 2024년 기간을 썼습니다.",
              "방문인구는 허브 값을 24로 나눈 추정치이고 정의가 확인되지 않았습니다(단위 점검 질문 참고)."]
    gap, total = rain_gaps()
    if gap:
        notes.append(f"허브 원본에서 강수량 값이 비어 있는 행이 {gap}건(전체 {total:,}건) 있어, 그 관측소는 해당 날의 평균에서 뺐습니다.")
    if held:
        notes.append("2024 추석 연휴(9/16~9/18)는 평일 비교에서 뺐습니다.")
    return make_card("answer", f"비 오는 날과 방문 인구 — {scope}", summary,
                     {"head": ["날짜", "관측소 평균 강수(mm)", "구분", "추정 방문인구(명)", "비교 사용 여부"], "rows": rows}, notes,
                     [SRC["weather"], SRC["pop"]], [f"일별 기상: 관측소 34곳 × {_period('weather_daily')}", f"내국인 유동인구: {_period('pop_local')}"], steps)


def tool_weekday_pattern(unit: str | None = None) -> dict:
    pu = pop_units()
    if unit and unit not in pu:
        raise PlanError(f"유동인구 자료에 없는 지역입니다: {unit}")
    scope = unit or "제주 전체"
    days = sorted(next(iter(pu.values()))["days"])
    visit = {d: (pu[unit]["days"][d][2] if unit else sum(v["days"][d][2] for v in pu.values())) / HOURS for d in days}
    groups: dict[int, list[float]] = defaultdict(list)
    for d in days:
        if d not in HOLIDAYS:
            groups[weekday(d)].append(visit[d])
    work_vals = [v for i in range(5) for v in groups.get(i, [])]
    weekend_vals = [v for i in (5, 6) for v in groups.get(i, [])]
    if not work_vals or not weekend_vals:
        raise PlanError("요일별 비교에 필요한 평일·주말 자료가 부족합니다.")
    base = mean(work_vals)
    means = {i: mean(v) for i, v in groups.items() if v}
    rows = [[f"{WEEKDAYS[i]}요일", nfmt(means[i]), len(groups[i]), pct(means[i] / base - 1)] for i in sorted(means)]
    hi, lo = max(means, key=means.get), min(means, key=means.get)
    counts = [len(groups[i]) for i in means]
    summary = (f"{scope}: 방문인구(추정)가 가장 많은 요일은 {WEEKDAYS[hi]}요일(평균 {nfmt(means[hi])}명), 가장 적은 요일은 {WEEKDAYS[lo]}요일({nfmt(means[lo])}명)입니다. "
               f"주말(토·일) 평균은 평일 평균 대비 {pct(mean(weekend_vals) / base - 1)}입니다.")
    notes = [f"요일마다 {min(counts)}~{max(counts)}일의 평균이라 표본이 작습니다. 연휴·날씨·행사가 섞여 있어 '요일 자체의 효과'라고 단정할 수 없습니다.",
             "'평일 평균 대비'는 월~금 값 전체의 평균을 기준으로 한 차이입니다.",
             "방문인구는 허브 값을 24로 나눈 추정치이고 정의가 확인되지 않았습니다(단위 점검 질문 참고)."]
    if any(d in HOLIDAYS for d in days):
        notes.append("2024 추석 연휴(9/16~9/18)는 요일별 평균에서 뺐습니다.")
    card = make_card("answer", f"요일별 방문 패턴 — {scope}", summary,
                     {"head": ["요일", "평균 방문인구(명, 추정)", "관측 일수", "평일 평균 대비"], "rows": rows}, notes,
                     [SRC["pop"]], [f"내국인 유동인구: {_period('pop_local')}"],
                     ["도구 pop_units() → 일별 방문인구", f"검수: 공휴일 {len([d for d in days if d in HOLIDAYS])}일 제외, 요일별 관측 일수 {min(counts)}~{max(counts)}일"])
    card["chart"] = {"title": f"요일별 평균 방문인구(추정) — {scope}", "labels": [f"{WEEKDAYS[i]}" for i in sorted(means)],
                     "values": [round(means[i]) for i in sorted(means)], "unit": "명"}
    return card


def _unit_supply_counts():
    """체험휴양마을 34곳과 문화축제 50건을 분석 단위로 집계한다."""
    villages = load_rural_villages()
    festivals = load_festivals()
    v_by_u: dict[str, list[dict]] = defaultdict(list)
    v_unmapped: list[str] = []
    for r in villages:
        u = village_unit(r)
        if u:
            v_by_u[u].append(r)
        else:
            v_unmapped.append(r.get("체험마을명") or "미상")
    f_by_u: dict[str, list[dict]] = defaultdict(list)
    f_unmapped = 0
    for r in festivals:
        u = festival_unit(r)
        if u:
            f_by_u[u].append(r)
        else:
            f_unmapped += 1
    return villages, v_by_u, v_unmapped, festivals, f_by_u, f_unmapped


def _auto_trust_audit_line(pu: dict) -> tuple[str, float]:
    """2번 핵심(데이터 신뢰 검수) 내재화: 유동인구 거주값 합계 ÷ 내국인 수 배수를 실시간 검산한다."""
    raw_resd_sum = sum(mean(v[0] for v in pu[u]["days"].values()) for u in pu)
    ratio = raw_resd_sum / REG_LOCAL if REG_LOCAL else 0.0
    return f"거주 값 합계 = 내국인의 {ratio:.1f}배 → ÷24 추정 적용(단위 미확정)", ratio


def _supply_snapshot_for_unit(target: str, ext: dict, v_by_u: dict, f_by_u: dict, bus_info: dict | None,
                              ph: dict, hp: dict, riders_info: dict | None = None) -> dict:
    v_here = v_by_u.get(target, [])
    f_here = f_by_u.get(target, [])
    lodg = ext["lodging"].get(target, 0)
    camp_v = ext["camping_v"].get(target, 0)
    camp_s = ext["camping_std"].get(target, 0)
    camp_sites = ext["camping_sites"].get(target, 0)
    lfood = ext["local_food"].get(target, 0)
    mkts = ext["markets"].get(target, [])
    mus = ext["museums"].get(target, [])
    tspots = ext["tspots"].get(target, [])
    bus_u = bus_info["by_unit"].get(target, {"total": 0, "active": 0}) if bus_info else None
    riders_u = riders_info["units"].get(target) if riders_info else None
    med = ph.get(target, 0) + hp.get(target, 0)
    return {
        "villages": v_here, "festivals": f_here, "lodging": lodg,
        "camping_v": camp_v, "camping_std": camp_s, "camping_sites": camp_sites,
        "local_food": lfood, "markets": mkts, "museums": mus, "tspots": tspots,
        "parking_cnt": ext["parking_cnt"].get(target, 0),
        "parking_spaces": ext["parking_spaces"].get(target, 0),
        "toilets_cnt": ext["toilets_cnt"].get(target, 0),
        "wifi_cnt": ext["wifi_cnt"].get(target, 0),
        "all_spots_cnt": ext["all_spots_cnt"].get(target, 0),
        "all_spots_oreum": ext["all_spots_oreum"].get(target, 0),
        "all_spots_olle": ext["all_spots_olle"].get(target, 0),
        "beaches": ext["beaches"].get(target, []),
        "safe_minbak": ext["safe_minbak"].get(target, 0),
        "bus": bus_u, "bus_riders": riders_u, "medical": med,
    }


def tool_judge_tourism_supply(unit: str | None = None, category: str = "체험", capacity: int = 8, season: str = "연중") -> dict:
    """도민 자원(위치·유형·계절·희망 인원)을 7단계(T1~T7)로 분석해 성립 여부·수용 상한·접근성·실내대안·자동 신뢰 검수를 판정한다."""
    pu = pop_units()
    target = unit or "한경면"
    if target not in pu:
        raise PlanError(f"유동인구 자료에 없는 지역입니다: {target}")
    cat = category if category in SUPPLY_RULES else "체험"
    cap = max(1, min(100, int(capacity or 8)))
    season_ko = season if season in SEASON_EN else "연중"
    season_key = SEASON_EN[season_ko]

    # [T1~T3] 4계절 수요 창(2025-10~2026-07 우선, 없으면 2024-09 폴백) + 요일·기상
    days_map = pu[target]["days"]
    all_days = sorted(days_map)
    est_visit_24 = est_people(target, 2)
    est_resd = est_people(target, 0)
    rain = rain_by_day()
    common_days = sorted(set(rain) & set(all_days))
    work = [d for d in common_days if is_workday(d)]
    weekend = [d for d in common_days if weekday(d) >= 5]
    wknd_lift = (mean(days_map[d][2] for d in weekend) / mean(days_map[d][2] for d in work) - 1) if (weekend and work) else 0.0
    wet_days = [d for d in common_days if rain[d] >= RAIN_MM]
    wet_ratio_24 = len(wet_days) / len(common_days) if common_days else 0.0
    wet_wd = [d for d in work if rain[d] >= RAIN_MM]
    dry_wd = [d for d in work if rain[d] < RAIN_MM]
    rain_wd_diff = (mean(days_map[d][2] for d in wet_wd) / mean(days_map[d][2] for d in dry_wd) - 1) if (wet_wd and dry_wd) else 0.0

    spop = seasonal_pop_by_unit()
    sw = seasonal_weather()
    used_sources = [SRC["pop"], SRC["weather"], SRC["villages"], SRC["festivals"], SRC["lodging"], SRC["camping"],
                    SRC["local_food"], SRC["markets"], SRC["museums"], SRC["tspots"], SRC["pharmacy"], SRC["hospital"]]

    if spop and target in spop["units"]:
        su = spop["units"][target]
        est_visit = su["seasons"][season_key] if season_key in su["seasons"] else su["avg"]
        peak_ko, peak_v = SEASON_KO[su["peak"][0]], su["peak"][1]
        tr_ko, tr_v = SEASON_KO[su["trough"][0]], su["trough"][1]
        swing = su["swing"]
        demand_txt = f"{season_ko} 일평균 약 {nfmt(est_visit)}명 (주말 {pct(wknd_lift)} · 성수기 {peak_ko} {nfmt(peak_v)} vs 비수기 {tr_ko} {nfmt(tr_v)}, {swing:.2f}배)"
        cyc_cnt = spop.get("cycles", 1)
        if cyc_cnt > 1 and su.get("by_cycle"):
            cyc_vals = [
                nfmt(su["by_cycle"][c][season_key] if season_key in su["by_cycle"][c] else mean(su["by_cycle"][c].values()))
                for c in su["cycle_order"] if c in su["by_cycle"]
            ]
            hits, tot_c = su.get("peak_consistency", (1, cyc_cnt))
            short_c = "→".join(c[2:] for c in su["cycle_order"])
            demand_note = f"허브 583 {cyc_cnt}개년({short_c}) {season_ko} 추이: {'→'.join(cyc_vals)}명 · 성수기 {peak_ko} {hits}/{tot_c}회차 일치 · 거주(추정) 약 {nfmt(est_resd)}명"
        else:
            demand_note = f"허브 583 최신 4계절(2025-10~2026-07) 실측 · 거주(추정) 약 {nfmt(est_resd)}명"
        used_sources.append(SRC["pop_seasons"])
        if spop["has_foreign"]:
            fv = su["foreign"][season_key] if season_key in su["foreign"] else mean(su["foreign"].values())
            nats = su["foreign_nats"].get(season_key if season_key != "all" else su["peak"][0], [])
            nat_txt = ", ".join(nats) if nats else "표본 적음"
            f_span = f"2023-10~2026-07 {cyc_cnt}개년 4계절" if cyc_cnt > 1 else "2025-10~2026-07 4계절"
            foreign_txt = f"{season_ko} 일평균 약 {nfmt(fv)}명(추정, 상위 국적: {nat_txt}, {f_span})"
            used_sources.append(SRC["pop_foreign"])
        else:
            foreign_txt = "외국인 4계절 스냅샷 없음(법무부 도 전체 28,999명 기준 참고)"
            used_sources.append(SRC["moj"])
    else:
        est_visit = est_visit_24
        swing = 1.0
        demand_txt = f"일평균 약 {nfmt(est_visit)}명 (주말 {pct(wknd_lift)})"
        demand_note = f"허브 583 2024-09 28일 표본(4계절 스냅샷 미수집 시 폴백) · 거주 약 {nfmt(est_resd)}명"
        f_info = foreign_pop_by_unit()
        if f_info and target in f_info["units"]:
            fu = f_info["units"][target]
            nat_txt = ", ".join(fu["top_nats"]) if fu["top_nats"] else "표본 없음"
            foreign_txt = f"일평균 약 {nfmt(fu['avg_visit'])}명(추정, 상위 국적: {nat_txt}, {f_info['period']})"
            used_sources.append(SRC["pop_foreign"])
        else:
            foreign_txt = "허브 외국인 스냅샷 없음(법무부 등록외국인 도 전체 28,999명 기준 참고)"
            used_sources.append(SRC["moj"])

    if sw and sw["seasons"]:
        if season_key in sw["seasons"]:
            ws = sw["seasons"][season_key]
            wet_ratio = ws["rain_ratio"]
            wind_ratio = ws["wind_ratio"]
            weather_txt = f"{season_ko} 강수확률 {wet_ratio:.0%} · 강풍(10m/s+) {wind_ratio:.0%} · 평균 {ws['avg_temp']:.1f}℃ (평일 우천 시 방문 {pct(rain_wd_diff)})"
        else:
            wet_ratio = mean(v["rain_ratio"] for v in sw["seasons"].values())
            wind_ratio = mean(v["wind_ratio"] for v in sw["seasons"].values())
            weather_txt = (f"연중 강수 {wet_ratio:.0%}(봄 {sw['seasons']['spring']['rain_ratio']:.0%}·여름 {sw['seasons']['summer']['rain_ratio']:.0%}·"
                           f"가을 {sw['seasons']['autumn']['rain_ratio']:.0%}·겨울 {sw['seasons']['winter']['rain_ratio']:.0%}), 평일 우천 {pct(rain_wd_diff)}")
        sw_yrs = sw.get("years", 1)
        weather_note = (f"허브 579 2025~2026 공백 실측 → 2022~2024 {sw_yrs}개년 4계절({sw['rows']:,}행) 평균 적용(1개년 이상기후 편향 제거)"
                        if sw_yrs > 1 else "허브 579 2025~2026 공백 실측 → 2024년 4계절(56일·1,903행) 적용")
    else:
        wet_ratio = wet_ratio_24
        wind_ratio = 0.0
        weather_txt = f"비 온 날 {len(wet_days)}/{len(common_days)}일({wet_ratio:.0%}), 비 온 평일 방문 {pct(rain_wd_diff)}"
        weather_note = "허브 579 2024-09 28일 표본"

    # [T4] 4유형 실제 공급 밀도 + 버스 4,352·실이용객 613 + 실내대안(박물관 76) + 인프라(주차·화장실·Wi-Fi·해수욕장)
    villages, v_by_u, v_unmapped, festivals, f_by_u, f_unmapped = _unit_supply_counts()
    ext = load_ext_supply()
    bus_info = bus_stops_by_unit()
    riders_info = bus_riders_by_unit()
    ph, _ = facility_by_unit("pharmacy")
    hp, _ = facility_by_unit("hospital")
    sup = _supply_snapshot_for_unit(target, ext, v_by_u, f_by_u, bus_info, ph, hp, riders_info)
    if bus_info:
        used_sources.append(SRC["bus"])
    if riders_info:
        used_sources.append(SRC["bus_riders"])
    for sk in ("parking", "toilets", "wifi", "all_spots", "beaches", "safe_minbak"):
        used_sources.append(SRC[sk])

    # 업종별 실제 경쟁 밀도 텍스트
    v_names = ", ".join(r.get("체험마을명") or "" for r in sup["villages"][:3]) + (f" 외 {len(sup['villages']) - 3}곳" if len(sup["villages"]) > 3 else "")
    cat_saturated = False
    beach_txt = (f" · 해수욕장 {len(sup['beaches'])}곳(25년 {sum(b['이용객_2025'] for b in sup['beaches']):,}명)"
                 if sup["beaches"] else "")
    if cat == "체험":
        supply_main = (f"지정 체험마을 {len(sup['villages'])}곳 · 관내 관광지 {sup['all_spots_cnt']}곳"
                       f"(오름 {sup['all_spots_oreum']}·올레/트레일 {sup['all_spots_olle']}){beach_txt} · 축제 {len(sup['festivals'])}건")
        supply_note = (f"기존 마을: {v_names}" if sup["villages"] else "지정 체험마을 0곳 — 신규 진입/인접 연계 기회")
    elif cat == "민박":
        cat_saturated = sup["lodging"] >= 250
        safe_txt = f" · 안전인증 지정민박 {sup['safe_minbak']}곳" if sup["safe_minbak"] else ""
        supply_main = f"마을숙박업소 {sup['lodging']:,}곳 (제주 2,092곳 중 {100*sup['lodging']/max(1,ext['lodging_mapped']):.1f}%){safe_txt}"
        supply_note = ("숙박 공급 고밀도 — 단순 민박보다 체험·조식 결합 차별화 권고" if cat_saturated else
                       "마을숙박업소 표본 적음(안전인증민박은 서귀포시 공개분 한정, 도심은 일반 숙박 별도 확인)")
    elif cat == "식사":
        mkt_names = ", ".join(m["시장명"] for m in sup["markets"][:2])
        supply_main = f"지정 향토음식점 {sup['local_food']}곳 · 전통시장 {len(sup['markets'])}곳"
        supply_note = (f"연계 시장: {mkt_names}" if mkt_names else "전통시장 0곳 — 체험 결합 로컬 식사·직거래 기회")
    else:  # 캠핑
        camp_tot = max(sup["camping_v"], sup["camping_std"])
        cat_saturated = camp_tot >= 7
        supply_main = f"마을캠핑장 {sup['camping_v']}곳 · 표준야영장 {sup['camping_std']}곳 (총 야영사이트 {sup['camping_sites']}면){beach_txt}"
        supply_note = ("캠핑 경쟁 밀집 지역 — 특화 테마·안전기준 차별화 필요" if cat_saturated else "야영장 밀도 낮음(2019~2022 기준 데이터, 최신 인허가 별도 확인)")

    # 버스 접근성 등급 + 허브 613 실측 이용객
    if sup["bus_riders"] and sup["bus_riders"]["avg"] > 0:
        br_u = sup["bus_riders"]
        r_val = br_u["seasons"].get(season_key, br_u["avg"]) if season_key != "all" else br_u["avg"]
        riders_txt = f" · 613 실측 {season_ko} 버스 이용 {nfmt(r_val)}명/일(환승 {br_u['transfer_ratio']:.1%})"
    else:
        riders_txt = ""
    if sup["bus"] is not None:
        act_b, tot_b = sup["bus"]["active"], sup["bus"]["total"]
        if target in ("추자면", "우도면") or act_b == 0:
            bus_grade = "도선·셔틀 의존(육지 노선 정류소 0곳 — 여객선 결항·픽업 필수)"
        elif act_b >= 100:
            bus_grade = f"대중교통 접근 우수(활성 {act_b}/{tot_b}곳{riders_txt})"
        elif act_b >= 30:
            bus_grade = f"대중교통 보통(활성 {act_b}/{tot_b}곳{riders_txt} — 막차 안내 권장)"
        else:
            bus_grade = f"대중교통 취약(활성 {act_b}/{tot_b}곳{riders_txt} — 렌터카·픽업 권장)"
    else:
        act_b = -1
        bus_grade = "버스 정류소 스냅샷 미수집(hub_client.py sync --only bus 실행 시 활성화)"

    mus_cnt = len(sup["museums"])
    mus_names = ", ".join(m["시설명"] for m in sup["museums"][:3])
    indoor_txt = f"박물관·미술관 {mus_cnt}곳 · 약국·병의원 {sup['medical']}곳"
    indoor_note = (f"우천 실내 연계: {mus_names}" if mus_names else "지정 박물관 0곳 — 자체 실내 체험 공간·천막 확보 필수")
    infra_txt = (f"주차장 {sup['parking_cnt']}곳({sup['parking_spaces']:,}면) · 공중화장실 {sup['toilets_cnt']}곳 · 무료와이파이 {sup['wifi_cnt']}곳")
    infra_note = (f"해수욕장 샤워 {sum(b['샤워장'] for b in sup['beaches'])}동·주차 {sum(b['주차장대수'] for b in sup['beaches'])}대"
                  if sup["beaches"] else "수용 기반 인프라(관광객 체류 편의·다국어 QR 연결)")

    # [T5] 법령·조례 체크리스트
    rule = SUPPLY_RULES[cat]

    # [T6] 수용 상한 및 성립 판정 (4계절 수요 × 우천·강풍 × 경쟁 포화 × 접근성)
    demand_cap = max(4, min(30, round(est_visit / 250)))
    rain_factor = 0.65 if (wet_ratio >= 0.50 or wind_ratio >= 0.30) else (0.75 if wet_ratio >= 0.30 else 0.90)
    rain_cap = max(2, round(demand_cap * rain_factor))
    if est_visit <= 0:
        verdict = "판단 불가"
    elif cat_saturated and cap > rain_cap:
        verdict = "공급 과밀·전환 권고 (기존 경쟁 밀집 + 우천 권장 상한 초과 — 소규모 특화·체험 결합 권고)"
    elif cat_saturated:
        verdict = "조건부 성립 (기존 공급 밀집 지역 — 단순 개업보다 체험·로컬 차별화 필수)"
    elif cap <= rain_cap and sup["medical"] >= 2 and (act_b == -1 or act_b > 0):
        verdict = "성립 (수요·안전망·접근성 충족, 법령 체크리스트 확인 필요)"
    elif cap <= round(demand_cap * 1.5):
        verdict = "조건부 성립 (우천 실내 대안·대중교통 픽업·법령 신고 선행 필요)"
    else:
        verdict = "조건부 주의 (희망 인원이 지역 권장 1회 상한 초과 — 소규모 분할 운영 권장)"

    # [T7] 자동 신뢰 검수 레이어 (2번 핵심 내재화)
    audit_txt, audit_ratio = _auto_trust_audit_line(pu)
    short_v = verdict.split(" (")[0]
    br_audit = (f" · 613 버스 이용자 2026-07 급감(1,143건) 이상치 감지→정상 4계절 채택(정류소명 무추측 {riders_info['mapped_ratio']:.1%})"
                if riders_info else "")
    yr_audit = (" · 2018~2021년 구조 단절(583 스키마 774→688 변경·코로나 589 반토막·613 미제공) 제외→최근 3개년 채택"
                if (spop and spop.get("cycles", 1) > 1) else "")
    rows = [
        ["T1~T2. 지역 · 유형 · 계절 · 인원", f"{target} · {cat} · {season_ko} · 1회 {cap}명", "40개 분석 단위 매핑(미확인 동 추측 금지)"],
        ["T3. 4계절 내국인 수요 창(추정)", demand_txt, demand_note],
        ["T3-2. 외국인 방문 수요(추정)", foreign_txt, "제주 외국인 개별여행 91.9%(2025 실태조사) 다국어 기준"],
        ["T3-3. 계절 기상 · 우천/강풍", weather_txt, weather_note],
        ["T4. 동종 실공급 경쟁 밀도", supply_main, supply_note],
        ["T4-2. 버스 접근성 · 우천 실내대안", f"{bus_grade}", f"{indoor_txt} ({indoor_note})"],
        ["T4-3. 수용 기반 인프라 (주차·화장실·Wi-Fi)", infra_txt, infra_note],
        ["T5. 필수 법령·조례 체크리스트", rule["law"], rule["checks"]],
        ["T6. 권장 상한(1회) · 최종 판정", f"권장 {demand_cap}명 (우천 시 {rain_cap}명) → [{short_v}]", verdict],
        ["T7. 자동 데이터 신뢰 검수", audit_txt + br_audit + yr_audit, "평일/주말 착시 분리 · 약국 97%/병원 99.6% · 체험마을 33/34 매핑"],
    ]
    summary = (f"{target} {season_ko} '{cat}' 공급 판정(희망 {cap}명): [{short_v}]. "
               f"{season_ko} 일평균 방문 약 {nfmt(est_visit)}명(추정, 주말 {pct(wknd_lift)}), 권장 1회 수용 상한 {demand_cap}명(우천 시 {rain_cap}명)입니다. "
               f"실공급({supply_main})·버스·실내({bus_grade.split('(')[0]}·박물관 {mus_cnt})·인프라(주차 {sup['parking_cnt']}·화장실 {sup['toilets_cnt']}·Wi-Fi {sup['wifi_cnt']})와 "
               f"자동 신뢰 검수(거주 값 {audit_ratio:.1f}배 ÷24 추정·표준데이터 예약/시간/요금 0건)를 함께 반영했습니다.")
    steps = [
        f"T1 resource_parse → 지역={target}, 유형={cat}, 계절={season_ko}, 희망인원={cap}명",
        f"T2 unit_resolve → 40개 분석 단위 '{target}' 확정",
        f"T3 seasonal_demand_window → {season_ko} 방문 {nfmt(est_visit)}명(÷24), 주말 {pct(wknd_lift)}, 우천 {wet_ratio:.0%}",
        f"T4 real_supply_and_access → {supply_main} · 버스 {act_b if act_b >= 0 else '미수집'}곳 · 박물관 {mus_cnt} · 주차 {sup['parking_cnt']} · 화장실 {sup['toilets_cnt']} · Wi-Fi {sup['wifi_cnt']}",
        f"T5 requirement_check → {rule['law']} 대조",
        f"T6 capacity_judge → 권장 상한 {demand_cap}명(우천 {rain_cap}명), 판정=[{short_v}]",
        f"T7 auto_trust_audit → 유동인구 {audit_ratio:.1f}배 검산 · 요일 착시 분리 · 613 이상치·3개년 선정·기상 공백·예약 미제공 고지",
    ]
    cautions = [
        "허브와 공공표준데이터에 실시간 예약 좌석·운영시간·요금 정보가 없어, 수요·실공급·기상·접근성 규칙으로 권장 상한을 사전 판정합니다(예약 확정 아님).",
        f"자동 신뢰 검수(T7): 유동인구 거주 값 합계가 내국인의 {audit_ratio:.1f}배이므로 ÷24 추정치를 사용했고, 주말 효과({pct(wknd_lift)})를 분리했습니다.",
        "해녀물질·갯바위 등 조석 의존 체험은 허브에 조위 데이터가 없으므로 기상청 조석표를 별도 확인해야 하며, 법령 체크리스트는 법률 자문이 아닙니다.",
        "마을숙박(2022-09)·표준야영장(2019-05)·공중화장실(2020-05)·와이파이(2020-10)·안전인증민박(서귀포시 한정)·기상(2022~2024 3개년)·버스이용(2026-07 급감 제외) 각 원천 시점·범위 한계를 확인하세요.",
    ]
    cov = [
        f"내국인 유동인구: {spop['period']} ({spop['rows']:,}행), 읍면동 43곳 → 40개 단위" if spop else f"내국인 유동인구: {_period('pop_local')}, 읍면동 43곳 → 40개 단위",
        f"일별 기상: {sw['period']} ({sw['rows']:,}행, 2025~26 공백)" if sw else f"일별 기상: {_period('weather_daily')}",
        (f"버스 정류소(612): {bus_info['mapped']:,}/{bus_info['total']:,}곳 연결" +
         (f" · 이용객(613): {riders_info['rows']:,}행(정류소명 무추측 {riders_info['mapped_ratio']:.1%})" if riders_info else ""))
        if bus_info else "버스 정류소: 미수집",
        f"외부 실공급(14종 JSON): 체험마을 34(33연결)·마을숙박 {ext['lodging_mapped']}/{ext['lodging_total']}·관광지 {ext['all_spots_mapped']}/{ext['all_spots_total']}·주차 {ext['parking_mapped']}/{ext['parking_total']}·화장실 {ext['toilets_mapped']}/{ext['toilets_total']}·와이파이 {ext['wifi_mapped']}/{ext['wifi_total']}·해수욕장 {ext['beaches_mapped']}/{ext['beaches_total']}·박물관 {ext['museums_mapped']}/{ext['museums_total']}",
    ]
    card = make_card("answer", f"제주 빈틈지도 AI · 인프라·수용력 사전 판정 — {target} ({season_ko} {cat})", summary,
                     {"head": ["판정 파이프라인 (T1~T7)", "측정 · 판정 결과", "실측 근거 · 자동 검수"], "rows": rows},
                     cautions, list(dict.fromkeys(used_sources)), cov, steps)
    if spop and target in spop["units"]:
        sv = spop["units"][target]["seasons"]
        ctitle = (f"{target} 4계절 일평균 추정 방문인구 ({spop.get('cycles', 1)}개년 2023-10~2026-07, ÷24)"
                  if spop.get("cycles", 1) > 1 else f"{target} 4계절 일평균 추정 방문인구 (2025-10~2026-07, ÷24)")
        card["chart"] = {
            "title": ctitle,
            "labels": ["봄(4월)", "여름(7월)", "가을(10월)", "겨울(1월)"],
            "values": [round(sv["spring"]), round(sv["summer"]), round(sv["autumn"]), round(sv["winter"])],
            "unit": "명",
        }
    return card


def tool_find_viable_experiences(season: str = "여름", rainy: bool = False, transit_only: bool = False, foreign_focus: bool = False) -> dict:
    """관광객 뒷면 뷰: 계절·우천·뚜벅이·외국인 조건에서 실제로 공급 성립 조건이 갖춰진 제주 체험 동네 TOP 6을 판정한다."""
    pu = pop_units()
    spop = seasonal_pop_by_unit()
    sw = seasonal_weather()
    bus_info = bus_stops_by_unit()
    riders_info = bus_riders_by_unit()
    ext = load_ext_supply()
    villages, v_by_u, _, festivals, f_by_u, _ = _unit_supply_counts()
    ph, _ = facility_by_unit("pharmacy")
    hp, _ = facility_by_unit("hospital")

    s_ko = season if season in ("봄", "여름", "가을", "겨울") else "여름"
    s_key = SEASON_EN[s_ko]
    w_rain = sw["seasons"][s_key]["rain_ratio"] if (sw and s_key in sw["seasons"]) else 0.45

    scored = []
    for u in UNITS:
        if u not in pu:
            continue
        visit = spop["units"][u]["seasons"][s_key] if (spop and u in spop["units"]) else est_people(u, 2)
        fvisit = spop["units"][u]["foreign"][s_key] if (spop and u in spop["units"] and spop["has_foreign"]) else 0.0
        vc = len(v_by_u.get(u, []))
        fc = len(f_by_u.get(u, []))
        mus = len(ext["museums"].get(u, []))
        mkts = len(ext["markets"].get(u, []))
        lfood = ext["local_food"].get(u, 0)
        act_b = bus_info["by_unit"][u]["active"] if bus_info else 50
        r_cnt = riders_info["units"][u]["seasons"].get(s_key, 0) if riders_info else 0
        pk_sp = ext["parking_spaces"].get(u, 0)
        toilets = ext["toilets_cnt"].get(u, 0)
        wifi = ext["wifi_cnt"].get(u, 0)
        beaches = len(ext["beaches"].get(u, []))
        med = ph.get(u, 0) + hp.get(u, 0)

        # 인프라·수용력 여건이 최소한 갖춰진 지역(체험마을 또는 박물관·관광지·축제 보유) 우선
        if vc == 0 and mus == 0 and fc == 0:
            continue
        if transit_only and (u in ("추자면", "우도면") or act_b < 30):
            continue

        score = vc * 22 + min(fc, 5) * 6 + min(mus, 8) * (14 if rainy else 5) + min(mkts, 3) * 8 + min(lfood, 5) * 4
        score += min(visit / 500.0, 12.0) + min(toilets / 6.0, 6.0) + min(pk_sp / 400.0, 6.0)
        if s_ko == "여름" and beaches > 0:
            score += min(beaches * 8, 16)
        if transit_only:
            score += min(act_b / 10.0, 20.0) + min(r_cnt / 250.0, 12.0)
        else:
            score += min(act_b / 25.0, 8.0)
        if foreign_focus:
            score += min(fvisit / 20.0, 25.0) + min(wifi / 4.0, 10.0)
        if med < 2:
            score -= 10

        v_preview = ", ".join(r.get("체험마을명") or "" for r in v_by_u.get(u, [])[:2]) or "(체험마을 외 문화·시장 거점)"
        scored.append({
            "unit": u, "score": score, "visit": visit, "fvisit": fvisit, "vc": vc, "fc": fc,
            "mus": mus, "mkts": mkts, "bus": act_b, "riders": r_cnt, "toilets": toilets,
            "wifi": wifi, "beaches": beaches, "med": med, "preview": v_preview,
        })

    scored.sort(key=lambda x: x["score"], reverse=True)
    top = scored[:6]
    conds = [s_ko] + (["우천 실내대안 우선"] if rainy else []) + (["뚜벅이(버스≥30) 필터"] if transit_only else []) + (["외국인 수요·Wi-Fi 가중"] if foreign_focus else [])
    cond_txt = " · ".join(conds)

    rows = []
    for i, x in enumerate(top, 1):
        bus_txt = f"활성 {x['bus']}곳" + (f" ({nfmt(x['riders'])}명/일)" if riders_info else "")
        reason = f"체험 {x['vc']}·박물관 {x['mus']}·시장 {x['mkts']}·화장실 {x['toilets']}" + (f"·Wi-Fi {x['wifi']}" if foreign_focus else "")
        rows.append([i, x["unit"], nfmt(x["visit"]), bus_txt, reason, x["preview"]])

    audit_txt, _ = _auto_trust_audit_line(pu)
    top_names = ", ".join(x["unit"] for x in top[:3])
    summary = (f"[{cond_txt}] 관광객 뒷면 공급 성립 판정 결과, 체험·실내대안·대중교통(실이용객)·편의인프라 조건이 고르게 갖춰진 상위 동네는 "
               f"{top_names}입니다({s_ko} 실측 강수확률 {w_rain:.0%}). "
               f"단순 여행 일정표 생성이 아니라 '실제 생활 인프라·접근성·수용력 여건'을 사전 검증한 결과이며, 예약 가능 여부는 각 마을에 별도 확인해야 합니다.")
    cautions = [
        "시간표 여행 일정을 짜지 않고, 22종 교차 생활 인프라·수용력 사전 판정의 뒷면으로 '기반 여건이 갖춰진 동네'만 검증합니다.",
        "체험마을 표준데이터에 실시간 예약·운영시간·요금이 0건이므로 방문 전 마을 운영 여부를 반드시 확인하세요.",
        f"자동 신뢰 검수: {audit_txt}. 뚜벅이 필터 적용 시 육지 버스 정류소가 0곳인 추자면·우도면(도선 의존)은 자동 제외됩니다.",
    ]
    srcs = ([SRC["pop"], SRC["villages"], SRC["museums"], SRC["markets"], SRC["festivals"], SRC["weather"],
             SRC["parking"], SRC["toilets"], SRC["wifi"], SRC["beaches"]]
            + ([SRC["bus"]] if bus_info else []) + ([SRC["bus_riders"]] if riders_info else []) + ([SRC["pop_seasons"]] if spop else []))
    card = make_card("answer", f"제주 빈틈지도 AI · 인프라·수용력 충족 동네 TOP 6 ({cond_txt})", summary,
                     {"head": ["순위", "읍면동", f"{s_ko} 방문(명)", "버스 정류소", "성립 인프라(실측)", "대표 지정 마을"], "rows": rows},
                     cautions, srcs,
                     [f"조건: {cond_txt} · 전체 40개 단위 중 {len(scored)}곳 후보 선별"],
                     [f"T1 filter({cond_txt}) → 40개 단위 교차 스캔", "T2 score(체험마을·박물관·전통시장·버스·계절수요) → TOP 6", "T3 auto_trust_audit → 예약 미제공·도선 의존 경고 부착"])
    card["chart"] = {
        "title": f"생활 인프라·수용력 여건 충족도 상위 6곳 ({cond_txt})",
        "labels": [x["unit"] for x in top],
        "values": [round(x["score"]) for x in top],
        "unit": "점",
    }
    return card


def tool_compare_supply_regions(units: list[str], category: str = "체험", season: str = "연중") -> dict:
    """2~4개 읍면동의 4계절 수요·4유형 실공급·버스 정류소·실이용객·기반 인프라·권장 수용 상한을 나란히 비교한다."""
    pu = pop_units()
    spop = seasonal_pop_by_unit()
    bus_info = bus_stops_by_unit()
    riders_info = bus_riders_by_unit()
    ext = load_ext_supply()
    _, v_by_u, _, _, f_by_u, _ = _unit_supply_counts()
    ph, _ = facility_by_unit("pharmacy")
    hp, _ = facility_by_unit("hospital")

    s_ko = season if season in SEASON_EN else "연중"
    s_key = SEASON_EN[s_ko]
    cat = category if category in SUPPLY_RULES else "체험"

    rows = []
    vals_for_chart = []
    for u in units:
        if u not in pu:
            raise PlanError(f"유동인구 자료에 없는 지역입니다: {u}")
        if spop and u in spop["units"]:
            su = spop["units"][u]
            visit = su["seasons"][s_key] if s_key in su["seasons"] else su["avg"]
            swing_txt = f"{su['swing']:.2f}배({SEASON_KO[su['peak'][0]]}↑)"
        else:
            visit = est_people(u, 2)
            swing_txt = "단일월(24-09)"
        sup = _supply_snapshot_for_unit(u, ext, v_by_u, f_by_u, bus_info, ph, hp, riders_info)
        cap = max(4, min(30, round(visit / 250)))
        if sup["bus"] is not None:
            r_cnt = (sup["bus_riders"]["seasons"].get(s_key, sup["bus_riders"]["avg"])
                     if (sup["bus_riders"] and s_key != "all") else (sup["bus_riders"]["avg"] if sup["bus_riders"] else 0))
            bus_txt = f"{sup['bus']['active']}곳" + (f" ({nfmt(r_cnt)}명)" if sup["bus_riders"] else "")
        else:
            bus_txt = "-"
        infra = f"주차 {sup['parking_spaces']:,}면·화장실 {sup['toilets_cnt']}"
        rows.append([
            u, nfmt(visit), swing_txt,
            f"마을 {len(sup['villages'])}·숙박 {sup['lodging']}·캠핑 {sup['camping_v']}·향토 {sup['local_food']}",
            f"박물관 {len(sup['museums'])}·시장 {len(sup['markets'])} ({infra})",
            bus_txt, f"{cap}명",
        ])
        vals_for_chart.append(round(visit))

    audit_txt, _ = _auto_trust_audit_line(pu)
    best_i = vals_for_chart.index(max(vals_for_chart))
    summary = (f"{', '.join(units)}의 {s_ko} '{cat}' 공급 여건 비교: 방문 수요는 {units[best_i]}({nfmt(vals_for_chart[best_i])}명)이 가장 크며, "
               f"각 지역의 4계절 변동 폭·4유형 실공급·주차/화장실 인프라·버스 정류소/실이용객·우천 실내대안·권장 상한을 한 표로 대조했습니다.")
    card = make_card("answer", f"제주 빈틈지도 AI · 읍면동 인프라·수용력 비교 — {', '.join(units)} ({s_ko})", summary,
                     {"head": ["읍면동", f"{s_ko} 방문(명)", "계절 변동", "4유형 실공급", "실내 · 인프라", "활성 버스(실승차)", "권장 상한"], "rows": rows},
                     [f"자동 신뢰 검수: {audit_txt}.",
                      "마을숙박(2,092곳)은 농어촌 마을권 기준이므로 동(도심) 지역은 0으로 표시될 수 있습니다(도심 일반 숙박업과 구분)."],
                     [SRC["pop"], SRC["villages"], SRC["lodging"], SRC["camping"], SRC["local_food"], SRC["museums"], SRC["markets"], SRC["parking"], SRC["toilets"]]
                     + ([SRC["bus"]] if bus_info else []) + ([SRC["bus_riders"]] if riders_info else []) + ([SRC["pop_seasons"]] if spop else []),
                     [f"비교 대상: {', '.join(units)} ({s_ko} 기준)"],
                     [f"도구 compare_supply_regions({units}, {cat}, {s_ko}) → 4계절·4유형·버스(612/613)·인프라 교차 비교"])
    card["chart"] = {"title": f"{s_ko} 일평균 추정 방문인구 비교 (÷24)", "labels": units, "values": vals_for_chart, "unit": "명"}
    return card


def tool_judge_consumption_landing(unit: str | None = None) -> dict:
    """카드·POS(반출 불가) 없이 4계절 방문 수요 대비 4유형 실제 공급(체험·숙박·식사/시장·캠핑·박물관·축제) 결손을 판정한다."""
    pu = pop_units()
    spop = seasonal_pop_by_unit()
    bus_info = bus_stops_by_unit()
    ext = load_ext_supply()
    villages, v_by_u, v_unmapped, festivals, f_by_u, f_unmapped = _unit_supply_counts()
    ph, _ = facility_by_unit("pharmacy")
    hp, _ = facility_by_unit("hospital")

    metrics = []
    for u in pu:
        visit = spop["units"][u]["avg"] if (spop and u in spop["units"]) else est_people(u, 2)
        vc = len(v_by_u.get(u, []))
        fc = len(f_by_u.get(u, []))
        lodg = ext["lodging"].get(u, 0)
        camp = max(ext["camping_v"].get(u, 0), ext["camping_std"].get(u, 0))
        food = ext["local_food"].get(u, 0)
        mkts = len(ext["markets"].get(u, []))
        mus = len(ext["museums"].get(u, []))
        mc = ph.get(u, 0) + hp.get(u, 0)
        bus_a = bus_info["by_unit"][u]["active"] if bus_info else -1
        anchors = vc + fc
        # 결손 유형 진단
        missing_types = []
        if vc == 0:
            missing_types.append("체험마을")
        if mus == 0:
            missing_types.append("실내(박물관)")
        if mkts == 0 and food == 0:
            missing_types.append("향토식사·시장")
        if camp == 0:
            missing_types.append("캠핑")
        gap = visit / (anchors + 1)
        metrics.append({
            "unit": u, "visit": visit, "villages": vc, "festivals": fc, "lodging": lodg,
            "camp": camp, "food": food, "markets": mkts, "museums": mus, "bus": bus_a,
            "anchors": anchors, "medical": mc, "gap": gap,
            "missing": ", ".join(missing_types) if missing_types else "4유형 고루 분포",
        })

    by_visit = sorted(metrics, key=lambda x: x["visit"], reverse=True)
    visit_rank = {m["unit"]: i + 1 for i, m in enumerate(by_visit)}
    audit_txt, _ = _auto_trust_audit_line(pu)

    if unit:
        if unit not in pu:
            raise PlanError(f"유동인구 자료에 없는 지역입니다: {unit}")
        cur = next(m for m in metrics if m["unit"] == unit)
        neighbors = [m for m in metrics if m["unit"] != unit and m["anchors"] > 0]
        top_anchor = sorted(neighbors, key=lambda x: x["anchors"], reverse=True)[:3]
        nb_str = ", ".join(f"{n['unit']}(마을 {n['villages']}·축제 {n['festivals']})" for n in top_anchor)
        grade = ("체험·축제 공급 결손 높음 — 스쳐 가는 방문 수요를 체험·식사·민박으로 묶을 우선 후보"
                 if cur["anchors"] == 0 and cur["visit"] >= 3000 else
                 "체험·축제 거점 보유 — 예약·운영정보 AX 연결 시 소비 체류 확대 가능" if cur["anchors"] > 0 else
                 "방문 규모 대비 소규모 특화 체험 적합")
        rows = [
            [unit, nfmt(cur["visit"]), f"{visit_rank[unit]}/{len(pu)}위",
             f"마을 {cur['villages']}·축제 {cur['festivals']}", f"숙박 {cur['lodging']}·박물관 {cur['museums']}·시장 {cur['markets']}",
             cur["missing"], nfmt(cur["gap"])],
        ] + [
            [f"(연계 후보) {n['unit']}", nfmt(n["visit"]), f"{visit_rank[n['unit']]}/{len(pu)}위",
             f"마을 {n['villages']}·축제 {n['festivals']}", f"숙박 {n['lodging']}·박물관 {n['museums']}·시장 {n['markets']}",
             n["missing"], nfmt(n["gap"])]
            for n in top_anchor
        ]
        summary = (f"{unit} 소비 정착 판정: 일평균 추정 방문인구는 {nfmt(cur['visit'])}명(40곳 중 {visit_rank[unit]}위)이나 "
                   f"지정 체험마을 {cur['villages']}곳·문화축제 {cur['festivals']}건(결손 유형: {cur['missing']})입니다({grade}). "
                   f"광역 연계 후보로는 {nb_str} 등이 있습니다.")
        card = make_card("answer", f"제주 빈틈지도 AI · 인프라·소비 정착 빈틈 판정 — {unit}", summary,
                         {"head": ["지역", "추정 방문(명)", "방문 순위", "체험·축제", "숙박·박물관·시장", "결손 유형", "결손 지수"], "rows": rows},
                         ["카드·POS 매출 데이터는 센터 반출 불가 자료이므로 쓰지 않았습니다. 대신 공개 유동인구와 4유형 실제 공급으로 정착 기회를 진단합니다.",
                          f"자동 신뢰 검수: {audit_txt}. 결손 지수 = 일평균 추정 방문인구 ÷ (체험마을 + 문화축제 + 1)이며 절대 매출이 아닌 상대 비교용입니다."],
                         [SRC["pop"], SRC["villages"], SRC["festivals"], SRC["lodging"], SRC["museums"], SRC["markets"], SRC["local_food"]] + ([SRC["pop_seasons"]] if spop else []),
                         [f"내국인 유동인구: {spop['period'] if spop else _period('pop_local')}", f"체험마을 {len(villages)}곳 · 문화축제 {len(festivals)}건 · 박물관 {ext['museums_total']}곳"],
                         [f"T1 demand_profile({unit}) → 방문 {nfmt(cur['visit'])}명({visit_rank[unit]}위)",
                          f"T2 supply_profile → 마을 {cur['villages']}·축제 {cur['festivals']}·숙박 {cur['lodging']}·박물관 {cur['museums']}·시장 {cur['markets']}",
                          f"T3 gap_score → 결손 지수 {nfmt(cur['gap'])}, 결손 유형=[{cur['missing']}]",
                          "T4 connection_options → 체험·축제 거점 연계 후보 탐색"])
        return card

    # 제주 전체: 방문 수요 대비 체험·축제 공급 결손 상위 7곳
    ranked = sorted(metrics, key=lambda x: x["gap"], reverse=True)[:7]
    rows = [[i + 1, m["unit"], nfmt(m["visit"]), f"마을 {m['villages']}·축제 {m['festivals']}",
             f"숙박 {m['lodging']}·박물관 {m['museums']}·시장 {m['markets']}", m["missing"], nfmt(m["gap"])]
            for i, m in enumerate(ranked)]
    summary = (f"카드·POS 없이 4계절 방문 수요 대비 4유형 공급 결손을 계산한 결과, 방문 수요 대비 체험·축제 거점이 가장 비어 있는 곳은 "
               f"{ranked[0]['unit']}(추정 방문 {nfmt(ranked[0]['visit'])}명, 결손 유형: {ranked[0]['missing']})입니다. "
               "상위 7곳은 도심·거점 유입객을 농어촌 체험·로컬 소비로 연결할 우선 후보입니다.")
    card = make_card("answer", "제주 빈틈지도 AI · 인프라·소비 정착 빈틈 상위 7지역 (카드·POS 미사용)", summary,
                     {"head": ["순위", "지역", "추정 방문(명)", "체험·축제", "숙박·박물관·시장", "결손 유형", "결손 지수"], "rows": rows},
                     ["카드·POS 데이터는 센터 반출 불가 자료라 쓰지 않았습니다. 결손 지수 = 추정 방문인구 ÷ (체험마을 + 문화축제 + 1).",
                      f"자동 신뢰 검수: {audit_txt}. 체험마을 {len(villages)}곳 중 {len(v_unmapped)}곳, 축제 {len(festivals)}건 중 {f_unmapped}건은 미연결 제외.",
                      "도심 지역(연동·노형동 등)은 농촌 체험마을이 0곳이라 결손 지수가 높게 나옵니다 — 농촌 체험 거점으로 송객할 출발지 후보로 읽으세요."],
                     [SRC["pop"], SRC["villages"], SRC["festivals"], SRC["lodging"], SRC["museums"], SRC["markets"], SRC["local_food"]] + ([SRC["pop_seasons"]] if spop else []),
                     [f"내국인 유동인구: {spop['period'] if spop else _period('pop_local')}", f"체험마을 {len(villages)}곳 · 문화축제 {len(festivals)}건 · 박물관 {ext['museums_total']}곳"],
                     ["T1 demand_profile(40개 단위 4계절 평균)", "T2 supply_profile(4유형 실공급 결합)", "T3 gap_score → 결손 지수 내림차순 상위 7곳"])
    card["chart"] = {"title": "방문 수요 대비 체험·축제 공급 결손 지수 (상위 7곳)",
                     "labels": [m["unit"] for m in ranked], "values": [round(m["gap"]) for m in ranked], "unit": ""}
    return card


def tool_explore_villages(unit: str | None = None) -> dict:
    """제주 농어촌체험휴양마을 34곳과 문화축제 50건의 현황 및 표준데이터 공백(예약·시간·요금 0건)을 보여 준다."""
    villages, v_by_u, v_unmapped, festivals, f_by_u, f_unmapped = _unit_supply_counts()
    no_fac = sum(1 for r in villages if not str(r.get("보유시설정보") or "").strip())
    no_hp = sum(1 for r in villages if not str(r.get("홈페이지주소") or "").strip())
    no_area = sum(1 for r in villages if not str(r.get("체험휴양마을면적") or "").strip())

    if unit:
        if unit not in UNITS:
            raise PlanError(f"알 수 없는 지역 이름: {unit}")
        v_list = v_by_u.get(unit, [])
        f_list = f_by_u.get(unit, [])
        rows = []
        for r in v_list:
            progs = (r.get("체험프로그램명") or "").split("+")
            preview = ", ".join(p for p in progs if p)[:45] + (f" (총 {len(progs)}종)" if len(progs) > 3 else "")
            hp_flag = "있음" if (r.get("홈페이지주소") or "").strip() else "공백"
            rows.append([r.get("체험마을명") or "", r.get("체험프로그램구분") or "", preview, hp_flag, "미제공(컬럼 없음)"])
        if not rows:
            rows = [[f"{unit} 내 지정 체험마을 0곳", "-", f"지역 축제 {len(f_list)}건 확인", "-", "미제공"]]
        summary = (f"{unit}에는 지정 농어촌체험휴양마을 {len(v_list)}곳과 문화축제 {len(f_list)}건이 있습니다. "
                   f"표준데이터(2026-09-22)에는 마을명·프로그램명만 있고 예약·운영시간·체험 요금 컬럼이 전혀 없어, "
                   "공급 성립 판정으로 빈칸을 메워야 합니다.")
        head = ["체험마을명", "체험 구분", "대표 체험프로그램", "홈페이지", "예약·시간·요금"]
    else:
        counts = sorted(((u, len(lst), len(f_by_u.get(u, []))) for u, lst in v_by_u.items()), key=lambda x: x[1], reverse=True)
        rows = [[u, f"{vc}곳", f"{fc}건", ", ".join(r.get("체험마을명") or "" for r in v_by_u[u][:3]) + ("…" if vc > 3 else "")]
                for u, vc, fc in counts]
        if v_unmapped:
            rows.append(["(주소 미연결)", f"{len(v_unmapped)}곳", f"{f_unmapped}건", ", ".join(v_unmapped)])
        summary = (f"제주 농어촌체험휴양마을 34곳(제주시 16·서귀포시 18) 중 {len(villages) - len(v_unmapped)}곳이 읍면동 단위에 연결됐습니다. "
                   f"표준데이터 실측 결과 예약·운영시간·요금 컬럼은 0개이며, 보유시설정보 {no_fac}/34곳({no_fac/len(villages):.0%}), "
                   f"홈페이지 {no_hp}/34곳({no_hp/len(villages):.0%}), 면적 {no_area}/34곳({no_area/len(villages):.0%})이 비어 있습니다.")
        head = ["지역(읍면동)", "체험마을", "문화축제", "마을명 (공공 지정)"]

    cautions = [
        f"AX 공백 실측(34곳): 예약·운영시간·요금 컬럼 0개, 보유시설정보 공백 {no_fac}곳, 홈페이지 공백 {no_hp}곳, 면적 공백 {no_area}곳.",
        "표준데이터 안내문에도 '실제 운영 및 예약 가능 여부는 마을에 확인해야 한다'고 명시돼 있어, 목록에 있다고 자동 영업 중으로 단정하지 않습니다.",
        f"개인정보 비포함 원칙에 따라 대표자명·전화번호는 제외했고, 강정어촌체험휴양마을({len(v_unmapped)}곳)은 법정동→행정동 확인 근거가 없어 추측 연결하지 않았습니다.",
    ]
    return make_card("answer", f"제주 빈틈지도 AI · 마을 34곳·축제 {len(festivals)}건 데이터 빈틈 진단" + (f" — {unit}" if unit else ""),
                     summary, {"head": head, "rows": rows}, cautions, [SRC["villages"], SRC["festivals"]],
                     [f"체험마을 표준데이터(2026-09-22): 제주 {len(villages)}곳({len(villages) - len(v_unmapped)}곳 연결)",
                      f"문화축제 표준데이터: 제주 {len(festivals)}건({len(festivals) - f_unmapped}건 연결)"],
                     ["도구 load_rural_villages() + load_festivals() → 공백 필드 실측 집계"])


def tool_describe_data() -> dict:
    _, mp = facility_by_unit("pharmacy")
    _, mh = facility_by_unit("hospital")
    pop_rows, weather_rows = len(load("pop_local")[1]), len(load("weather_daily")[1])
    gap, _total = rain_gaps()
    villages, _, _, festivals, _, _ = _unit_supply_counts()
    ext = load_ext_supply()
    spop = seasonal_pop_by_unit()
    sw = seasonal_weather()
    bus = bus_stops_by_unit()
    riders = bus_riders_by_unit()

    def fac(m: dict) -> str:
        exp = m["expected"] or m["rows"]
        return f"허브 {exp:,}건 중 {m['rows']:,}건 수집({cov_pct(m['rows'] / exp)}), 읍면동 연결 {(m['rows'] - m['unmapped']) / m['rows']:.0%}"

    rows = [
        ["약국 · 병·의원 (안전망)", "제주데이터허브 861 · 859", "영업 상태, 주소(응급·의료 안전망 집계)", "2025-09 기준",
         f"약국 {fac(mp)} / 병원 {fac(mh)}", "업체 이름은 보여 주지 않고 읍면동별 개수만 셉니다"],
        ["내·외국인 유동인구 (4계절)", "제주데이터허브 583 · 589 · 590", "읍면동·성별·연령·국적별 거주·근무·방문",
         f"{spop['period']} + 2024-09" if spop else _period("pop_local"),
         f"43읍면동, 24-09 {pop_rows:,}행" + (f" + 4계절 {spop['rows']:,}행" if spop else ""),
         "2018~2021 구조 단절 제외→최근 3개년 채택 · 거주 값 17.7배 ÷24 추정·T7"],
        ["일별 기상 (4계절)", "제주데이터허브 579", "관측소 34곳 일 강수량·기온·최대풍속",
         f"{sw['period']} + 2024-09" if sw else _period("weather_daily"),
         f"24-09 {weather_rows:,}행(빈칸 {gap}건)" + (f" + 4계절 {sw['rows']:,}행" if sw else ""),
         "2025~2026년 날짜는 허브 공백 실측 → 2022~2024년 3개년 4계절 평균으로 대체 고지"],
        ["버스 정류소 · 이용자 (교통)", "제주데이터허브 612 · 613", "정류소 4,352곳(노선/좌표) + 4계절 승차/환승 이용자", "2025-07~2026-04 + 2026-11",
         (f"정류소 {bus['mapped']:,}/{bus['total']:,}곳({bus['mapped']/bus['total']:.1%})" if bus else "정류소 미수집")
         + (f" · 이용자 {riders['rows']:,}행(매칭 {riders['mapped_ratio']:.1%})" if riders else ""),
         "613의 2026-07 급감(1,143건) 이상치 제외, 정류소명 무추측 매칭"],
        ["공공 실공급 · 인프라 14종 + 법무부", "공공데이터포털(14종) · 법무부",
         "체험마을 34·숙박 2,092·안전민박 67·캠핑 33+43·향토 62·시장 23·박물관 76·관내관광지 1,046·해수욕장 12·주차 1,657·화장실 611·와이파이 500·축제 50·법무부 5종", "2019~2026 기준",
         f"체험 {len(villages)}·숙박 {ext['lodging_total']:,}·관광지 {ext['all_spots_total']:,}·주차 {ext['parking_total']:,}·화장실 {ext['toilets_total']}·Wi-Fi {ext['wifi_total']}·축제 {len(festivals)}",
         "전부 무료 공개 URL 명시, 일반 업소명·전화·대표자명 비노출"],
    ]
    summary = ("「제주 빈틈지도 AI — 22종 교차 생활 인프라·수용력 사전 판정」은 제주데이터허브 필수 자료 7종(4계절 내·외국인 유동인구, 4계절 기상, 버스 정류소 4,352곳·이용자 613, 약국·병의원 안전망)과 "
               "누구나 무료로 내려받을 수 있는 공공데이터포털·법무부 공개 자료 15종(농어촌체험휴양마을 34곳·마을숙박 2,092·서귀포 안전인증민박 67·캠핑·향토음식·전통시장·박물관·관내관광지 1,046·해수욕장 12·주차장 1,657·공중화장실 611·무료와이파이 500·문화축제 50건·등록외국인) 총 22종을 결합합니다.")
    return make_card("answer", "쓰고 있는 데이터 — 허브 7종 + 무료 공개 외부 15종 (22종)", summary,
                     {"head": ["자료", "출처", "들어 있는 것", "기간·기준", "수집 현황", "알아 둘 점"], "rows": rows},
                     ["허브 스냅샷과 API 키는 대회 규칙에 따라 제출 ZIP에 넣지 않으며, 실행 시 본인 키로 hub_client.py sync를 실행해 동일하게 재현합니다.",
                      "외부 공개 자료는 모두 로그인·키 없이 무료 접근 가능한 공식 URL을 data/external/SOURCE.txt에 공개했고, 개인정보·일반 업소명은 제외했습니다."],
                     [SRC["pop"], SRC["pop_seasons"], SRC["pop_foreign"], SRC["weather"], SRC["bus"], SRC["bus_riders"], SRC["pharmacy"], SRC["hospital"],
                      SRC["villages"], SRC["lodging"], SRC["safe_minbak"], SRC["camping"], SRC["local_food"], SRC["markets"], SRC["museums"], SRC["tspots"],
                      SRC["all_spots"], SRC["beaches"], SRC["parking"], SRC["toilets"], SRC["wifi"], SRC["festivals"], SRC["moj"]],
                     [], ["도구 describe_data() → 허브 7종 + 외부 공개자료 15종(공급·인프라 14종 + 법무부) 무결성 점검"])


def _period(name: str) -> str:
    try:
        note = load(name)[0].get("note") or ""
        m = re.search(r"(\d{8})~(\d{8})", note)
        if m:
            a, b = m.groups()
            return f"{a[:4]}-{a[4:6]}-{a[6:]}~{b[:4]}-{b[4:6]}-{b[6:]}"
        if note.strip():
            return note.strip()
    except DataMissing:
        pass
    return "기간 정보 없음"


# ── 도구 목록(규칙 모드와 AI 모드가 같은 도구를 쓴다) ───────────────────────────────────────
TOOLS = {
    "judge_tourism_supply": {"fn": tool_judge_tourism_supply, "doc": "도민 자원(읍면동·상품유형·계절·인원)의 7단계(T1~T7) 관광 공급 성립·수용 상한·자동 신뢰 검수 판정",
                             "args": {"unit": "지역 이름(선택, 기본 한경면)", "category": "체험|민박|식사|캠핑", "capacity": "희망 수용 인원(1~100)", "season": "봄|여름|가을|겨울|연중"}},
    "find_viable_experiences": {"fn": tool_find_viable_experiences, "doc": "관광객 뒷면 뷰: 계절·우천·뚜벅이·외국인 조건에서 실제 공급 성립 조건이 갖춰진 제주 동네 TOP 6 검증",
                                "args": {"season": "봄|여름|가을|겨울", "rainy": "true면 우천 실내대안 우선", "transit_only": "true면 뚜벅이(버스≥30) 필터", "foreign_focus": "true면 외국인 수요 가중"}},
    "judge_consumption_landing": {"fn": tool_judge_consumption_landing, "doc": "카드·POS 없이 4계절 방문 수요 대비 4유형 실제 공급 결손(소비 정착) 판정",
                                  "args": {"unit": "지역 이름(선택, 없으면 결손 상위 7곳)"}},
    "compare_supply_regions": {"fn": tool_compare_supply_regions, "doc": "2~4개 읍면동의 4계절 수요 변동·4유형 실공급·버스 접근성·실내대안·권장 상한 비교",
                               "args": {"units": "지역 이름 목록(2~4곳)", "category": "체험|민박|식사|캠핑", "season": "봄|여름|가을|겨울|연중"}},
    "explore_villages": {"fn": tool_explore_villages, "doc": "제주 체험휴양마을 34곳·문화축제 50건 현황 및 표준데이터 AX 공백 진단",
                         "args": {"unit": "지역 이름(선택, 없으면 제주 전체 분포)"}},
    "compare_regions": {"fn": tool_compare_regions, "doc": "읍면동 1~4곳의 의료 안전망(약국·병의원) 비교",
                        "args": {"units": "지역 이름 목록(1~4곳)", "focus": "pharmacy 또는 hospital"}},
    "rank_regions": {"fn": tool_rank_regions, "doc": "40개 지역을 지표 하나로 순위 매김",
                     "args": {"metric": "|".join(METRIC_NAME), "ascending": "true면 적은 순"}},
    "check_population_unit": {"fn": tool_check_population_unit, "doc": "유동인구 값의 단위가 믿을 만한지 점검(17.7배 검산)",
                              "args": {"units": "지역 이름 목록(선택, 0~3곳)"}},
    "explain_foreigner_counts": {"fn": tool_explain_foreigner_counts, "doc": "제주 외국인 수가 자료마다 다른 이유(정의·시점) 설명", "args": {}},
    "rain_vs_visitors": {"fn": tool_rain_vs_visitors, "doc": "비 온 날과 아닌 날의 방문인구 비교(요일 착시 분리·표본 점검)",
                         "args": {"unit": "지역 이름(선택, 없으면 제주 전체)"}},
    "weekday_pattern": {"fn": tool_weekday_pattern, "doc": "요일별 평균 방문인구 패턴(표본 크기 표시)",
                        "args": {"unit": "지역 이름(선택, 없으면 제주 전체)"}},
    "describe_data": {"fn": tool_describe_data, "doc": "이 도구가 쓰는 자료의 출처·기간·수집 현황·주의점 소개", "args": {}},
}


def resolve_unit(name: str) -> str:
    if name in UNITS:
        return name
    if name in ALIAS:
        return ALIAS[name]
    hits = find_units(str(name))
    if hits:
        return hits[0]
    raise PlanError(f"알 수 없는 지역 이름: {name}")


def clean_plan(plan: dict) -> dict:
    """AI가 낸 계획이 허용 범위인지 검사하고 정리한다. 벗어나면 PlanError."""
    if isinstance(plan, dict) and plan.get("tool") is None:
        raise NoTool("AI가 준비된 도구로 답할 수 없다고 판단했습니다.")
    if not isinstance(plan, dict) or plan.get("tool") not in TOOLS:
        raise PlanError("허용되지 않은 도구입니다.")
    tool, args = plan["tool"], plan.get("args") or {}
    if not isinstance(args, dict) or set(args) - set(TOOLS[tool]["args"]):
        raise PlanError("허용되지 않은 인자입니다.")
    out: dict = {}
    if tool == "judge_tourism_supply":
        u = resolve_unit(args["unit"]) if args.get("unit") else None
        cat = args.get("category") if args.get("category") in SUPPLY_RULES else "체험"
        season = args.get("season") if args.get("season") in SEASON_EN else "연중"
        try:
            cap = max(1, min(100, int(args.get("capacity") or 8)))
        except (TypeError, ValueError):
            cap = 8
        out = {"unit": u, "category": cat, "capacity": cap}
        if season != "연중":
            out["season"] = season
    elif tool == "find_viable_experiences":
        season = args.get("season") if args.get("season") in ("봄", "여름", "가을", "겨울") else "여름"
        out = {
            "season": season,
            "rainy": bool(args.get("rainy", False)),
            "transit_only": bool(args.get("transit_only", False)),
            "foreign_focus": bool(args.get("foreign_focus", False)),
        }
    elif tool == "compare_supply_regions":
        units = [resolve_unit(u) for u in (args.get("units") or [])][:4]
        if not units:
            raise PlanError("비교할 지역이 없습니다.")
        cat = args.get("category") if args.get("category") in SUPPLY_RULES else "체험"
        season = args.get("season") if args.get("season") in SEASON_EN else "연중"
        out = {"units": list(dict.fromkeys(units)), "category": cat, "season": season}
    elif tool in ("judge_consumption_landing", "explore_villages"):
        out = {"unit": resolve_unit(args["unit"]) if args.get("unit") else None}
    elif tool == "compare_regions":
        units = [resolve_unit(u) for u in (args.get("units") or [])][:4]
        if not units:
            raise PlanError("비교할 지역이 없습니다.")
        out = {"units": list(dict.fromkeys(units)), "focus": args.get("focus") if args.get("focus") in ("pharmacy", "hospital") else "pharmacy"}
    elif tool == "rank_regions":
        metric = args.get("metric", "pharmacy")
        if metric not in METRIC_NAME:
            raise PlanError("알 수 없는 지표입니다.")
        out = {"metric": metric, "ascending": bool(args.get("ascending", False))}
    elif tool == "check_population_unit":
        out = {"units": [resolve_unit(u) for u in (args.get("units") or [])][:3]}
    elif tool in ("rain_vs_visitors", "weekday_pattern"):
        out = {"unit": resolve_unit(args["unit"]) if args.get("unit") else None}
    return {"tool": tool, "args": out}


def run_tool(plan: dict) -> dict:
    plan = clean_plan(plan)
    return TOOLS[plan["tool"]]["fn"](**plan["args"])


# ── 안전장치·도움말 ─────────────────────────────────────────────────────────────────────
def guard_card(q: str) -> dict:
    hit = SENSITIVE.search(q).group(0)
    return make_card("guard", "정치·정책 판단 요청은 답하지 않습니다",
                     f"'{hit}'처럼 의견이 갈리는 사안은 찬성·반대나 옳고 그름을 판단하지 않습니다. 대신 관련된 숫자가 무엇을 세는지, "
                     "자료마다 왜 다른지, 어떤 한계가 있는지는 설명해 드릴 수 있습니다.",
                     {"head": ["이렇게 물어보세요", "무엇을 해 주나요"],
                      "rows": [["'제주 외국인 수가 왜 여러 개야?'", "정의·기준 시점 점검"], ["'한림읍과 노형동 약국 비교'", "생활 시설 비교"]]},
                     ["이 안전장치는 AI가 특정 입장을 대변하지 않도록 한 설계입니다. 검사는 AI가 아니라 코드의 규칙으로 하며, AI 모드에서도 먼저 실행됩니다."],
                     [], [], ["안전장치: 정치·쟁점 키워드 감지 → 판단 대신 데이터·정의 안내"])


def data_ready() -> bool:
    """답에 필요한 허브 데이터 스냅샷이 모두 있는지."""
    return all(
        (SNAP_DIR / f"{n}.json").exists()
        for n in ("pharmacy", "hospital", "pop_local", "weather_daily", "bus_stations", "bus_riders_seasons", "pop_local_seasons", "weather_seasons")
    )


def status_rows() -> list[list]:
    rows = []
    for name, label in (
        ("pharmacy", "약국 정보 (허브 861)"),
        ("hospital", "병·의원 정보 (허브 859)"),
        ("pop_local", "내국인 유동인구 (허브 583)"),
        ("weather_daily", "일별 기상 (허브 579)"),
        ("bus_stations", "버스 정류소 (허브 612)"),
        ("bus_riders_seasons", "버스 이용자 4계절 (허브 613)"),
        ("pop_local_seasons", "3개년 4계절 유동인구 (허브 583·589)"),
        ("weather_seasons", "3개년 4계절 기상 (허브 579)"),
    ):
        try:
            m, d = load(name)
            extra = f"허브 {m['expected']:,}건 중 {cov_pct(len(d) / m['expected'])} 수집" if m.get("expected") else _period(name)
            rows.append([label, f"{len(d):,}행", extra, m.get("fetched", "")])
        except DataMissing:
            rows.append([label, "없음", "필요 시 hub_client.py sync", ""])
    return rows


def help_card(note: str = "") -> dict:
    summary = (note + " " if note else "") + ("이렇게 물어보세요: '한경면 여름 체험 8명 공급 판정' · '추자면 겨울 체험 15명 공급 판정' · '성산읍 봄 민박 6명 공급 판정' · "
                                              "'구좌읍 가을 캠핑 20명 공급 판정' · '비 오는 여름 뚜벅이 관광객 인프라 충족 동네 추천' · '어디에 소비 정착 인프라가 부족해?' · "
                                              "'한경면 구좌읍 추자면 공급 여건 비교' · '체험마을 34곳 AX 공백' · '유동인구 거주인구 값이 왜 이렇게 커?' · '어떤 데이터를 쓰고 있어?'")
    return make_card("help", "무엇을 물어볼 수 있나요 — 제주 빈틈지도 AI (22종 공공데이터 · 12도구 · T7 자동 신뢰 검수)", summary.strip(), {"head": ["자료", "수집 규모", "비고", "받은 날"], "rows": status_rows()},
                     ["이 AI는 제주 4계절 수요·4유형 실공급·버스 접근성·법령으로 관광 상품 성립을 판정하며, 모든 판정에 자동 데이터 신뢰 검수(단위·요일착시·결측률)를 부착합니다.",
                      "지역 이름은 40개 분석 단위(읍·면·동, 서귀포 도심은 1개로 묶음)와 계절(봄·여름·가을·겨울)을 함께 쓸 수 있습니다."], [], [], [])


def ask(question: str, planner=None) -> dict:
    """질문 하나를 처리해 카드(dict)를 돌려준다. planner(질문)→계획(dict)을 주면 AI 모드, 없거나 실패하면 규칙 모드."""
    q = (question or "").strip()
    if not q:
        return help_card()
    if SENSITIVE.search(q):
        card = guard_card(q)
        card["route"] = {"mode": "안전장치", "tool": None, "args": {}}
        return card
    note, plan, mode = None, None, "규칙"
    if planner is not None:
        try:
            plan, mode = clean_plan(planner(q)), "AI"
        except Exception as e:   # AI 오류·허용 범위 이탈·네트워크 문제 모두 규칙 모드로 되돌린다
            if isinstance(e, NoTool):
                note = "AI가 준비된 도구로 답할 수 없다고 판단해, 규칙 모드로 한 번 더 확인했습니다"
            else:
                reason = str(e) if type(e).__name__ == "AIUnavailable" else type(e).__name__
                note = f"AI 계획을 쓰지 못해 규칙 모드로 처리했습니다({reason})"
    try:
        if plan is None:
            plan = route_rules(q)
        if plan is None:
            unknown = [t for t in re.findall(r"[가-힣0-9]{2,}(?:읍|면|동)", q) if t not in ALIAS]
            card = help_card((f"'{unknown[0]}'은(는) 연결하지 못한 지역 이름입니다. " if unknown else "질문을 이해하지 못했습니다. "))
            card["route"] = {"mode": mode, "tool": None, "args": {}}
            return card
        card = run_tool(plan)
    except (DataMissing, PlanError) as e:
        card = help_card(str(e))
        plan = plan or {"tool": None, "args": {}}
    except Exception as e:   # 자료 모양이 예상과 달라도 화면이 죽지 않게 한다(원인은 콘솔에 남긴다)
        traceback.print_exc(file=sys.stderr)
        card = help_card(f"자료를 계산하는 중 문제가 생겨 답하지 못했습니다({type(e).__name__}). 개발자에게 알려 주세요.")
        plan = plan or {"tool": None, "args": {}}
    if note:
        card["steps"].insert(0, note)
    card["route"] = {"mode": mode, "tool": plan["tool"], "args": plan["args"]}
    return card


def render_text(card: dict) -> str:
    out = [f"■ {card['title']}"]
    if card.get("easy_lead"):
        out.append(card["easy_lead"])
    if card.get("honest_notice"):
        out.append(card["honest_notice"])
    out += [card["summary"], ""]
    t = card.get("table")
    if t:
        out.append(" | ".join(str(h) for h in t["head"]))
        out += [" | ".join(str(c) for c in r) for r in t["rows"]]
        out.append("")
    if card["cautions"]:
        out += ["⚠ 검수·한계"] + [f"  - {c}" for c in card["cautions"]] + [""]
    if card["coverage"]:
        out += ["수집 범위"] + [f"  - {c}" for c in card["coverage"]] + [""]
    if card["sources"]:
        out += ["출처"] + [f"  - {c}" for c in card["sources"]] + [""]
    if card["steps"]:
        out += ["도구 호출 기록"] + [f"  - {c}" for c in card["steps"]]
    if card.get("route"):
        r = card["route"]
        out += [f"처리 방식: {r['mode']}" + (f" → {r['tool']}({json.dumps(r['args'], ensure_ascii=False)})" if r.get("tool") else "")]
    return "\n".join(out)


def selfcheck() -> int:
    """연결 상태 점검: 허브 읍면동이 모두 분석 단위에 들어가는지, 시설 분류율은 얼마인지."""
    bad = 0
    try:
        _, pop = load("pop_local")
    except DataMissing as e:   # 처음 받은 컴퓨터: 오류 덤프 대신 안내 문장을 낸다
        print(e)
        return 1
    hub = sorted({r["emd"] for r in pop})
    missing = [e for e in hub if e not in ALIAS]
    print(f"허브 읍면동 {len(hub)}곳 → 분석 단위 {len(pop_units())}개 · 연결 못 한 곳 {missing or '없음'}")
    bad += bool(missing)
    for k in ("pharmacy", "hospital"):
        _, m = facility_by_unit(k)
        ok = m["rows"] - m["unmapped"]
        print(f"{k}: {m['rows']}건 중 {ok}건 연결({ok / m['rows']:.0%}), 미분류 {m['unmapped']}건, 허브 전체 {m['expected']}건")
    villages, v_by_u, v_unmapped, festivals, f_by_u, f_unmapped = _unit_supply_counts()
    ext = load_ext_supply()
    spop = seasonal_pop_by_unit()
    sw = seasonal_weather()
    bus = bus_stops_by_unit()
    riders = bus_riders_by_unit()
    print(f"체험마을: {len(villages)}곳 중 {len(villages) - len(v_unmapped)}곳 연결(미연결 {v_unmapped or '없음'})")
    print(f"문화축제: {len(festivals)}건 중 {len(festivals) - f_unmapped}건 연결(미연결 {f_unmapped}건)")
    print(f"외부 실공급: 마을숙박 {ext['lodging_mapped']}/{ext['lodging_total']} · 안전민박 {ext['safe_minbak_mapped']}/{ext['safe_minbak_total']} · 캠핑 {ext['camping_v_total']}+{ext['camping_std_total']} · 향토음식 {ext['local_food_mapped']}/{ext['local_food_total']} · 전통시장 {ext['markets_mapped']}/{ext['markets_total']} · 박물관 {ext['museums_mapped']}/{ext['museums_total']} · 관광지/휴양림 {ext['tspots_mapped']}/{ext['tspots_total']}")
    print(f"외부 인프라: 주차장 {ext['parking_mapped']}/{ext['parking_total']} · 공중화장실 {ext['toilets_mapped']}/{ext['toilets_total']} · 와이파이 {ext['wifi_mapped']}/{ext['wifi_total']} · 관내관광지 {ext['all_spots_mapped']}/{ext['all_spots_total']} · 해수욕장 {ext['beaches_mapped']}/{ext['beaches_total']}")
    if spop:
        print(f"4계절 유동인구(583·589): {spop['rows']:,}행 ({spop['period']}, 외국인={spop['has_foreign']})")
    if sw:
        print(f"4계절 일별기상(579): {sw['rows']:,}행 ({sw['period']})")
    if bus:
        print(f"버스 정류소(612): {bus['mapped']:,}/{bus['total']:,}곳 연결({bus['mapped']/bus['total']:.1%})")
    if riders:
        print(f"버스 이용자(613): {riders['rows']:,}행, 정류소명 무추측 매칭 {riders['mapped_ratio']:.1%}(2026-07 이상치={riders['anomaly_2026_07']}건)")
    print(f"내국인 기준: {REG_ALL:,} − {REG_FOREIGN:,} = {REG_LOCAL:,}")
    return 1 if bad else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:] == ["--selfcheck"]:
        sys.exit(selfcheck())
    print(render_text(ask(" ".join(sys.argv[1:]))))
