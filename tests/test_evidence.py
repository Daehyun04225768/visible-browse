"""evidence.py 시험 (브라우저·playwright 불필요).
실행: PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests
"""
import json
import re
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import evidence as ev  # noqa: E402

FORBIDDEN = ("유효 출처", "유효 자료", "요약에 사용 금지", "수치 시점", "장 시작 전", "마감 확정", "결론", "단정", "전망", "실제",
             "기준일 불명")
HOSTILE = ("전망 → 실제 +4.34%", "장 시작 전 게시", "결론", "유효 출처", "요약에 사용 금지", "수치 시점", "마감 확정치", "단정")

EXTRACTION = {"schema_version": "1", "method": "container innerText", "container": "div#article", "container_basis": "link_ratio_score",
              "normalization": ["whitespace_collapsed", "lines_under_2_chars_dropped", "duplicate_lines_removed", "noise_selectors_removed"],
              "tables_extracted_separately": True, "table_count": 0, "table_caps": {"max_tables": 3, "max_rows": 15}, "headings_cap": 10}


def make(sid, rank, status="success", text="본문 " * 40, title="제목", meta="메타", heads=("헤딩",), url="https://x.example/a",
         partial_reasons=(), failure=None, warnings=(), published=(), dates=(), region=None, terms=None, tables=(), max_chars=50000,
         input_index=None):
    saved, orig, n, trunc = ev.truncate_body(text, max_chars)
    st = {"status": status, "failure": failure, "partial_reasons": list(partial_reasons)}
    return ev.make_source(sid, rank, input_index, url, url, "2026-11-30T20:28:41+09:00", st, "근거" if failure else None, title, meta,
                          list(heads), list(published), list(dates), region, terms if terms is not None else {"코스피": 3},
                          list(warnings), dict(EXTRACTION), {"original_chars": orig, "saved_chars": n, "truncated": trunc, "text": saved},
                          [list(t) for t in tables])


def sample(no_json=False, sources=None, results=None, query="이번 주 코스피 반도체 섹터"):
    srcs = sources if sources is not None else [
        make("S1", 1, terms={"코스피": 12, "반도체": 4, "섹터": 6}),
        make("S2", 2, terms={"코스피": 5, "반도체": 2, "섹터": 1}),
        make("S3", 3, terms={"코스피": 3, "반도체": 5, "섹터": 0},
             warnings=[{"code": "W-DATE-CANDIDATE", "detail": "날짜 후보가 모두 요청 날짜 밖"},
                       {"code": "W-TOPIC", "detail": "제목·메타·헤딩·추출 본문에서 발견되지 않은 문자열: 섹터"}]),
    ]
    res = results if results is not None else [{"rank": i, "title": f"결과{i}", "display": f"d{i}", "url": f"https://x.example/{i}"} for i in range(1, 9)]
    q = {"user": query, "executed": "2026년 11월 30일 코스피 반도체 섹터",
         "conversions": [{"type": "relative_date", "from": "이번 주", "to": "2026년 11월 30일", "basis": "system_date",
                          "system_date": "2026-11-30", "weekday": "월요일"}], "terms": ["코스피", "반도체", "섹터"]}
    e = ev.build_evidence("search", q, None, "2026-11-30T20:28:03+09:00", "2026-11-30T20:29:41+09:00",
                          {"visit": 3, "limit": 10, "page_scrolls": 4, "max_chars": 50000}, {"engine": "google", "result_count": len(res), "zero_results_evidence": None},
                          res, srcs, "1.4.0", "x.md", None if no_json else "x.json")
    return e


def write(e, no_json=False):
    d = Path(tempfile.mkdtemp())
    out = ev.write_files(e, d, "20261130_화면검색_테스트", no_json)
    return d, out


# ------------------------------------------------------------------ 검색어·후보


class QueryTerms(unittest.TestCase):
    def test_terms_exclude_dates_and_fillers(self):
        self.assertEqual(ev.query_terms("2026년 11월 30일 ~ 12월 4일 코스피 반도체 섹터 알려줘"), ["코스피", "반도체", "섹터"])

    def test_counts_are_case_insensitive_and_include_zero(self):
        c = ev.query_term_counts(["코스피", "AI", "섹터"], "코스피 코스피 ai 와 Ai", "")
        self.assertEqual(c, {"코스피": 2, "AI": 2, "섹터": 0})


