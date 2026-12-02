"""visible_browse.py 1.4.0 시험 — 실제 브라우저 없이 가짜 페이지·가짜 Chrome으로 흐름과 종료 코드를 검증한다.
실행: PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests   (playwright가 설치된 파이썬)
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import evidence as ev  # noqa: E402
import visible_browse as vb  # noqa: E402
from playwright.sync_api import Error as PlaywrightError  # noqa: E402
from playwright.sync_api import TimeoutError as PlaywrightTimeout  # noqa: E402

TODAY = date(2026, 11, 30)  # 월요일


def data(text="본문 " * 60, title="코스피 반도체 섹터", meta="", heads=("헤딩",), tables=(), container="div#a", basis="link_ratio_score"):
    return {"title": title, "meta": meta, "heads": list(heads), "tables": list(tables), "container": container,
            "container_basis": basis, "table_count": len(tables), "text": text, "final_url": "https://x.example/a"}


def info(**kw):
    base = {"requested_url": "https://x.example/a", "final_url": "https://x.example/a", "accessed_at": "2026-11-30T20:28:41+09:00",
            "nav_error": None, "host_blocked": False, "bot_phrase": "", "gate_failed": False, "gate_phrase": False,
            "load_timeout": False, "detail": None, "data": data()}
    base.update(kw)
    return base


QC = {"terms": ["코스피", "반도체", "섹터"], "executed": "2026년 11월 30일 코스피 반도체 섹터", "query_year": None,
      "system_year": 2026, "target": date(2026, 11, 30)}


def src(**kw):
    return vb.build_source("S1", 1, None, info(**kw), QC, 50000)


# ------------------------------------------------------------------ 날짜·검색어 준비


class WeekRange(unittest.TestCase):
    def test_monday_is_that_day_only(self):
        self.assertEqual(vb.week_range(date(2026, 11, 30)), (date(2026, 11, 30), date(2026, 11, 30)))

    def test_wednesday_is_monday_to_today(self):
        self.assertEqual(vb.week_range(date(2026, 12, 2)), (date(2026, 11, 30), date(2026, 12, 2)))

    def test_weekend_uses_just_ended_week(self):
        self.assertEqual(vb.week_range(date(2026, 12, 5)), (date(2026, 11, 30), date(2026, 12, 4)))

    def test_normalize_relative_keeps_other_words(self):
        self.assertEqual(vb.normalize_relative("이번 주 코스피", date(2026, 12, 2)), "2026년 11월 30일 ~ 12월 2일 코스피")
        self.assertEqual(vb.normalize_relative("코스피 동향", TODAY), "코스피 동향")


class PrepareQuery(unittest.TestCase):
    def test_relative_date_is_converted_and_recorded(self):
        q = vb.prepare_query("이번 주 코스피 반도체 섹터", TODAY)
        self.assertEqual(q["user"], "이번 주 코스피 반도체 섹터")
        self.assertEqual(q["executed"], "2026년 11월 30일 코스피 반도체 섹터")
        self.assertEqual(q["conversions"], [{"type": "relative_date", "from": "이번 주", "to": "2026년 11월 30일", "basis": "system_date",
                                             "system_date": "2026-11-30", "weekday": "월요일"}])
        self.assertEqual(q["terms"], ["코스피", "반도체", "섹터"])

    def test_year_is_prefixed_and_recorded_when_missing(self):
        q = vb.prepare_query("코스피 반도체", TODAY)
        self.assertEqual(q["executed"], "2026년 코스피 반도체")
        self.assertEqual(q["conversions"], [{"type": "year_prefix", "to": "2026년", "basis": "system_year"}])

    def test_explicit_year_and_dates_are_left_alone(self):
        q = vb.prepare_query("2025년 3월 4일 코스피", TODAY)
        self.assertEqual((q["executed"], q["conversions"]), ("2025년 3월 4일 코스피", []))

    def test_query_year_is_only_the_users_own_year(self):
        self.assertIsNone(vb.query_context(vb.prepare_query("이번 주 코스피", TODAY), TODAY)["query_year"])
        self.assertEqual(vb.query_context(vb.prepare_query("2025년 3월 4일 코스피", TODAY), TODAY)["query_year"], 2025)

    def test_target_is_read_from_the_executed_query(self):
        qc = vb.query_context(vb.prepare_query("이번 주 코스피", date(2026, 12, 2)), date(2026, 12, 2))
        self.assertEqual(qc["target"], (date(2026, 11, 30), date(2026, 12, 2)))

    def test_forbidden_words_in_query_are_not_rewritten(self):
        q = vb.prepare_query("전망 실제 결론 코스피", TODAY)
        self.assertEqual(q["executed"], "2026년 전망 실제 결론 코스피")


class RegionEvidence(unittest.TestCase):
    def test_region_line_and_difference(self):
        d = data(text="날씨\n서울특별시 동작구 신대방제2동\n맑음")
        r = vb.region_evidence(d, "대구 날씨")
        self.assertEqual((r["selected_region"], r["query_region"], r["line"], r["differs"]), ("서울특별시 동작구 신대방제2동", "대구", 2, True))
        self.assertFalse(vb.region_evidence(d, "서울 날씨")["differs"])

    def test_no_region_line_is_none(self):
        self.assertIsNone(vb.region_evidence(data(), "서울 날씨"))


# ------------------------------------------------------------------ 상태·경고(O01~O13)


class BuildSourceStatuses(unittest.TestCase):
    def test_o01_bot_phrase_with_gate_and_short_body(self):
        s = src(bot_phrase="just a moment", gate_phrase=True, data=data(text="x" * 30))
        self.assertEqual((s["status"], s["failure"]["code"]), ("failed", "bot_block"))
        self.assertIn("just a moment", s["failure"]["detail"])

    def test_o02_bot_title_with_empty_body(self):
        s = src(bot_phrase="just a moment", data=data(text="", title="Just a moment..."))
        self.assertEqual(s["failure"]["code"], "bot_block")

    def test_o03_navigation_error(self):
        s = src(nav_error="net::ERR_X", detail="오류 net::ERR_X", data=None)
        self.assertEqual((s["failure"]["code"], s["failure"]["detail"]), ("access_error", "오류 net::ERR_X"))
        self.assertEqual(s["body"]["original_chars"], 0)

    def test_o04_search_engine_host(self):
        s = src(host_blocked=True, detail="검색 엔진 주소로 이동됨(www.google.com)", data=None)
        self.assertEqual(s["failure"]["code"], "access_error")

    def test_o05_gate_skipped_is_login_skipped(self):
        s = src(gate_failed=True, detail="로그인/구독 필요('로그인이 필요' 문구) - 사용자가 로그인 안 함", data=data(text="로그인이 필요합니다"))
        self.assertEqual(s["failure"]["code"], "login_skipped")
        self.assertEqual(s["warnings"], [])

    def test_o07_empty_body(self):
        s = src(data=data(text=""))
        self.assertEqual((s["failure"]["code"], s["failure"]["detail"]), ("empty_body", "추출 본문 0자"))

    def test_o08_o10_partial_reasons(self):
        self.assertEqual(src(gate_phrase=True, data=data(text="가" * 2000))["partial_reasons"], ["gate_phrase"])
        self.assertEqual(src(load_timeout=True)["partial_reasons"], ["load_timeout"])
        s = src(gate_phrase=True, load_timeout=True, data=data(text="가" * 2000))
        self.assertEqual((s["status"], s["partial_reasons"]), ("partial", ["gate_phrase", "load_timeout"]))

    def test_o11_short_body_is_success_with_warning(self):
        s = src(data=data(text="코스피 반도체 섹터 " * 10))
        self.assertEqual(s["status"], "success")
        self.assertIn("W-SHORT", [w["code"] for w in s["warnings"]])

    def test_o12_truncated_body_is_still_success(self):
        s = vb.build_source("S1", 1, None, info(data=data(text="코스피 반도체 섹터 " * 9000)), QC, 50000)
        self.assertEqual(s["status"], "success")
        self.assertEqual((s["body"]["truncated"], s["body"]["saved_chars"], len(s["body"]["text"])), (True, 50000, 50000))
        self.assertGreater(s["body"]["original_chars"], 50000)

    def test_o13_captcha_phrase_on_visited_site_is_bot_block(self):
        s = src(bot_phrase="captcha", data=data(text="captcha", title="Security check"))
        self.assertEqual(s["failure"]["code"], "bot_block")

    def test_warnings_never_change_status_or_drop_the_page(self):
        s = src(data=data(text="날씨 이야기 " * 40, title="다른 주제", heads=()), final_url="https://x.example/2023/10/17/a")
        codes = [w["code"] for w in s["warnings"]]
        self.assertEqual(s["status"], "success")
        self.assertIn("W-TOPIC", codes)
        self.assertIn("W-DATE-CANDIDATE", codes)
        self.assertEqual(s["query_term_counts"], {"코스피": 0, "반도체": 0, "섹터": 0})

    def test_failed_pages_still_record_term_counts_without_warnings(self):
        s = src(bot_phrase="captcha", data=data(text="captcha", title="Security"))
        self.assertEqual(s["warnings"], [])
        self.assertEqual(set(s["query_term_counts"]), {"코스피", "반도체", "섹터"})

    def test_extraction_record_and_tables(self):
        s = src(data=data(tables=[["a | b", "c | d", "e | f"]]))
        x = s["extraction"]
        self.assertEqual((x["schema_version"], x["container"], x["container_basis"], x["table_count"]), ("1", "div#a", "link_ratio_score", 1))
        self.assertEqual(s["tables"], [["a | b", "c | d", "e | f"]])

    def test_date_candidates_are_recorded_not_confirmed(self):
        s = src(data=data(text="2026.11.30. 오전 8:21\n" + "코스피 반도체 섹터 " * 30))
        self.assertEqual(s["published_candidates"][0]["normalized_candidate"], "2026-11-30T08:21")
        self.assertNotIn("posted_at", s)
        self.assertNotIn("date", s)


# ------------------------------------------------------------------ 방문 순서·--visit


class CollectSources(unittest.TestCase):
    def run_collect(self, infos, visit, n_targets):
        targets = [{"rank": i, "title": f"T{i}", "url": f"https://x.example/{i}"} for i in range(1, n_targets + 1)]
        seen = []

        def fake_visit(page, human, url, scrolls, login_wait):
            seen.append(url)
            return infos[len(seen) - 1]

        page = mock.Mock()
        with mock.patch.object(vb, "visit_page", fake_visit), mock.patch.object(vb, "focus_window"), contextlib.redirect_stdout(io.StringIO()):
            out = vb.collect_sources(page, None, targets, visit, 3, QC, 0, 50000)
        return out, seen

    def test_t34_google_order_is_visit_order(self):
        out, seen = self.run_collect([info(), info(), info(), info()], 3, 6)
        self.assertEqual(seen, [f"https://x.example/{i}" for i in (1, 2, 3)])
        self.assertEqual([s["rank"] for s in out], [1, 2, 3])
        self.assertEqual([s["id"] for s in out], ["S1", "S2", "S3"])

    def test_t35_visit_counts_successes_and_records_failures(self):
        fail = info(bot_phrase="captcha", data=data(text="captcha"))
        out, seen = self.run_collect([fail, info(), fail, info(), info()], 2, 8)
        self.assertEqual(len(seen), 4)  # 실패 2건 + 성공 2건에서 멈춤
        self.assertEqual([s["status"] for s in out], ["failed", "success", "failed", "success"])
        self.assertEqual([s["rank"] for s in out], [1, 2, 3, 4])

    def test_warning_pages_count_as_success(self):
        out, seen = self.run_collect([info(data=data(text="날씨 " * 20)), info(), info()], 2, 5)
        self.assertEqual(len(seen), 2)
        self.assertIn("W-SHORT", [w["code"] for w in out[0]["warnings"]])

    def test_partial_counts_as_collected(self):
        out, seen = self.run_collect([info(load_timeout=True), info(), info()], 2, 5)
        self.assertEqual((len(seen), out[0]["status"]), (2, "partial"))

    def test_fewer_targets_than_visit(self):
        out, seen = self.run_collect([info()], 5, 1)
        self.assertEqual(len(out), 1)

    def test_retired_ranking_and_exclusion_code_is_gone(self):
        for name in ("rank_results", "topic_check", "date_check", "timing_check", "posted_at", "location_check", "write_report",
                     "visit_sites", "LAST_SKIPPED", "NEG_WORDS", "MENU_WORDS", "is_domestic_market_query"):
            self.assertFalse(hasattr(vb, name), name)

    def test_extract_js_has_no_4000_char_truncation(self):
        self.assertNotIn("slice(0, 4000)", vb.EXTRACT_JS)
        for key in ("container_basis", "article_selector", "link_ratio_score", "body_fallback", "table_count"):
            self.assertIn(key, vb.EXTRACT_JS)


# ------------------------------------------------------------------ 검색 단계(R1~R4)


class FakeHuman:
    def click_locator(self, box):
        pass

    def type_text(self, t):
        self.typed = t

    def move_to(self, x, y):
        pass

    def scroll(self, n):
        pass


class FakePage:
    def __init__(self, body="", wait="ok", rows=None, url="https://www.google.com/search?q=x"):
        self.body, self.wait, self.rows, self.url = body, wait, rows or [], url
        self.keyboard = mock.Mock()
        self.mouse = mock.Mock()

    def goto(self, *a, **k):
        pass

    def inner_text(self, sel, timeout=0):
        return self.body

    def locator(self, sel):
        return mock.Mock()

    def wait_for_selector(self, *a, **k):
        if self.wait == "timeout":
            raise PlaywrightTimeout("t")

    def eval_on_selector_all(self, *a, **k):
        return self.rows


def google_rows(n, dup=False):
    rows = [{"title": f"결과{i}", "url": f"https://x.example/{i}", "display": f"d{i}"} for i in range(1, n + 1)]
    if dup:
        rows.insert(1, dict(rows[0]))
    return rows


@contextlib.contextmanager
def quiet_env():
    with mock.patch.object(vb, "focus_window"), mock.patch.object(vb, "inject_cursor"), mock.patch.object(vb.time, "sleep"), \
            contextlib.redirect_stdout(io.StringIO()):
        yield


class SearchGoogle(unittest.TestCase):
    def search(self, page, limit=10):
        with quiet_env():
            return vb.search_google(page, FakeHuman(), "2026년 코스피", 2, limit)

    def test_ok_keeps_google_order_and_dedupes(self):
        r = self.search(FakePage(rows=google_rows(5, dup=True)), limit=4)
        self.assertEqual(r["status"], "ok")
        self.assertEqual([(x["rank"], x["title"]) for x in r["results"]], [(1, "결과1"), (2, "결과2"), (3, "결과3"), (4, "결과4")])

    def test_captcha_before_search_box(self):
        self.assertEqual(self.search(FakePage(body="unusual traffic from your network"))["status"], "captcha")

    def test_captcha_after_wait_timeout(self):
        p = FakePage(body="", wait="timeout", url="https://www.google.com/sorry/index?recaptcha=1")
        self.assertEqual(self.search(p)["status"], "captcha")

    def test_normal_zero_results_is_not_a_failure(self):
        r = self.search(FakePage(body="‘x’와(과) 일치하는 검색결과가 없습니다.", wait="timeout"))
        self.assertEqual((r["status"], r["results"], r["zero_phrase"]), ("zero", [], "일치하는 검색결과가 없습니다"))

    def test_zero_phrase_with_empty_result_rows(self):
        r = self.search(FakePage(body="Your search did not match any documents.", rows=[]))
        self.assertEqual(r["status"], "zero")

    def test_t51_no_phrase_and_no_results_is_access_failure(self):
        self.assertEqual(self.search(FakePage(body="뭔가 다른 화면", wait="timeout"))["status"], "fail")
        self.assertEqual(self.search(FakePage(body="뭔가 다른 화면", rows=[]))["status"], "fail")

    def test_playwright_error_becomes_fail(self):
        p = FakePage()
        p.goto = mock.Mock(side_effect=PlaywrightError("net::ERR_INTERNET_DISCONNECTED"))
        self.assertEqual(self.search(p)["status"], "fail")


# ------------------------------------------------------------------ run·종료 코드·파일


class FakePlaywright:
    def __enter__(self):
        return mock.Mock()

    def __exit__(self, *a):
        return False


class RunFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._old = vb.OUT_DIR
        vb.OUT_DIR = self.tmp
        self.patches = [mock.patch.object(vb, "sync_playwright", lambda: FakePlaywright()),
                        mock.patch.object(vb, "open_session", lambda p: (None, None, mock.Mock())),
                        mock.patch.object(vb, "Human", lambda page: FakeHuman()),
                        mock.patch.object(vb, "focus_window")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        vb.OUT_DIR = self._old

    def run_with(self, found, sources=(), **kw):
        with mock.patch.object(vb, "search_google", lambda *a, **k: found), \
                mock.patch.object(vb, "collect_sources", lambda *a, **k: list(sources)), contextlib.redirect_stdout(io.StringIO()):
            return vb.run("이번 주 코스피 반도체 섹터", 2, 10, 3, 3, 0, **kw)

    def results(self, n):
        return [{"rank": i, "title": f"결과{i}", "display": f"d{i}", "url": f"https://x.example/{i}"} for i in range(1, n + 1)]

    def test_t53_captcha_exit_2_no_files_and_abort_block(self):
        r = self.run_with({"status": "captcha"})
        self.assertEqual(r["code"], 2)
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertTrue(r["block"].startswith(ev.ABORT_HEADER))
        self.assertNotIn(ev.REPORT_HEADER, r["block"])
        self.assertNotIn("저장 경로", r["block"])

    def test_t51_search_page_failure_exit_1_no_files(self):
        r = self.run_with({"status": "fail", "detail": "검색 결과 영역을 찾지 못했습니다."})
        self.assertEqual(r["code"], 1)
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertIn("검색 페이지 접근 실패", r["block"])

    def test_t50_zero_results_saved_exit_0(self):
        r = self.run_with({"status": "zero", "results": [], "zero_phrase": "일치하는 검색결과가 없습니다"})
        self.assertEqual(r["code"], 0)
        js = json.loads(r["json"].read_text(encoding="utf-8"))
        self.assertEqual((js["counts"]["results"], js["counts"]["attempted"]), (0, 0))
        self.assertEqual(js["search"]["zero_results_evidence"], "일치하는 검색결과가 없습니다")
        self.assertIn("검색 결과 0건 증거", r["md"].read_text(encoding="utf-8"))

    def test_normal_run_saves_md_json_and_block(self):
        srcs = [vb.build_source("S1", 1, None, info(), QC, 50000), vb.build_source("S2", 2, None, info(bot_phrase="captcha", data=data(text="captcha")), QC, 50000)]
        r = self.run_with({"status": "ok", "results": self.results(5)}, srcs)
        self.assertEqual(r["code"], 0)
        js = json.loads(r["json"].read_text(encoding="utf-8"))
        self.assertEqual((js["tool"]["version"], js["mode"], js["settings"]["max_chars"]), ("1.4.0", "search", 50000))
        self.assertEqual((js["counts"]["success"], js["counts"]["failed"], js["counts"]["not_visited"]), (1, 1, 3))
        self.assertEqual(js["query"]["user"], "이번 주 코스피 반도체 섹터")
        self.assertTrue(r["md"].name.endswith(".md") and "_화면검색_" in r["md"].name)
        self.assertIn("수집 실패: [S2] bot_block", r["block"])
        self.assertEqual(js["final_report"], r["block"])

    def test_t54_no_json_creates_only_md(self):
        r = self.run_with({"status": "ok", "results": self.results(2)}, [vb.build_source("S1", 1, None, info(), QC, 50000)], no_json=True)
        self.assertIsNone(r["json"])
        self.assertEqual([p.suffix for p in self.tmp.iterdir()], [".md"])
        self.assertIn("--no-json", r["block"])

    def test_visit_zero_lists_only(self):
        with mock.patch.object(vb, "search_google", lambda *a, **k: {"status": "ok", "results": self.results(3)}), \
                mock.patch.object(vb, "collect_sources", side_effect=AssertionError("방문하면 안 됨")), contextlib.redirect_stdout(io.StringIO()):
            r = vb.run("코스피", 2, 10, 0, 3, 0)
        self.assertEqual(r["code"], 0)
        js = json.loads(r["json"].read_text(encoding="utf-8"))
        self.assertEqual((js["counts"]["attempted"], js["counts"]["not_visited"]), (0, 3))


class RunUrls(unittest.TestCase):
    def test_t38_urls_mode_same_schema_and_saved_even_when_all_fail(self):
        tmp = Path(tempfile.mkdtemp())
        infos = iter([info(nav_error="net::ERR_X", detail="오류 net::ERR_X", data=None),
                      info(bot_phrase="captcha", data=data(text="captcha"))])
        old = vb.OUT_DIR
        vb.OUT_DIR = tmp
        try:
            with mock.patch.object(vb, "sync_playwright", lambda: FakePlaywright()), \
                    mock.patch.object(vb, "open_session", lambda p: (None, None, mock.Mock())), \
                    mock.patch.object(vb, "Human", lambda page: FakeHuman()), mock.patch.object(vb, "focus_window"), \
                    mock.patch.object(vb, "visit_page", lambda *a, **k: next(infos)), contextlib.redirect_stdout(io.StringIO()):
                r = vb.run_urls(["https://a.example", "https://b.example"], "직접방문", 3, 0)
        finally:
            vb.OUT_DIR = old
        self.assertEqual(r["code"], 0)
        js = json.loads(r["json"].read_text(encoding="utf-8"))
        self.assertEqual((js["mode"], js["counts"]["success"], js["counts"]["failed"], js["counts"]["not_visited"]), ("urls", 0, 2, 0))
        self.assertEqual([s["input_index"] for s in js["sources"]], [1, 2])
        self.assertTrue(all(s["rank"] is None for s in js["sources"]))
        self.assertRegex(r["md"].name, r"^\d{8}_직접방문\.md$")

    def test_visit_urls_wrapper_has_no_report_code_of_its_own(self):
        text = (ROOT / "scripts" / "visit_urls.py").read_text(encoding="utf-8")
        self.assertNotIn("write_text", text)
        self.assertNotIn("```", text)
        self.assertIn("run_urls", text)


class MainExitCodes(unittest.TestCase):
    def call(self, run_side, restart=None):
        out = io.StringIO()
        with mock.patch.object(vb, "run", side_effect=run_side), mock.patch.object(vb, "hard_restart_chrome", restart or mock.Mock()), \
                contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as cm:
                vb.main(["코스피", "--visit", "1"])
        return cm.exception.code, out.getvalue()

    def test_codes_follow_the_result(self):
        for code in (0, 2):
            got, text = self.call([{"code": code, "block": f"BLOCK{code}"}])
            self.assertEqual(got, code)
            self.assertIn(f"BLOCK{code}", text)

    def test_t52_chrome_failure_after_retry_exits_1(self):
        got, text = self.call([PlaywrightError("dead"), PlaywrightError("dead again")])
        self.assertEqual(got, 1)
        self.assertIn("증거 파일을 만들지 않았습니다", text)

    def test_single_retry_can_recover(self):
        got, text = self.call([PlaywrightError("dead"), {"code": 0, "block": "OK"}])
        self.assertEqual((got, "OK" in text), (0, True))

    def test_cli_options_exist_with_defaults(self):
        a = vb.build_parser().parse_args(["코스피"])
        self.assertEqual((a.max_chars, a.no_json, a.visit, a.limit, a.page_scrolls), (50000, False, 3, 10, 4))
        b = vb.build_parser().parse_args(["코스피", "--max-chars", "0", "--no-json"])
        self.assertEqual((b.max_chars, b.no_json), (0, True))


# ------------------------------------------------------------------ CLI 값 검사·중복 저장


class CliValidation(unittest.TestCase):
    BAD = (["--max-chars", "-1"], ["--visit", "-1"], ["--limit", "0"], ["--limit", "-2"], ["--scrolls", "-1"],
           ["--page-scrolls", "-1"], ["--login-wait", "-1"], ["--visit", "abc"], ["--max-chars", "1.5"])

    def guarded(self, fn, argv):
        err = io.StringIO()
        with mock.patch.object(vb, "run", side_effect=AssertionError("run 호출 금지")), \
                mock.patch.object(vb, "run_urls", side_effect=AssertionError("run_urls 호출 금지")), \
                mock.patch.object(vb, "sync_playwright", side_effect=AssertionError("브라우저 금지")), \
                mock.patch.object(vb, "open_session", side_effect=AssertionError("브라우저 금지")), \
                mock.patch.object(vb, "doctor", side_effect=AssertionError("doctor 금지")), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                fn(argv)
        return cm.exception.code, err.getvalue()

    def test_visible_browse_rejects_bad_numbers_before_any_browser_or_file(self):
        tmp = Path(tempfile.mkdtemp()) / "out"
        for extra in self.BAD:
            code, err = self.guarded(vb.main, ["코스피", "--output", str(tmp)] + extra)
            self.assertEqual(code, 2, extra)
            self.assertIn(extra[0], err)
        self.assertFalse(tmp.exists())  # 출력 폴더도 만들지 않음

    def test_visit_urls_rejects_bad_numbers(self):
        import visit_urls
        tmp = Path(tempfile.mkdtemp()) / "out"
        for extra in (["--max-chars", "-1"], ["--page-scrolls", "-1"], ["--login-wait", "-1"], ["--max-chars", "x"]):
            code, err = self.guarded(visit_urls.main, ["https://a.example", "--output", str(tmp)] + extra)
            self.assertEqual(code, 2, extra)
            self.assertIn(extra[0], err)
        self.assertFalse(tmp.exists())

    def test_boundary_values_are_accepted(self):
        a = vb.build_parser().parse_args(["코스피", "--max-chars", "0", "--visit", "0", "--limit", "1", "--scrolls", "0",
                                          "--page-scrolls", "0", "--login-wait", "0"])
        self.assertEqual((a.max_chars, a.visit, a.limit, a.scrolls, a.page_scrolls, a.login_wait), (0, 0, 1, 0, 0, 0))


class RepeatedSave(unittest.TestCase):
    def test_same_query_twice_leaves_both_bundles(self):
        tmp = Path(tempfile.mkdtemp())
        qi = vb.prepare_query("이번 주 코스피 반도체 섹터", TODAY)
        res = [{"rank": 1, "title": "결과1", "display": "d", "url": "https://x.example/1"}]
        srcs = [vb.build_source("S1", 1, None, info(), QC, 50000)]
        args = ("search", qi, None, "2026-11-30T20:00:00+09:00", {"visit": 3, "limit": 10, "page_scrolls": 4, "max_chars": 50000},
                {"engine": "google", "result_count": 1, "zero_results_evidence": None}, res, srcs, False, "20261130_화면검색_x", tmp)
        a = vb.finish_evidence(*args)
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp.iterdir()}
        b = vb.finish_evidence(*args)
        self.assertEqual(len(list(tmp.iterdir())), 4)
        for name, val in before.items():
            self.assertEqual((tmp / name).read_bytes(), val[0])
            self.assertEqual((tmp / name).stat().st_mtime_ns, val[1])
        self.assertNotEqual(a["md"], b["md"])
        self.assertEqual(b["md"].stem, b["json"].stem)


class VersionFile(unittest.TestCase):
    def test_version_constant_matches_version_file(self):
        self.assertEqual((ROOT / "VERSION").read_text(encoding="utf-8").strip(), vb.VERSION)


if __name__ == "__main__":
    unittest.main()
