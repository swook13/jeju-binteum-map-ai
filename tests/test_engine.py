"""엔진 시험 — 표준 라이브러리 unittest만 쓴다.

실행: python -m unittest discover -s tests -v   (agent 폴더에서)
허브 데이터 스냅샷이 없는 환경에서는 데이터가 필요한 시험만 건너뛴다.
"""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import engine  # noqa: E402

HAS_DATA = all((engine.SNAP_DIR / f"{n}.json").exists() for n in ("pharmacy", "hospital", "pop_local", "weather_daily"))
needs_data = unittest.skipUnless(HAS_DATA, "허브 데이터 스냅샷이 없어 건너뜀")


class TextHelpers(unittest.TestCase):
    def test_josa(self):
        self.assertEqual(engine.josa("노형동", "이", "가"), "노형동이")
        self.assertEqual(engine.josa("한림읍", "이", "가"), "한림읍이")
        self.assertEqual(engine.josa("연동", "이", "가"), "연동이")
        self.assertEqual(engine.josa("도두", "이", "가"), "도두가")
        self.assertEqual(engine.josa("서귀포 도심(송산·정방·중앙·천지동)", "이", "가"), "서귀포 도심(송산·정방·중앙·천지동)이")

    def test_coverage_is_never_rounded_up_to_100(self):
        self.assertEqual(engine.cov_pct(1063 / 1067), "99.6%")
        self.assertEqual(engine.cov_pct(309 / 318), "97%")
        self.assertEqual(engine.cov_pct(1.0), "100%")

    def test_pct(self):
        self.assertEqual(engine.pct(0.041), "+4%")
        self.assertEqual(engine.pct(-0.034), "-3%")
        self.assertEqual(engine.pct(-0.003), "0%")   # '-0%' 표기를 피한다


class UnitNames(unittest.TestCase):
    def test_alias_maps_to_known_units(self):
        self.assertEqual(engine.ALIAS["이도일동"], "이도1동")
        self.assertEqual(engine.ALIAS["법환동"], "대륜동")
        self.assertEqual(engine.ALIAS["서귀동"], engine.SEO_CORE)
        self.assertEqual(len(engine.UNITS), 40)

    def test_unconfirmed_mappings_are_not_guessed(self):
        for name in ("강정동", "대포동", "색달동", "상예동", "하예동", "신효동", "하효동", "도남동"):
            self.assertNotIn(name, engine.ALIAS, f"{name}은 근거가 없어 연결하지 않기로 했다")

    def test_find_units_order_and_boundary(self):
        self.assertEqual(engine.find_units("노형동과 한림읍 비교"), ["노형동", "한림읍"])
        self.assertEqual(engine.find_units("한림읍이랑 애월읍 약국"), ["한림읍", "애월읍"])
        self.assertEqual(engine.find_units("서귀포 도심 병원"), [engine.SEO_CORE])

    def test_ambiguous_short_name_needs_context(self):
        self.assertEqual(engine.find_units("API 연동 어떻게 해?"), [])
        self.assertEqual(engine.find_units("연동 약국 현황"), ["연동"])