class DateCandidates(unittest.TestCase):
    def cands(self, body="", title="", url="", meta="", heads=(), qy=2026, sy=2026):
        return ev.extract_date_candidates(title, url, meta, list(heads), body, qy, sy)

    def test_published_candidates_are_all_recorded(self):
        pub, oth = self.cands("2026.11.30. 오전 8:21\n수정 2026-11-30 09:05 정정")
        self.assertEqual([c["normalized_candidate"] for c in pub], ["2026-11-30T08:21", "2026-11-30T09:05"])
        self.assertTrue(all(c["normalization_basis"] == "explicit" for c in pub))

    def test_ampm_noon_midnight_and_24h(self):
        pub, _ = self.cands("2026.11.30. 오후 12:05\n2026.11.30. 오전 12:05\n2026-11-30 08:21")
        self.assertEqual([c["normalized_candidate"] for c in pub], ["2026-11-30T12:05", "2026-11-30T00:05", "2026-11-30T08:21"])

    def test_year_less_is_never_explicit_and_keeps_raw(self):
        _, oth = self.cands("▸ 11/27 전망 상승 → 실제 +4.34%")
        c = oth[0]
        self.assertEqual((c["raw"], c["kind"], c["normalized_candidate"], c["normalization_basis"], c["field"], c["line"]),
                         ("11/27", "month_day", "2026-11-27", "query_year", "body", 1))
        self.assertNotIn("date", c)  # 확정 필드 없음

    def test_basis_is_system_year_without_query_year(self):
        _, oth = self.cands("11/27 마감", qy=None, sy=2026)
        self.assertEqual(oth[0]["normalization_basis"], "system_year")

    def test_ratios_and_units_are_not_dates(self):
        _, oth = self.cands("상승 섹터 11/11개 방향 33/48 미 10년물 4.94%(+8.8bp) 5/10곳")
        self.assertEqual(oth, [])

    def test_title_tag_dotted_korean_and_url(self):
        _, oth = self.cands("11.30(월) 마감 / 11월 27일 종가", title="[1130마감체크] 코스피", url="https://x.example/2026/11/25/a")
        raws = {(c["raw"], c["field"]) for c in oth}
        self.assertIn(("1130", "title"), raws)
        self.assertIn(("11.30", "body"), raws)
        self.assertIn(("11월 27일", "body"), raws)
        self.assertIn(("2026/11/25", "url"), raws)

    def test_position_is_recorded(self):
        _, oth = self.cands("첫 줄\n둘째 줄 11/27")
        self.assertEqual((oth[0]["field"], oth[0]["line"]), ("body", 2))
        self.assertIn("11/27", oth[0]["text"])

    def test_late_datetime_is_not_a_published_candidate(self):
        body = "가" * 900 + "\n2026.11.30. 오전 8:21"
        pub, oth = self.cands(body)
        self.assertEqual(pub, [])
        self.assertEqual(oth[0]["kind"], "datetime")


class DateWarningRule(unittest.TestCase):
    def cand(self, d, basis="explicit"):
        return {"raw": d, "kind": "full_date", "normalized_candidate": d, "normalization_basis": basis, "field": "body", "line": 2, "text": d}

    def test_any_candidate_in_range_means_no_warning(self):
        w = ev.date_candidate_warning([self.cand("2026-11-30"), self.cand("2026-11-27")], date(2026, 11, 30))
        self.assertIsNone(w)

    def test_all_out_of_range_warns(self):
        w = ev.date_candidate_warning([self.cand("2023-10-17")], date(2026, 11, 30))
        self.assertEqual(w["code"], "W-DATE-CANDIDATE")
        self.assertIn("2023-10-17", w["detail"])

    def test_no_candidates_or_no_target_means_no_warning(self):
        self.assertIsNone(ev.date_candidate_warning([], date(2026, 11, 30)))
        self.assertIsNone(ev.date_candidate_warning([self.cand("2023-10-17")], None))

    def test_range_target_and_basis_note(self):
        t = (date(2026, 11, 30), date(2026, 12, 4))
        self.assertIsNone(ev.date_candidate_warning([self.cand("2026-12-02")], t))
        w = ev.date_candidate_warning([self.cand("2026-11-27", "query_year")], t)
        self.assertIn("query_year", w["detail"])


