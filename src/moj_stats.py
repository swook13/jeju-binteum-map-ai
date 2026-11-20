"""법무부 등록외국인 통계(2026.9.30 기준) 읽기 도구.

원본 xlsx는 data/external/ 에 그대로 두고(공공누리 4유형: 변경 금지) 이 모듈은 읽기만 한다.
출처와 이용조건은 data/external/SOURCE.txt 참고.

자체 점검:  python -I src/moj_stats.py     (agent 폴더에서 실행)
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import openpyxl

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "external"
BASE_DATE = "2026-09-30"
SOURCE_NOTE = "출처: 법무부 등록외국인 지역별 현황(2026.9.30 기준)"
JEJU = "제주특별자치도"

FILES = {
    "nation": "2.1. 등록외국인(지역별, 국적별) 현황(9월말).xlsx",
    "age": "2.2. 등록외국인(지역별, 연령별) 현황(9월말).xlsx",
    "status_major": "2.3. 등록외국인(지역별, 체류자격별 대분류) 현황(9월말).xlsx",
    "status_detail": "2.4. 등록외국인(지역별, 체류자격별 세부분류) 현황(9월말).xlsx",
    "emd_age": "2.5. 등록외국인(읍면동별, 연령별) 현황(9월말).xlsx",
}
WORKING_AGE_BANDS = ["20세~24세", "25세~29세", "30세~34세", "35세~39세", "40세~44세"]


def _to_int(value: str) -> int:
    value = value.replace(",", "").strip()
    return int(float(value)) if value not in ("", "-") else 0


@lru_cache(maxsize=None)
def _table(key: str) -> tuple[list[str], list[list[str]]]:
    """시트의 머리글 행('시도'로 시작)과 그 아래 본문 행을 문자열로 돌려준다."""
    wb = openpyxl.load_workbook(DATA_DIR / FILES[key], read_only=True, data_only=True)
    try:
        rows = [["" if c is None else str(c).strip() for c in row]
                for row in wb.worksheets[0].iter_rows(values_only=True)]
    finally:
        wb.close()
    head = next(i for i, r in enumerate(rows) if r and r[0] == "시도")
    return rows[head], rows[head + 1:]


def _region_rows(key: str) -> dict[str, dict[str, int]]:
    """제주의 시군구별(키 '총계'는 도 전체) 총계 행을 {지역: {항목: 값}}으로 돌려준다."""
    header, body = _table(key)
    start = header.index("총합계")
    sex = header.index("성별") if "성별" in header else None
    out: dict[str, dict[str, int]] = {}
    for r in body:
        if r[0] != JEJU or (sex is not None and r[sex] != "총계"):
            continue
        out[r[1]] = {name: _to_int(v) for name, v in zip(header[start:], r[start:]) if name}
    return out


def nation_by_region() -> dict[str, dict[str, int]]:
    """국적별 등록외국인(시군구 단위). 예: nation_by_region()['총계']['중국']"""
    return _region_rows("nation")


def status_by_region(detail: bool = False) -> dict[str, dict[str, int]]:
    """체류자격별 등록외국인(시군구 단위). detail=True면 세부분류."""
    return _region_rows("status_detail" if detail else "status_major")


def emd_age_rows() -> list[dict]:
    """제주 읍면동별 연령·성별 행: sigungu, emd, sex('총계'|'남성'|'여성'), total, ages."""
    header, body = _table("emd_age")
    age_names = header[5:]
    out = []
    for r in body:
        if r[0] != JEJU or r[2] in ("총계", "시도별총계"):
            continue
        out.append({
            "sigungu": r[1], "emd": r[2], "sex": r[3], "total": _to_int(r[4]),
            "ages": {n: _to_int(v) for n, v in zip(age_names, r[5:]) if n},
        })
    return out


def emd_totals() -> dict[tuple[str, str], int]:
    """읍면동별 등록외국인 총계: {(시군구, 읍면동): 명}"""
    return {(r["sigungu"], r["emd"]): r["total"] for r in emd_age_rows() if r["sex"] == "총계"}


def emd_profile(emd: str) -> dict:
    """한 읍면동의 규모·성별·연령 구성. 이름이 여러 시군구에 있으면 ValueError."""
    rows = [r for r in emd_age_rows() if r["emd"] == emd]
    if not rows:
        raise KeyError(f"읍면동을 찾지 못함: {emd}")
    if len({r["sigungu"] for r in rows}) > 1:
        raise ValueError(f"같은 이름의 읍면동이 여러 시군구에 있음: {emd}")
    by_sex = {r["sex"]: r for r in rows}
    total = by_sex["총계"]["total"]
    male = by_sex["남성"]["total"]
    working = sum(by_sex["총계"]["ages"].get(b, 0) for b in WORKING_AGE_BANDS)
    return {
        "sigungu": rows[0]["sigungu"], "emd": emd, "total": total,
        "male": male, "female": by_sex["여성"]["total"],
        "male_ratio": male / total if total else 0.0,
        "age_20_44": working, "age_20_44_ratio": working / total if total else 0.0,
        "ages": by_sex["총계"]["ages"], "source": SOURCE_NOTE,
    }


def main() -> None:
    nation = nation_by_region()
    do_total = nation["총계"]["총합계"]
    emd = emd_totals()
    print(f"기준일 {BASE_DATE} · {SOURCE_NOTE}")
    print(f"제주 등록외국인 {do_total:,}명 (제주시 {nation['제주시']['총합계']:,} · 서귀포시 {nation['서귀포시']['총합계']:,})")
    print(f"읍면동 {len(emd)}곳 합계 {sum(emd.values()):,}명 → 도 전체와 일치: {sum(emd.values()) == do_total}")
    top = sorted(emd.items(), key=lambda kv: -kv[1])[:5]
    print("읍면동 상위 5:", ", ".join(f"{e} {n:,}" for (_, e), n in top))
    skip = {"총합계"}
    nations = sorted(((k, v) for k, v in nation["총계"].items() if k not in skip), key=lambda kv: -kv[1])[:5]
    print("국적 상위 5:", ", ".join(f"{k} {v:,}" for k, v in nations))
    p = emd_profile("한림읍")
    print(f"한림읍 {p['total']:,}명 · 남성 {p['male']:,}({p['male_ratio']:.1%}) · 20~44세 {p['age_20_44']:,}({p['age_20_44_ratio']:.1%})")
    st = status_by_region(detail=True)["총계"]
    print("체류자격 세부 상위 3:", ", ".join(f"{k} {v:,}" for k, v in sorted(((k, v) for k, v in st.items() if k not in skip), key=lambda kv: -kv[1])[:3]))


if __name__ == "__main__":
    main()