class Routing(unittest.TestCase):
    def tool(self, q):
        plan = engine.route_rules(q)
        return plan["tool"] if plan else None

    def test_core_questions(self):
        self.assertEqual(self.tool("한림읍과 노형동 약국 비교"), "compare_regions")
        self.assertEqual(self.tool("병원이 가장 적은 지역은?"), "rank_regions")
        self.assertEqual(self.tool("유동인구 거주인구 값이 왜 이렇게 커?"), "check_population_unit")
        self.assertEqual(self.tool("비 오는 날 한림읍 방문 인구는?"), "rain_vs_visitors")
        self.assertEqual(self.tool("제주 외국인 수가 왜 여러 개야?"), "explain_foreigner_counts")

    def test_new_tools_are_routed(self):
        self.assertEqual(self.tool("어떤 데이터를 쓰고 있어?"), "describe_data")
        self.assertEqual(self.tool("한림읍은 무슨 요일에 사람이 많아?"), "weekday_pattern")
        self.assertEqual(self.tool("주말에 노형동 방문 인구는?"), "weekday_pattern")
        self.assertEqual(self.tool("비 오는 평일에 한림읍 방문 인구는?"), "rain_vs_visitors")   # 비가 먼저

    def test_data_complaint_is_not_describe(self):
        self.assertEqual(self.tool("유동인구 데이터가 왜 이렇게 커?"), "check_population_unit")

    def test_bigyo_is_not_rain(self):
        self.assertEqual(self.tool("한림읍과 노형동 인구 비교해줘"), "compare_regions")

    def test_unknown_question(self):
        self.assertIsNone(self.tool("오늘 점심 뭐 먹지?"))

    def test_hospital_focus(self):
        self.assertEqual(engine.route_rules("노형동 병원 현황")["args"]["focus"], "hospital")
        self.assertEqual(engine.route_rules("노형동 약국 현황")["args"]["focus"], "pharmacy")

    def test_supply_and_landing_routing(self):
        p1 = engine.route_rules("한경면 민박 10명 공급 판정")
        self.assertEqual(p1, {"tool": "judge_tourism_supply", "args": {"unit": "한경면", "category": "민박", "capacity": 10}})
        p2 = engine.route_rules("어디에 소비 정착 인프라가 부족해?")
        self.assertEqual(p2, {"tool": "judge_consumption_landing", "args": {"unit": None}})
        p3 = engine.route_rules("한림읍 소비 정착 판정")
        self.assertEqual(p3, {"tool": "judge_consumption_landing", "args": {"unit": "한림읍"}})
        p4 = engine.route_rules("체험마을 34곳 현황과 AX 공백")
        self.assertEqual(p4, {"tool": "explore_villages", "args": {"unit": None}})

    def test_supply_category_and_capacity_parsing(self):
        self.assertEqual(engine.route_rules("한림읍 식사 12명 성립 판정")["args"], {"unit": "한림읍", "category": "식사", "capacity": 12})
        self.assertEqual(engine.route_rules("구좌읍 캠핑 300명 공급 판정")["args"], {"unit": "구좌읍", "category": "캠핑", "capacity": 100})
        self.assertEqual(engine.route_rules("체험 공급 판정")["args"], {"unit": None, "category": "체험", "capacity": 8})


class Guard(unittest.TestCase):
    def test_sensitive_questions_are_not_answered(self):
        for q in ("무사증 폐지 찬성이야 반대야?", "민주당이 잘했어?", "제2공항 어떻게 생각해"):
            card = engine.ask(q)
            self.assertEqual(card["kind"], "guard", q)
            self.assertEqual(card["route"]["mode"], "안전장치")

    def test_guard_runs_before_ai_planner(self):
        def planner(q):
            raise AssertionError("민감 질문은 AI 계획기에 보내면 안 된다")
        self.assertEqual(engine.ask("무사증 찬성?", planner=planner)["kind"], "guard")