# ------------------------------------------------------------------ 상태 우선순위(O01~O12)


class StatusPriority(unittest.TestCase):
    def st(self, **kw):
        return ev.classify_page(**kw)

    def test_o01_bot_beats_gate_phrase_and_short_body(self):
        r = self.st(bot_phrase="just a moment", gate_failed=True, text_len=30, gate_phrase=True)
        self.assertEqual((r["status"], r["failure"]), ("failed", "bot_block"))

    def test_o02_bot_title_with_empty_body_is_bot_block(self):
        self.assertEqual(self.st(bot_phrase="just a moment", text_len=0)["failure"], "bot_block")

    def test_o03_navigation_error_wins_over_everything(self):
        self.assertEqual(self.st(nav_error="net::ERR_X", bot_phrase="x", gate_failed=True, text_len=0)["failure"], "access_error")

    def test_o04_search_engine_host_is_access_error(self):
        self.assertEqual(self.st(host_blocked=True, text_len=500)["failure"], "access_error")

    def test_o05_gate_skipped_is_login_skipped_not_empty_body(self):
        self.assertEqual(self.st(gate_failed=True, text_len=0)["failure"], "login_skipped")
        self.assertEqual(self.st(gate_failed=True, text_len=40)["failure"], "login_skipped")

    def test_o07_empty_body_without_gate(self):
        self.assertEqual(self.st(text_len=0)["failure"], "empty_body")

    def test_o08_long_body_with_gate_phrase_is_partial(self):
        r = self.st(text_len=2000, gate_phrase=True)
        self.assertEqual((r["status"], r["partial_reasons"]), ("partial", ["gate_phrase"]))

    def test_o09_load_timeout_is_partial(self):
        r = self.st(text_len=2000, load_timeout=True)
        self.assertEqual((r["status"], r["partial_reasons"]), ("partial", ["load_timeout"]))

    def test_o10_both_partial_reasons_in_fixed_order(self):
        r = self.st(text_len=2000, gate_phrase=True, load_timeout=True)
        self.assertEqual(r["partial_reasons"], ["gate_phrase", "load_timeout"])

    def test_o11_short_body_is_success_with_warning_only(self):
        self.assertEqual(self.st(text_len=100)["status"], "success")
        w = ev.build_warnings(100, {"코스피": 1}, None, None)
        self.assertEqual([x["code"] for x in w], ["W-SHORT"])

    def test_o12_truncation_does_not_change_status(self):
        _, _, _, trunc = ev.truncate_body("가" * 60000, 50000)
        self.assertTrue(trunc)
        self.assertEqual(self.st(text_len=60000)["status"], "success")

    def test_failure_codes_are_limited(self):
        got = {self.st(nav_error="x")["failure"], self.st(bot_phrase="x")["failure"], self.st(gate_failed=True)["failure"],
               self.st(text_len=0)["failure"]}
        self.assertTrue(got <= set(ev.FAILURE_CODES))


class Warnings(unittest.TestCase):
    def test_short_body_boundaries(self):
        self.assertEqual([w["code"] for w in ev.build_warnings(149, {}, None, None)], ["W-SHORT"])
        self.assertEqual(ev.build_warnings(150, {}, None, None), [])
        self.assertEqual(ev.build_warnings(0, {}, None, None), [])  # 0자는 empty_body(실패)이므로 경고 아님

    def test_topic_lists_zero_count_strings_only(self):
        w = ev.build_warnings(1000, {"코스피": 3, "반도체": 0, "섹터": 0}, None, None)
        self.assertEqual(w[0]["code"], "W-TOPIC")
        self.assertIn("반도체, 섹터", w[0]["detail"])
        self.assertNotIn("코스피", w[0]["detail"])

    def test_region_warning_needs_difference_and_records_evidence(self):
        same = {"selected_region": "서울특별시 동작구", "query_region": "서울", "line": 7, "text": "서울특별시 동작구", "differs": False}
        diff = {"selected_region": "서울특별시 동작구", "query_region": "대구", "line": 7, "text": "서울특별시 동작구", "differs": True}
        self.assertEqual(ev.build_warnings(1000, {}, None, same), [])
        w = ev.build_warnings(1000, {}, None, diff)
        self.assertEqual(w[0]["code"], "W-REGION")
        self.assertIn("7행", w[0]["detail"])
        self.assertNotIn("사용 금지", w[0]["detail"])

    def test_all_four_warnings_keep_success_status(self):
        dw = {"code": "W-DATE-CANDIDATE", "detail": "x"}
        diff = {"selected_region": "서울", "query_region": "대구", "line": 1, "text": "서울", "differs": True}
        w = ev.build_warnings(100, {"반도체": 0}, dw, diff)
        self.assertEqual(sorted(x["code"] for x in w), sorted(ev.WARNING_CODES))
        self.assertEqual(ev.classify_page(text_len=100)["status"], "success")


class BodyAndZero(unittest.TestCase):
    def test_default_limit_truncates_and_records_lengths(self):
        saved, orig, n, trunc = ev.truncate_body("가" * 60000, ev.DEFAULT_MAX_CHARS)
        self.assertEqual((len(saved), orig, n, trunc), (50000, 60000, 50000, True))

    def test_boundary_and_unlimited(self):
        self.assertFalse(ev.truncate_body("가" * 50000, 50000)[3])
        s, o, n, t = ev.truncate_body("가" * 60000, 0)
        self.assertEqual((len(s), o, n, t), (60000, 60000, 60000, False))

    def test_zero_results_phrase(self):
        self.assertEqual(ev.zero_results_phrase("… 일치하는 검색결과가 없습니다. …"), "일치하는 검색결과가 없습니다")
        self.assertEqual(ev.zero_results_phrase("Your search did not match any documents."), "did not match any documents")
        self.assertIsNone(ev.zero_results_phrase("검색 결과 약 1,000개"))


# ------------------------------------------------------------------ md·json·블록


class Parity(unittest.TestCase):
    def test_counts_warnings_and_block_agree_across_md_json_and_block(self):
        e = sample()
        d, out = write(e)
        md = out["md"].read_text(encoding="utf-8")
        js = json.loads(out["json"].read_text(encoding="utf-8"))
        c = js["counts"]
        self.assertEqual((c["results"], c["attempted"], c["success"], c["partial"], c["failed"], c["not_visited"]), (8, 3, 3, 0, 0, 5))
        self.assertEqual(c["warnings"], {"W-DATE-CANDIDATE": 1, "W-TOPIC": 1, "W-SHORT": 0, "W-REGION": 0})
        line = "기계적 경고: W-DATE-CANDIDATE 1 · W-TOPIC 1 · W-SHORT 0 · W-REGION 0"
        self.assertIn("- " + line, md)
        self.assertIn(line, out["block"])
        self.assertEqual(js["final_report"], out["block"])
        self.assertIn("검색 결과 8건 · 방문 시도 3 · 성공 3 · 부분 0 · 실패 0 · 미방문 5", md)
        self.assertIn("방문 시도 3 · 성공 3 · 부분 0 · 실패 0 · 미방문 5", out["block"])
        ids_md = re.findall(r"^### \[(S\d+)\]", md, re.M)
        self.assertEqual(ids_md, [s["id"] for s in js["sources"]])
        for s in js["sources"]:
            self.assertIn(f"추출 {s['body']['original_chars']:,}자 · 저장 {s['body']['saved_chars']:,}자 · truncated={str(s['body']['truncated']).lower()}", md)

    def test_failed_sources_are_in_failure_table_and_json(self):
        srcs = [make("S1", 1), make("S2", 2, status="failed", failure="bot_block", text="", title="Just a moment...")]
        e = sample(sources=srcs)
        d, out = write(e)
        md = out["md"].read_text(encoding="utf-8")
        js = json.loads(out["json"].read_text(encoding="utf-8"))
        self.assertEqual(js["counts"]["failed"], 1)
        self.assertEqual(js["failures"][0]["code"], "bot_block")
        self.assertIn("bot_block", md.split("## 수집 실패")[1])
        self.assertNotIn("### [S2]", md)
        self.assertIn("수집 실패: [S2] bot_block", out["block"])

    def test_partial_reasons_are_listed(self):
        e = sample(sources=[make("S1", 1, status="partial", partial_reasons=["gate_phrase", "load_timeout"])])
        d, out = write(e)
        self.assertIn("수집 상태: 부분 (gate_phrase, load_timeout)", out["md"].read_text(encoding="utf-8"))
        self.assertEqual(json.loads(out["json"].read_text(encoding="utf-8"))["counts"]["partial"], 1)

    def test_no_json_option(self):
        e = sample(no_json=True)
        d, out = write(e, no_json=True)
        self.assertIsNone(out["json"])
        self.assertEqual([p.suffix for p in d.iterdir()], [".md"])
        md = out["md"].read_text(encoding="utf-8")
        self.assertIn("- 증거 JSON: 생성하지 않음(--no-json)", md)
        self.assertIn("--no-json", md.split("- 설정:")[1].split("\n")[0])
        self.assertIn("검색 결과 8건 · 방문 시도 3 · 성공 3 · 부분 0 · 실패 0 · 미방문 5", md)
        self.assertIn("증거 JSON: 생성하지 않음(--no-json)", out["block"])
        self.assertIn("기계적 경고: W-DATE-CANDIDATE 1 · W-TOPIC 1 · W-SHORT 0 · W-REGION 0", out["block"])

    def test_zero_results_are_saved_as_evidence(self):
        e = sample(sources=[], results=[])
        e["search"]["zero_results_evidence"] = "일치하는 검색결과가 없습니다"
        d, out = write(e)
        md = out["md"].read_text(encoding="utf-8")
        js = json.loads(out["json"].read_text(encoding="utf-8"))
        self.assertEqual((js["counts"]["results"], js["counts"]["attempted"], js["counts"]["not_visited"]), (0, 0, 0))
        self.assertIn("검색 결과 0건 · 방문 시도 0", md)
        self.assertIn("검색 결과 0건 증거: 검색 페이지 문구", md)
        self.assertIn("검색 결과 수: 0", out["block"])

    def test_google_order_is_preserved(self):
        res = [{"rank": i, "title": f"T{i}", "display": "", "url": f"https://x/{i}"} for i in (1, 2, 3, 4)]
        e = sample(sources=[make("S1", 1), make("S2", 2)], results=res)
        d, out = write(e)
        md = out["md"].read_text(encoding="utf-8")
        rows = re.findall(r"^\| (\d+) \| T\d", md, re.M)
        self.assertEqual(rows, ["1", "2", "3", "4"])
        self.assertEqual([r["rank"] for r in json.loads(out["json"].read_text(encoding="utf-8"))["results"]], [1, 2, 3, 4])

    def test_urls_mode_uses_same_schema(self):
        srcs = [make("S1", None, input_index=1), make("S2", None, input_index=2, status="failed", failure="access_error", text="")]
        res = [{"rank": None, "title": "a", "url": "https://x/1"}, {"rank": None, "title": "b", "url": "https://x/2"}]
        e = ev.build_evidence("urls", {"user": "직접방문", "executed": "직접방문", "conversions": [], "terms": []}, "직접방문",
                              "2026-11-30T20:00:00+09:00", "2026-11-30T20:01:00+09:00",
                              {"visit": 0, "limit": 2, "page_scrolls": 3, "max_chars": 50000}, {}, res, srcs, "1.4.0", "x.md", "x.json")
        d, out = write(e)
        js = json.loads(out["json"].read_text(encoding="utf-8"))
        self.assertEqual(js["mode"], "urls")
        self.assertEqual([s["input_index"] for s in js["sources"]], [1, 2])
        self.assertEqual(js["counts"]["not_visited"], 0)
        self.assertIn("입력 URL 목록", out["md"].read_text(encoding="utf-8"))
        self.assertIn("입력 URL 수: 2", out["block"])