class PlanValidation(unittest.TestCase):
    def test_accepts_valid_and_normalizes_names(self):
        plan = engine.clean_plan({"tool": "compare_regions", "args": {"units": ["서귀동", "노형동", "노형동"], "focus": "hospital"}})
        self.assertEqual(plan["args"]["units"], [engine.SEO_CORE, "노형동"])
        self.assertEqual(plan["args"]["focus"], "hospital")
        sup = engine.clean_plan({"tool": "judge_tourism_supply", "args": {"unit": "서귀동", "category": "식사", "capacity": 999}})
        self.assertEqual(sup["args"], {"unit": engine.SEO_CORE, "category": "식사", "capacity": 100})
        land = engine.clean_plan({"tool": "judge_consumption_landing", "args": {"unit": "이도일동"}})
        self.assertEqual(land["args"], {"unit": "이도1동"})

    def test_rejects_unknown_tool_args_and_regions(self):
        for bad in ({"tool": "delete_everything", "args": {}},
                    {"tool": "compare_regions", "args": {"units": ["노형동"], "shell": "rm -rf"}},
                    {"tool": "compare_regions", "args": {"units": ["화성시"]}},
                    {"tool": "rank_regions", "args": {"metric": "secrets"}},
                    {"tool": "judge_tourism_supply", "args": {"unit": "화성시"}},
                    {"tool": "judge_consumption_landing", "args": {"unit": "화성시"}},
                    {"tool": "explore_villages", "args": {"unit": "화성시"}},
                    "문자열", None):
            with self.assertRaises(engine.PlanError, msg=str(bad)):
                engine.clean_plan(bad)

    def test_external_villages_work_without_hub_snapshots(self):
        old_snap = engine.SNAP_DIR
        try:
            engine.SNAP_DIR = Path(r"C:\nonexistent_jeju_snap_dir")
            engine.foreign_pop_by_unit.cache_clear()
            self.assertIsNone(engine.foreign_pop_by_unit())
            card = engine.tool_explore_villages("한경면")
            self.assertEqual(card["kind"], "answer")
            self.assertIn("4곳", card["summary"])
        finally:
            engine.SNAP_DIR = old_snap
            engine.foreign_pop_by_unit.cache_clear()

    def test_village_unit_does_not_guess_gangjeong(self):
        villages = engine.load_rural_villages()
        gj = next(r for r in villages if "강정" in (r.get("체험마을명") or ""))
        bh = next(r for r in villages if "법환" in (r.get("체험마을명") or ""))
        self.assertIsNone(engine.village_unit(gj))
        self.assertEqual(engine.village_unit(bh), "대륜동")

    def test_no_tool_is_distinguished(self):
        with self.assertRaises(engine.NoTool):
            engine.clean_plan({"tool": None, "args": {}})

    def test_failed_planner_falls_back_to_rules(self):
        def planner(q):
            raise RuntimeError("네트워크 오류")
        card = engine.ask("제주 외국인 수가 왜 여러 개야?", planner=planner)
        self.assertEqual(card["route"]["mode"], "규칙")
        self.assertTrue(any("규칙 모드로 처리" in s for s in card["steps"]))