class ExtractionRecord(unittest.TestCase):
    def test_extraction_info_is_in_md_and_json(self):
        e = sample(sources=[make("S1", 1, tables=[["a | b", "c | d", "e | f"]])])
        e["sources"][0]["extraction"]["table_count"] = 1
        d, out = write(e)
        md = out["md"].read_text(encoding="utf-8")
        js = json.loads(out["json"].read_text(encoding="utf-8"))
        x = js["sources"][0]["extraction"]
        for key in ("schema_version", "method", "container", "container_basis", "normalization", "tables_extracted_separately", "table_count"):
            self.assertIn(key, x)
        self.assertIn("`div#article`", md)
        self.assertIn("선택 근거 link_ratio_score", md)
        self.assertIn("표 별도 추출 1개", md)
        self.assertIn("**표 1**", md)

    def test_truncation_is_recorded_identically(self):
        e = sample(sources=[make("S1", 1, text="가" * 60000)])
        d, out = write(e)
        md = out["md"].read_text(encoding="utf-8")
        b = json.loads(out["json"].read_text(encoding="utf-8"))["sources"][0]["body"]
        self.assertEqual((b["original_chars"], b["saved_chars"], b["truncated"], len(b["text"])), (60000, 50000, True, 50000))
        self.assertIn("추출 60,000자 · 저장 50,000자 · truncated=true", md)


# ------------------------------------------------------------------ 금지 문구(T36)와 원문 보존(T41~T43)

GEN_PREFIXES = ("## ", "- 도구:", "- 접근 시작/종료:", "- 변환 내역:", "- 설정:", "- 증거 JSON:", "- 검색 결과", "- 입력 URL", "- 기계적 경고:",
                "- 사용자 조치 필요:", "- 수집 상태:", "- 접근 시각:", "- 추출 정보:", "- 본문 글자 수:", "- 최종 URL:")


def generated_lines(md: str, mask_terms=()):
    """생성된 라벨 줄만 돌려준다(본문 코드 블록·제목·메타·헤딩·표·URL·후보 text·검색어는 제외)."""
    out, fence = [], None
    for ln in md.split("\n"):
        if fence:
            if ln.startswith(fence) and set(ln) == {"`"}:
                fence = None
            continue
        m = re.match(r"^(`{3,})text$", ln)
        if m:
            fence = m.group(1)
            continue
        if ln.startswith(GEN_PREFIXES):
            for t in mask_terms:
                ln = ln.replace(t, "")
            out.append(ln)
    return out


def scan(text: str) -> list:
    return [w for w in FORBIDDEN if w in text]


class ForbiddenWording(unittest.TestCase):
    def test_static_labels_have_no_forbidden_words(self):
        self.assertEqual(scan(" ".join(ev.LABELS.values())), [])
        self.assertEqual(scan(ev.REPORT_HEADER + ev.ABORT_HEADER + ev.BLOCK_FOOTER), [])

    def test_generated_md_lines_and_block_are_clean(self):
        e = sample()
        d, out = write(e)
        lines = generated_lines(out["md"].read_text(encoding="utf-8"), mask_terms=("코스피", "반도체", "섹터"))
        self.assertTrue(lines)
        self.assertEqual(scan("\n".join(lines)), [])
        block = out["block"].replace(ev.SCOPE_NOTICE, "").replace(out["md"].name, "")
        self.assertEqual(scan(block), [])

    def test_scope_notice_is_the_only_free_text_in_the_block(self):
        d, out = write(sample())
        allowed = ("=== visible-browse 최종 보고", "저장 경로:", "증거 JSON:", "검색 결과 수:", "방문 시도", "기계적 경고:", "수집 실패:",
                   "사용자 조치 필요:", ev.SCOPE_NOTICE, ev.BLOCK_FOOTER)
        for ln in out["block"].split("\n"):
            self.assertTrue(ln.startswith(allowed), ln)
        self.assertIn(ev.SCOPE_NOTICE, out["block"])