@needs_data
class WithHubData(unittest.TestCase):
    def test_selfcheck_links_every_hub_dong(self):
        self.assertEqual(engine.selfcheck(), 0)

    def test_compare_card_has_reference_row_and_coverage(self):
        card = engine.ask("한림읍과 노형동 약국 비교")
        self.assertEqual(card["kind"], "answer")
        self.assertEqual([r[0] for r in card["table"]["rows"]], ["한림읍", "노형동", "제주 전체(참고)"])
        self.assertTrue(any("수집" in c for c in card["coverage"]))
        self.assertTrue(any("최소치" in c for c in card["cautions"]))

    def test_card_names_the_unlinked_dongs(self):
        card = engine.ask("병원이 가장 적은 지역은?")
        self.assertTrue(any("연결하지 못한 시설의 주소 동 이름" in c for c in card["cautions"]))

    def test_unit_check_uses_local_population_not_total(self):
        card = engine.ask("유동인구 거주인구 값이 왜 이렇게 커?")
        self.assertIn(f"{engine.REG_LOCAL:,}", card["summary"])
        self.assertIn("확정 아님", card["summary"])

    def test_rain_card_separates_weekend_effect(self):
        card = engine.ask("비 오는 날 방문 인구는?")
        self.assertTrue(any("주말" in c and "평일만 비교" in c for c in card["cautions"]))
        self.assertTrue(any("제외" in r[-1] for r in card["table"]["rows"]))

    def test_weekday_card_shows_sample_sizes_and_chart(self):
        card = engine.ask("한림읍은 무슨 요일에 사람이 많아?")
        self.assertEqual(card["kind"], "answer")
        self.assertEqual(len(card["table"]["rows"]), 7)
        self.assertEqual(card["chart"]["labels"], list("월화수목금토일"))
        self.assertTrue(any("표본이 작습니다" in c for c in card["cautions"]))

    def test_describe_card_lists_five_sources(self):
        card = engine.ask("어떤 데이터를 쓰고 있어?")
        self.assertEqual(len(card["table"]["rows"]), 5)
        self.assertTrue(any("법무부" in r[1] for r in card["table"]["rows"]))

    def test_rank_card_has_chart(self):
        card = engine.ask("병원이 가장 적은 지역은?")
        self.assertEqual(len(card["chart"]["labels"]), 7)
        self.assertGreater(card["chart"]["max"], max(card["chart"]["values"]))   # 막대 기준은 전체 지역의 최댓값

    def test_cards_never_contain_business_names(self):
        _, rows = engine.load("pharmacy")
        names = {r["companyName"] for r in rows if r.get("companyName") and len(r["companyName"]) >= 4}
        text = " ".join(engine.render_text(engine.ask(q)) for q in ("한림읍과 노형동 약국 비교", "병원이 가장 적은 지역은?"))
        self.assertFalse([n for n in names if n in text], "개별 업체 이름이 답에 나오면 안 된다")

    def test_foreigner_card_matches_official_total(self):
        try:
            card = engine.ask("제주 외국인 수가 왜 여러 개야?")
        except Exception as e:   # openpyxl 없음 등
            self.skipTest(str(e))
        if card["kind"] == "help":
            self.skipTest(card["summary"])
        self.assertEqual(card["table"]["rows"][0][0], "28,999명")

    def test_rural_villages_and_festivals_loaded(self):
        villages = engine.load_rural_villages()
        festivals = engine.load_festivals()
        self.assertEqual(len(villages), 34)
        self.assertEqual(len(festivals), 50)
        for v in villages:
            self.assertNotIn("대표자명", v)
            self.assertNotIn("대표전화번호", v)

    def test_judge_tourism_supply_cards(self):
        ok_card = engine.ask("성산읍 봄 민박 6명 공급 판정")
        self.assertEqual(ok_card["kind"], "answer")
        self.assertIn("[성립]", ok_card["summary"])
        self.assertTrue(any("예약 확정" in c for c in ok_card["cautions"]))
        self.assertTrue(any("조위" in c for c in ok_card["cautions"]))
        self.assertTrue(any("법률 자문" in c for c in ok_card["cautions"]))
        for tag in ("T1", "T2", "T3", "T4", "T5", "T6", "T7"):
            self.assertTrue(any(tag in s for s in ok_card["steps"]), f"missing {tag}")
        cond_card = engine.ask("한경면 여름 체험 8명 공급 판정")
        self.assertIn("한경면", cond_card["summary"])
        self.assertEqual(len(cond_card["chart"]["labels"]), 4)
        small_card = engine.ask("추자면 겨울 체험 15명 공급 판정")
        self.assertIn("[조건부 주의]", small_card["summary"])

    def test_supply_saturation_and_bus_access(self):
        sat_card = engine.ask("한림읍 봄 민박 25명 공급 판정")
        self.assertIn("[공급 과밀·전환 권고]", sat_card["summary"])
        chuja_card = engine.ask("추자면 겨울 체험 15명 공급 판정")
        self.assertIn("도선", str(chuja_card["table"]))

    def test_ext_supply_six_datasets_no_pii(self):
        ext = engine.load_ext_supply()
        self.assertEqual(ext["lodging_total"], 2092)
        self.assertGreaterEqual(ext["lodging_mapped"], 2000)
        self.assertEqual(ext["camping_v_total"], 33)
        self.assertEqual(ext["camping_std_total"], 43)
        self.assertEqual(ext["local_food_total"], 62)
        self.assertEqual(ext["markets_total"], 23)
        self.assertEqual(ext["museums_total"], 76)
        self.assertEqual(ext["tspots_total"], 17)
        import json
        for fn in ("jeju_village_lodging.json", "jeju_camping.json", "jeju_local_food.json"):
            obj = json.loads((engine.EXT_DIR / fn).read_text(encoding="utf-8"))
            recs_str = json.dumps(obj.get("records") or obj.get("village_camping") or [], ensure_ascii=False)
            self.assertNotIn("전화번호", recs_str)
            self.assertNotIn("064-", recs_str)

    def test_find_viable_experiences_tourist_view(self):
        card = engine.ask("비 오는 여름 뚜벅이 관광객 체험 성립 동네 추천")
        self.assertEqual(card["kind"], "answer")
        self.assertEqual(card["route"]["tool"], "find_viable_experiences")
        self.assertEqual(len(card["table"]["rows"]), 6)
        units_returned = [r[1] for r in card["table"]["rows"]]
        self.assertNotIn("추자면", units_returned)
        self.assertNotIn("우도면", units_returned)
        self.assertTrue(any("일정" in c for c in card["cautions"]))

    def test_compare_supply_regions_card(self):
        card = engine.ask("한경면 구좌읍 추자면 공급 여건 비교")
        self.assertEqual(card["kind"], "answer")
        self.assertEqual(card["route"]["tool"], "compare_supply_regions")
        self.assertEqual(len(card["table"]["rows"]), 3)
        self.assertEqual(len(card["chart"]["labels"]), 3)

    def test_seasonal_and_bus_snapshots_loaded(self):
        spop = engine.seasonal_pop_by_unit()
        sw = engine.seasonal_weather()
        bus = engine.bus_stops_by_unit()
        self.assertIsNotNone(spop)
        self.assertEqual(spop["rows"], 57790)
        self.assertEqual(spop["cycles"], 3)
        self.assertIsNotNone(sw)
        self.assertEqual(sw["years"], 3)
        self.assertGreaterEqual(sw["rows"], 5500)
        self.assertIsNotNone(bus)
        self.assertEqual(bus["total"], 4352)

    def test_clean_plan_validates_new_tools(self):
        p1 = engine.clean_plan({"tool": "find_viable_experiences", "args": {"season": "겨울", "rainy": True, "transit_only": True}})
        self.assertEqual(p1["args"]["season"], "겨울")
        self.assertTrue(p1["args"]["rainy"])
        p2 = engine.clean_plan({"tool": "compare_supply_regions", "args": {"units": ["한경", "추자"], "category": "캠핑", "season": "가을"}})
        self.assertEqual(p2["args"]["units"], ["한경면", "추자면"])
        self.assertEqual(p2["args"]["category"], "캠핑")
        p3 = engine.clean_plan({"tool": "judge_tourism_supply", "args": {"unit": "성산", "category": "민박", "capacity": 6, "season": "봄"}})
        self.assertEqual(p3["args"], {"unit": "성산읍", "category": "민박", "capacity": 6, "season": "봄"})

    def test_auto_trust_audit_embedded_in_supply(self):
        card = engine.ask("구좌읍 가을 캠핑 20명 공급 판정")
        self.assertIn("17.7배", card["summary"])
        self.assertTrue(any("T7" in r[0] for r in card["table"]["rows"]))
        self.assertIn("10%", str(card["table"]))

    def test_supply_all_categories_render(self):
        for cat in ("체험", "민박", "식사", "캠핑"):
            card = engine.tool_judge_tourism_supply("한경면", cat, 6)
            self.assertEqual(card["kind"], "answer")
            self.assertIn(engine.SUPPLY_RULES[cat]["law"], str(card["table"]))

    def test_judge_consumption_landing_card(self):
        top_card = engine.ask("어디에 소비 정착 인프라가 부족해?")
        self.assertEqual(top_card["kind"], "answer")
        self.assertEqual(len(top_card["table"]["rows"]), 7)
        self.assertEqual(len(top_card["chart"]["labels"]), 7)
        self.assertTrue(any("카드·POS" in c for c in top_card["cautions"]))
        unit_card = engine.ask("한림읍 소비 정착 판정")
        self.assertIn("한림읍", unit_card["summary"])
        self.assertGreaterEqual(len(unit_card["table"]["rows"]), 2)

    def test_explore_villages_ax_gap(self):
        card = engine.ask("체험마을 34곳 현황과 AX 공백")
        self.assertEqual(card["kind"], "answer")
        self.assertIn("33/34곳", card["summary"])
        self.assertIn("27/34곳", card["summary"])
        self.assertTrue(any("강정어촌체험휴양마을" in c for c in card["cautions"]))

    def test_festival_unit_and_describe_external(self):
        festivals = engine.load_festivals()
        mapped = sum(1 for r in festivals if engine.festival_unit(r))
        self.assertEqual(mapped, 27)
        desc = engine.ask("어떤 데이터를 쓰고 있어?")
        self.assertIn("농어촌체험휴양마을 34곳", desc["summary"])
        self.assertIn("문화축제 50건", desc["summary"])
        self.assertIn("22종", desc["summary"])

    def test_bus_riders_seasons_snapshot_and_anomaly(self):
        br = engine.bus_riders_by_unit()
        self.assertIsNotNone(br)
        self.assertEqual(br["rows"], 26959)
        self.assertEqual(br["anomaly_2026_07"], 1143)
        self.assertGreater(br["mapped_ratio"], 0.70)
        self.assertGreater(br["units"]["성산읍"]["avg"], 1000)
        self.assertEqual(br["units"]["추자면"]["avg"], 0)

    def test_new_external_six_datasets_no_pii(self):
        ext = engine.load_ext_supply()
        self.assertEqual(ext["parking_total"], 1657)
        self.assertEqual(ext["toilets_total"], 611)
        self.assertEqual(ext["wifi_total"], 500)
        self.assertEqual(ext["all_spots_total"], 1046)
        self.assertEqual(ext["beaches_total"], 12)
        self.assertEqual(ext["safe_minbak_total"], 67)
        import json, re
        pii = re.compile(r"01[016789]-\d{3,4}-\d{4}|064-\d{3,4}-\d{4}|\b[\w.+-]+@[\w-]+\.[\w.-]+\b|\d{6}-[1-4]\d{6}")
        for fn in ("jeju_parking.json", "jeju_toilets.json", "jeju_wifi.json", "jeju_all_spots.json", "jeju_beaches.json", "jeju_safe_minbak.json"):
            obj = json.loads((engine.EXT_DIR / fn).read_text(encoding="utf-8"))
            recs_str = json.dumps(obj.get("records") or [], ensure_ascii=False)
            self.assertFalse(pii.findall(recs_str), f"PII in {fn}")
            self.assertNotIn("지정번호", recs_str)
            self.assertNotIn("민박명", recs_str)

    def test_supply_judge_includes_infra_and_riders(self):
        c1 = engine.ask("성산읍 봄 민박 6명 공급 판정")
        txt1 = str(c1["table"])
        self.assertIn("주차장", txt1)
        self.assertIn("613 실측", txt1)
        self.assertIn("1,143", txt1)
        c2 = engine.ask("애월읍 여름 체험 8명 공급 판정")
        self.assertIn("해수욕장", str(c2["table"]))

    def test_tourist_view_foreign_wifi_and_summer_beach(self):
        card = engine.ask("여름 외국인 뚜벅이 관광객 체험 성립 동네 추천")
        self.assertEqual(card["kind"], "answer")
        self.assertEqual(card["route"]["tool"], "find_viable_experiences")
        self.assertEqual(len(card["table"]["rows"]), 6)
        self.assertIn("Wi-Fi", card["summary"] + str(card["table"]))

    def test_three_year_seasonality_consistency_and_exclusion(self):
        spop = engine.seasonal_pop_by_unit()
        self.assertEqual(spop["cycle_order"], ["2023-24", "2024-25", "2025-26"])
        for u in ("성산읍", "추자면", "구좌읍"):
            self.assertEqual(sorted(spop["units"][u]["by_cycle"]), ["2023-24", "2024-25", "2025-26"])
            hits, tot = spop["units"][u]["peak_consistency"]
            self.assertEqual(tot, 3)
            self.assertGreaterEqual(hits, 2)
        c1 = engine.ask("성산읍 봄 민박 6명 공급 판정")
        txt1 = str(c1["table"])
        self.assertIn("3개년(23-24→24-25→25-26)", txt1)
        self.assertIn("2018~2021년 구조 단절", txt1)


if __name__ == "__main__":
    unittest.main()