class PreservationOfSourceText(unittest.TestCase):
    def hostile_source(self):
        text = "\n".join(["▸ 11/27 " + HOSTILE[0], "코스피는 " + HOSTILE[1] + "이다.", "한 줄 " + HOSTILE[2] + " 그리고 " + HOSTILE[3],
                          HOSTILE[4] + " / " + HOSTILE[5] + " / " + HOSTILE[6] + " / " + HOSTILE[7], "코드 ``` 펜스 포함 줄"])
        return make("S1", 1, text=text * 3, title="제목 " + HOSTILE[2], meta="메타 " + HOSTILE[1], heads=["헤딩 " + HOSTILE[2], "장 시작 전"],
                    url="https://x.example/결론?q=전망", tables=[["전망 | 실제", "장 시작 전 | 결론", "유효 출처 | 단정"]],
                    published=[{"raw": "전망 → 실제", "kind": "datetime", "normalized_candidate": "2026-11-30T08:21",
                                "normalization_basis": "explicit", "field": "body", "line": 1, "text": "▸ 전망 → 실제 +4.34%"}],
                    terms={"코스피": 1})

    def test_forbidden_words_in_source_text_are_preserved_byte_for_byte(self):
        s = self.hostile_source()
        e = sample(sources=[s])
        d, out = write(e)
        md = out["md"].read_text(encoding="utf-8")
        js = json.loads(out["json"].read_text(encoding="utf-8"))
        body = s["body"]["text"]
        self.assertEqual(js["sources"][0]["body"]["text"], body)
        self.assertIn(body, md)  # 코드 펜스(```)가 본문에 있어도 더 긴 펜스로 감싸 변형 없음
        self.assertEqual(js["sources"][0]["status"], "success")
        self.assertEqual(js["sources"][0]["warnings"], [])

    def test_forbidden_words_in_title_meta_headings_tables_url_candidates_are_recorded_as_is(self):
        s = self.hostile_source()
        d, out = write(sample(sources=[s]))
        md = out["md"].read_text(encoding="utf-8")
        for needle in ("제목 결론", "메타 장 시작 전", "헤딩 결론 / 장 시작 전", "https://x.example/결론?q=전망", "전망 | 실제", "유효 출처 | 단정",
                       "raw \"전망 → 실제\""):
            self.assertIn(needle, md)
        lines = generated_lines(md, mask_terms=("코스피", "반도체", "섹터"))
        self.assertEqual(scan("\n".join(lines)), [])

    def test_forbidden_words_in_the_query_are_masked_not_rewritten(self):
        q = "전망 실제 결론 코스피"
        e = sample(query=q, sources=[make("S1", 1, terms={"전망": 0, "실제": 0, "결론": 0, "코스피": 2},
                                          warnings=[{"code": "W-TOPIC", "detail": "제목·메타·헤딩·추출 본문에서 발견되지 않은 문자열: 전망, 실제, 결론"}])])
        d, out = write(e)
        md = out["md"].read_text(encoding="utf-8")
        self.assertIn(f"# 웹 조사 증거 수집: {q}", md)
        self.assertIn(f"- 사용자 검색어: {q}", md)
        lines = generated_lines(md, mask_terms=("전망", "실제", "결론"))
        self.assertEqual(scan("\n".join(lines)), [])
        stem = ev.safe_stem(q)
        self.assertIn("전망", stem)  # 파일명에도 그대로


class AbortBlock(unittest.TestCase):
    def test_captcha_block_is_distinct_from_the_normal_report(self):
        b = ev.render_abort_block()
        self.assertTrue(b.startswith(ev.ABORT_HEADER))
        for needle in ("중단 사유: Google 캡차", "증거 파일: 생성하지 않음", "사용자 조치 필요: 예", "열려 있는 Chrome 창에서",
                       "자동으로 다시 실행하지 않습니다", "승인해 주세요"):
            self.assertIn(needle, b)
        for absent in ("저장 경로", "검색 결과 수", "방문 시도", "기계적 경고", ev.REPORT_HEADER):
            self.assertNotIn(absent, b)
        self.assertEqual(scan(b), [])


# ------------------------------------------------------------------ 덮어쓰기 방지·경고 문구·CLI 값 검사

import os  # noqa: E402
from datetime import datetime  # noqa: E402

NOW = datetime(2026, 11, 30, 21, 59, 7)
STEM = "20261130_화면검색_테스트"


class NoOverwrite(unittest.TestCase):
    def snapshot(self, d):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in d.iterdir()}

    def test_free_stem_is_used_as_is(self):
        d = Path(tempfile.mkdtemp())
        self.assertEqual(ev.resolve_stem(d, STEM, NOW), STEM)

    def test_existing_md_or_json_gets_time_suffix(self):
        for ext in (".md", ".json"):
            d = Path(tempfile.mkdtemp())
            (d / f"{STEM}{ext}").write_text("old", encoding="utf-8")
            self.assertEqual(ev.resolve_stem(d, STEM, NOW), f"{STEM}_215907")

    def test_collision_after_suffix_gets_sequence_numbers(self):
        d = Path(tempfile.mkdtemp())
        (d / f"{STEM}.md").write_text("a", encoding="utf-8")
        (d / f"{STEM}_215907.json").write_text("b", encoding="utf-8")
        self.assertEqual(ev.resolve_stem(d, STEM, NOW), f"{STEM}_215907_2")
        (d / f"{STEM}_215907_2.md").write_text("c", encoding="utf-8")
        self.assertEqual(ev.resolve_stem(d, STEM, NOW), f"{STEM}_215907_3")

    def test_second_save_keeps_first_bundle_untouched_and_pairs_md_json(self):
        d = Path(tempfile.mkdtemp())
        first = ev.write_files(sample(), d, STEM, False, NOW)
        before = self.snapshot(d)
        os.utime(first["md"], ns=(1_000_000_000, 1_000_000_000))  # 오래된 mtime으로 바꿔 두고 변하지 않는지 본다
        before = self.snapshot(d)
        second = ev.write_files(sample(), d, STEM, False, NOW)
        after = self.snapshot(d)
        for name, val in before.items():  # 기존 파일의 내용·mtime 불변
            self.assertEqual(after[name], val, name)
        self.assertEqual(len(after), 4)
        self.assertEqual(second["md"].stem, second["json"].stem)
        self.assertNotEqual(second["md"].stem, first["md"].stem)
        js = json.loads(second["json"].read_text(encoding="utf-8"))
        self.assertEqual(js["files"], {"md": second["md"].name, "json": second["json"].name})
        self.assertIn(str(second["json"]), second["block"])
        self.assertIn(second["json"].name, second["md"].read_text(encoding="utf-8"))

    def test_no_json_does_not_overwrite_existing_md(self):
        d = Path(tempfile.mkdtemp())
        (d / f"{STEM}.md").write_text("옛 내용", encoding="utf-8")
        os.utime(d / f"{STEM}.md", ns=(1_000_000_000, 1_000_000_000))
        before = self.snapshot(d)
        out = ev.write_files(sample(no_json=True), d, STEM, True, NOW)
        after = self.snapshot(d)
        self.assertEqual(after[f"{STEM}.md"], before[f"{STEM}.md"])
        self.assertEqual(out["md"].name, f"{STEM}_215907.md")
        self.assertIsNone(out["json"])
        self.assertEqual(len(after), 2)

    def test_no_json_run_avoids_name_taken_by_an_existing_json_only(self):
        d = Path(tempfile.mkdtemp())
        (d / f"{STEM}.json").write_text("{}", encoding="utf-8")
        out = ev.write_files(sample(no_json=True), d, STEM, True, NOW)
        self.assertEqual(out["md"].name, f"{STEM}_215907.md")
        self.assertEqual((d / f"{STEM}.json").read_text(encoding="utf-8"), "{}")


class TopicWarningWording(unittest.TestCase):
    def test_wording_matches_the_inspected_fields(self):
        w = ev.build_warnings(1000, {"코스피": 3, "섹터": 0}, None, None)[0]
        self.assertEqual(w["detail"], "제목·메타·헤딩·추출 본문에서 발견되지 않은 문자열: 섹터")
        self.assertNotIn("본문에서 발견되지 않은", w["detail"].replace("추출 본문에서 발견되지 않은", ""))

    def test_counts_really_cover_title_meta_headings_and_body(self):
        c = ev.query_term_counts(["가", "나", "다", "라"], "제목 가", "메타 나", "헤딩 다", "본문 라")
        self.assertEqual(c, {"가": 1, "나": 1, "다": 1, "라": 1})


class CliNumberValidators(unittest.TestCase):
    def test_nonneg_and_pos(self):
        self.assertEqual((ev.nonneg_int("0"), ev.nonneg_int("5"), ev.pos_int("1")), (0, 5, 1))
        for bad, fn in (("-1", ev.nonneg_int), ("x", ev.nonneg_int), ("1.5", ev.nonneg_int), ("0", ev.pos_int), ("-3", ev.pos_int)):
            with self.assertRaises(__import__("argparse").ArgumentTypeError):
                fn(bad)


if __name__ == "__main__":
    unittest.main()
