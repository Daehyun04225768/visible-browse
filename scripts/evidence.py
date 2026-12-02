#!/usr/bin/env python3
"""증거 수집 결과(MD·JSON·최종 보고 블록) 생성 모듈 — 브라우저·playwright에 의존하지 않는다.

visible-browse 1.4.0은 검색, 페이지 방문, 추출 텍스트·표 수집, URL·게시일 후보·접근 시각·수집 상태 기록까지만 한다.
요약·분석·판정은 하지 않는다. 날짜·주제·지역 경고는 모두 문자열 일치 같은 기계적 검사이며 자료를 제외하거나
실패로 바꾸지 않는다.
"""
import argparse
import json
import re
from datetime import date, datetime
from pathlib import Path

TOOL_NAME = "visible-browse"
SCHEMA_VERSION = "1.0"
EXTRACTION_SCHEMA_VERSION = "1"
DEFAULT_MAX_CHARS = 50000
SHORT_BODY_LIMIT = 150
BODY_HEAD_CHARS = 800  # 게시 시각 후보를 찾는 본문 앞부분 길이

WARNING_CODES = ("W-DATE-CANDIDATE", "W-TOPIC", "W-SHORT", "W-REGION")
FAILURE_CODES = ("bot_block", "access_error", "empty_body", "login_skipped", "captcha")
PARTIAL_REASONS = ("gate_phrase", "load_timeout")  # 고정 순서

SCOPE_NOTICE = "※ 내용 요약·분석은 이 스킬의 범위가 아닙니다. 요약·분석이 필요하면 별도 분석 스킬로 진행하세요."
ABORT_SCOPE_NOTICE = "※ 내용 요약·분석은 이 스킬의 범위가 아닙니다."

# 생성되는 라벨·고정 문구(시험의 금지 문구 검사 대상). 원문(제목·본문·표·URL 등)은 여기에 포함되지 않는다.
LABELS = {
    "title": "웹 조사 증거 수집",
    "meta": "수집 메타",
    "results": "검색 결과 목록 (Google 순서 그대로)",
    "inputs": "입력 URL 목록 (입력 순서 그대로)",
    "evidence": "출처별 증거",
    "failures": "수집 실패",
    "none": "없음",
    "status_success": "성공",
    "status_partial": "부분",
    "status_failed": "실패",
    "not_visited": "미방문",
    "date_basis_note": "연도 미표기: {basis} 기준, 확정 아님",
}

REPORT_HEADER = "=== visible-browse 최종 보고 (이 블록만 그대로 전달) ==="
ABORT_HEADER = "=== visible-browse 중단 (이 블록만 그대로 전달) ==="
BLOCK_FOOTER = "=== 끝 ==="

TERM_STOP = {"알려줘", "알려", "검색해서", "검색", "해줘", "요약해줘", "정리해줘", "이번", "금주", "최근", "오늘", "내일",
             "기준", "대한", "관련", "대해", "어떻게", "무엇", "뭐야", "부터", "까지"}
ZERO_RESULT_PHRASES = ("일치하는 검색결과가 없습니다", "일치하는 문서를 찾을 수 없습니다", "did not match any documents")

# ---------------------------------------------------------------- 검색어 문자열


def query_terms(query: str) -> list:
    """검색어의 주요 문자열(2자 이상, 날짜·숫자·불용어 제외). 중복 제거, 입력 순서 유지."""
    out = []
    for tok in re.split(r"[\s,~·/]+", query):
        tok = tok.strip("?!.\"'()[]")
        if len(tok) < 2 or tok in TERM_STOP:
            continue
        if re.fullmatch(r"[\d.\-]+(년|월|일)?", tok) or re.fullmatch(r"\d{1,2}월\d{1,2}일?", tok):
            continue
        if tok not in out:
            out.append(tok)
    return out


def query_term_counts(terms: list, *texts) -> dict:
    """제목·메타·헤딩·본문에서 각 문자열이 나온 횟수(대소문자 무시, 단순 문자열 일치)."""
    hay = "\n".join(t for t in texts if t).lower()
    return {t: hay.count(t.lower()) for t in terms}


# ---------------------------------------------------------------- 날짜 후보

_WD = r"[월화수목금토일]"
FULL_RE = re.compile(r"(?<!\d)(20[0-3]\d)\s*[-./]\s*(\d{1,2})\s*[-./]\s*(\d{1,2})(?!\d)")
FULL_KO_RE = re.compile(r"(?<!\d)(20[0-3]\d)\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일")
COMPACT_RE = re.compile(r"(?<!\d)(20[0-3]\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)")
SLASH_RE = re.compile(r"(?<![\d./])(\d{1,2})\s*/\s*(\d{1,2})(?![\d/]|\s*(?:개|곳|건|위|회|배|명|%|:|bp|pt))")
DOT_RE = re.compile(rf"(?<![\d./])(\d{{1,2}})\.(\d{{1,2}})(?=\s*\(\s*{_WD}\s*\)|\.(?!\d))")
MD_KO_RE = re.compile(r"(?<!\d)(\d{1,2})\s*월\s*(\d{1,2})\s*일")
TAG_RE = re.compile(r"\[(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?=[^\]\d])")
TIME_AFTER_RE = re.compile(rf"^\.?\s*(?:\(\s*{_WD}\s*\))?\s*(오전|오후)?\s*(\d{{1,2}}):(\d{{2}})")
_FIELD_ORDER = {"title": 0, "url": 1, "meta": 2, "headings": 3, "body": 4}


def _mk_date(y: int, m: int, d: int):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _clip(s: str, n: int = 200) -> str:
    s = s.strip()
    return s if len(s) <= n else s[:n] + "…"


def _scan_line(line: str, field: str, lineno, offset: int, query_year, system_year: int, head_only: bool) -> list:
    """한 줄에서 날짜 후보를 모두 찾는다. 반환: [(candidate dict, is_published)]"""
    found, taken = [], []

    def overlaps(a, b):
        return any(not (b <= s or a >= e) for s, e in taken)

    def add(m, raw, kind, norm, basis):
        taken.append((m.start(), m.end()))
        cand = {"raw": raw, "kind": kind, "normalized_candidate": norm, "normalization_basis": basis,
                "field": field, "line": lineno, "text": _clip(line)}
        published = kind == "datetime" and (field != "body" or offset + m.start() < BODY_HEAD_CHARS)
        found.append((cand, published))

    for rx in (FULL_RE, FULL_KO_RE):
        for m in rx.finditer(line):
            if overlaps(m.start(), m.end()):
                continue
            d = _mk_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if not d:
                continue
            tm = TIME_AFTER_RE.match(line[m.end():m.end() + 24])
            if tm:
                ap, hh, mm = tm.group(1), int(tm.group(2)), int(tm.group(3))
                if ap == "오후" and hh < 12:
                    hh += 12
                elif ap == "오전" and hh == 12:
                    hh = 0
                if 0 <= hh < 24 and 0 <= mm < 60:
                    raw = line[m.start():m.end() + tm.end()].strip()
                    add(m, raw, "datetime", f"{d.isoformat()}T{hh:02d}:{mm:02d}", "explicit")
                    continue
            add(m, m.group(0).strip(), "full_date", d.isoformat(), "explicit")
    for m in COMPACT_RE.finditer(line):
        if field in ("url", "title") and not overlaps(m.start(), m.end()):
            d = _mk_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if d:
                add(m, m.group(0), "full_date", d.isoformat(), "explicit")
    year, basis = (query_year, "query_year") if query_year else (system_year, "system_year")
    if field == "title":
        for m in TAG_RE.finditer(line):
            d = _mk_date(year, int(m.group(1)), int(m.group(2)))
            if d and not overlaps(m.start(), m.end()):
                add(m, m.group(1) + m.group(2), "mmdd_tag", d.isoformat(), basis)
    for rx, kind in ((SLASH_RE, "month_day"), (DOT_RE, "month_day"), (MD_KO_RE, "month_day")):
        if field == "url":
            break
        for m in rx.finditer(line):
            if overlaps(m.start(), m.end()):
                continue
            d = _mk_date(year, int(m.group(1)), int(m.group(2)))
            if d:
                add(m, m.group(0).strip(), kind, d.isoformat(), basis)
    return found


def extract_date_candidates(title: str, url: str, meta: str, headings: list, body: str,
                            query_year, system_year: int) -> tuple:
    """게시일·게시 시각 후보와 그 밖의 날짜 후보를 모두 기록한다(확정하지 않는다).
    연도가 없는 표기(11/27)는 raw를 보존하고 정규화 후보와 정규화 기준(query_year/system_year)을 따로 적는다."""
    published, others, seen = [], [], set()

    def push(items):
        for cand, is_pub in items:
            key = (cand["raw"], cand["field"], cand["line"], cand["kind"])
            if key in seen:
                continue
            seen.add(key)
            (published if is_pub else others).append(cand)

    push(_scan_line(title or "", "title", None, 0, query_year, system_year, False))
    push(_scan_line(url or "", "url", None, 0, query_year, system_year, False))
    push(_scan_line(meta or "", "meta", None, 0, query_year, system_year, False))
    for h in headings or []:
        push(_scan_line(h, "headings", None, 0, query_year, system_year, False))
    offset = 0
    for i, ln in enumerate((body or "").split("\n"), 1):
        push(_scan_line(ln, "body", i, offset, query_year, system_year, False))
        offset += len(ln) + 1
    key = lambda c: (_FIELD_ORDER[c["field"]], c["line"] or 0)
    published.sort(key=key)
    others.sort(key=key)
    return published, others


def date_candidate_warning(candidates: list, target):
    """요청에 날짜(범위)가 있고, 후보가 1개 이상 있는데 요청 범위 안 후보가 하나도 없을 때만 경고(기계적 비교)."""
    if target is None or not candidates:
        return None
    lo, hi = target if isinstance(target, tuple) else (target, target)

    def day(c):
        return date.fromisoformat(c["normalized_candidate"][:10])

    if any(lo <= day(c) <= hi for c in candidates):
        return None
    shown = ", ".join(f"{c['normalized_candidate'][:10]}({c['field']}{(' ' + str(c['line']) + '행') if c['line'] else ''})"
                      for c in candidates[:5])
    rng = lo.isoformat() if lo == hi else f"{lo.isoformat()}~{hi.isoformat()}"
    detail = f"날짜 후보가 모두 요청 날짜({rng}) 밖: {shown}"
    non_explicit = sorted({c["normalization_basis"] for c in candidates if c["normalization_basis"] != "explicit"})
    if non_explicit:
        detail += " (연도 미표기 후보는 " + "·".join(non_explicit) + " 기준 정규화 후보)"
    return {"code": "W-DATE-CANDIDATE", "detail": detail}


# ---------------------------------------------------------------- 상태·경고


def classify_page(nav_error=None, host_blocked=False, bot_phrase="", gate_failed=False, text_len=0,
                  gate_phrase=False, load_timeout=False) -> dict:
    """페이지 단계 상태 우선순위 P1~P6(첫 일치 적용).
    P1 access_error → P2 bot_block → P3 login_skipped → P4 empty_body → P5 partial → P6 success"""
    if nav_error or host_blocked:
        return {"status": "failed", "failure": "access_error", "partial_reasons": []}
    if bot_phrase:
        return {"status": "failed", "failure": "bot_block", "partial_reasons": []}
    if gate_failed:
        return {"status": "failed", "failure": "login_skipped", "partial_reasons": []}
    if text_len == 0:
        return {"status": "failed", "failure": "empty_body", "partial_reasons": []}
    reasons = [r for r, on in (("gate_phrase", gate_phrase), ("load_timeout", load_timeout)) if on]
    if reasons:
        return {"status": "partial", "failure": None, "partial_reasons": reasons}
    return {"status": "success", "failure": None, "partial_reasons": []}


def build_warnings(text_len: int, term_counts: dict, date_warning, region_evidence) -> list:
    out = []
    if date_warning:
        out.append(date_warning)
    missing = [t for t, n in term_counts.items() if n == 0]
    if missing:
        out.append({"code": "W-TOPIC", "detail": "제목·메타·헤딩·추출 본문에서 발견되지 않은 문자열: " + ", ".join(missing)})
    if 1 <= text_len < SHORT_BODY_LIMIT:
        out.append({"code": "W-SHORT", "detail": f"추출 본문 {text_len}자"})
    if region_evidence and region_evidence.get("differs"):
        out.append({"code": "W-REGION",
                    "detail": (f"본문 선택 지역 '{region_evidence['selected_region']}'({region_evidence['line']}행) / "
                               f"검색어 지역 '{region_evidence['query_region']}'")})
    return out


def truncate_body(text: str, max_chars: int) -> tuple:
    """(저장 텍스트, 원문 글자 수, 저장 글자 수, truncated). max_chars=0이면 전체 저장."""
    original = len(text)
    if max_chars and original > max_chars:
        saved = text[:max_chars]
        return saved, original, len(saved), True
    return text, original, original, False


def zero_results_phrase(page_text: str):
    low = (page_text or "").lower()
    return next((p for p in ZERO_RESULT_PHRASES if p.lower() in low), None)


# ---------------------------------------------------------------- 소스 레코드


def make_source(sid: str, rank, input_index, requested_url: str, final_url: str, accessed_at: str, status: dict,
                failure_detail, page_title: str, meta_description: str, headings: list, published: list, dates: list,
                region_evidence, term_counts: dict, warnings: list, extraction: dict, body: dict, tables: list) -> dict:
    return {
        "id": sid, "rank": rank, "input_index": input_index, "requested_url": requested_url, "final_url": final_url,
        "accessed_at": accessed_at, "status": status["status"], "partial_reasons": status["partial_reasons"],
        "failure": ({"code": status["failure"], "detail": failure_detail} if status["failure"] else None),
        "page_title": page_title, "meta_description": meta_description, "headings": headings,
        "published_candidates": published, "date_candidates": dates, "region_evidence": region_evidence,
        "query_term_counts": term_counts, "warnings": warnings, "extraction": extraction, "body": body, "tables": tables,
    }


def build_evidence(mode: str, query_info, name, started: str, finished: str, settings: dict, search: dict,
                   results: list, sources: list, version: str, md_name: str, json_name) -> dict:
    """MD·JSON·최종 보고 블록이 공유하는 증거 데이터 구조."""
    by_rank = {s["rank"]: s for s in sources if s.get("rank") is not None}
    rlist = []
    for r in (results if mode == "search" else []):
        s = by_rank.get(r["rank"])
        rlist.append({"rank": r["rank"], "title": r["title"], "display_url": r.get("display", ""),
                      "url": r.get("url", ""), "visit_status": s["status"] if s else "not_visited",
                      "source_id": s["id"] if s else None})
    counts = {"results": len(results), "attempted": len(sources),
              "success": sum(s["status"] == "success" for s in sources),
              "partial": sum(s["status"] == "partial" for s in sources),
              "failed": sum(s["status"] == "failed" for s in sources),
              "not_visited": max(len(results) - len(sources), 0) if mode == "search" else 0,
              "warnings": {c: sum(w["code"] == c for s in sources for w in s["warnings"]) for c in WARNING_CODES}}
    failures = [{"source_id": s["id"], "rank": s["rank"], "input_index": s["input_index"], "title": s["page_title"],
                 "url": s["requested_url"], "code": s["failure"]["code"], "detail": s["failure"]["detail"]}
                for s in sources if s["failure"]]
    return {"schema_version": SCHEMA_VERSION, "tool": {"name": TOOL_NAME, "version": version}, "mode": mode,
            "name": name, "query": query_info, "accessed": {"started": started, "finished": finished},
            "settings": settings, "search": search, "counts": counts, "results": rlist, "sources": sources,
            "failures": failures, "user_action_required": {"needed": False, "items": []},
            "files": {"md": md_name, "json": json_name}}


# ---------------------------------------------------------------- 렌더링


def _hm(iso: str) -> str:
    return iso.replace("T", " ")[:19]


def _warn_counts_line(c: dict) -> str:
    return " · ".join(f"{k} {c['warnings'][k]}" for k in WARNING_CODES)


def _counts_line(ev: dict) -> str:
    c = ev["counts"]
    if ev["mode"] == "search":
        return (f"검색 결과 {c['results']}건 · 방문 시도 {c['attempted']} · 성공 {c['success']} · 부분 {c['partial']} · "
                f"실패 {c['failed']} · 미방문 {c['not_visited']}")
    return (f"입력 URL {c['results']}건 · 방문 시도 {c['attempted']} · 성공 {c['success']} · 부분 {c['partial']} · "
            f"실패 {c['failed']}")


def _esc(s) -> str:
    return str(s).replace("|", "\\|")


def _fence(text: str) -> str:
    longest = max([len(m) for m in re.findall(r"`+", text)] + [0])
    return "`" * max(3, longest + 1)


def _status_ko(st: str) -> str:
    return {"success": LABELS["status_success"], "partial": LABELS["status_partial"], "failed": LABELS["status_failed"],
            "not_visited": LABELS["not_visited"]}[st]


def _cand_line(c: dict) -> str:
    basis = c["normalization_basis"]
    note = "" if basis == "explicit" else f" ({LABELS['date_basis_note'].format(basis=basis)})"
    where = c["field"] + (f" {c['line']}행" if c["line"] else "")
    s = f"raw \"{c['raw']}\" → 정규화 후보 {c['normalized_candidate']}{note} · {where}"
    if c["field"] == "body" and c["kind"] != "datetime":
        s += f" \"{c['text']}\""
    return s


def render_md(ev: dict, no_json: bool = False) -> str:
    c = ev["counts"]
    st = ev["settings"]
    q = ev["query"]
    heading = q["user"] if ev["mode"] == "search" else (ev.get("name") or "직접 방문")
    L = [f"# {LABELS['title']}: {heading}", "", f"## {LABELS['meta']}"]
    mode_ko = "검색(Google)" if ev["mode"] == "search" else "URL 직접 방문"
    L.append(f"- 도구: {TOOL_NAME} {ev['tool']['version']} · 모드: {mode_ko} · 추출 스키마: {EXTRACTION_SCHEMA_VERSION}")
    L.append(f"- 접근 시작/종료: {_hm(ev['accessed']['started'])} ~ {_hm(ev['accessed']['finished'])[11:]} "
             f"(UTC{ev['accessed']['started'][-6:]})")
    if ev["mode"] == "search":
        L.append(f"- 사용자 검색어: {q['user']}")
        L.append(f"- 실행 검색어: {q['executed']}")
        conv = q["conversions"]
        if conv:
            parts = []
            for x in conv:
                if x["type"] == "relative_date":
                    parts.append(f"\"{x['from']}\" → \"{x['to']}\" (기준: 시스템 날짜 {x['system_date']} {x['weekday']})")
                else:
                    parts.append(f"연도 접두 \"{x['to']}\" 추가 (기준: 시스템 연도)")
            L.append("- 변환 내역: " + " · ".join(parts))
        else:
            L.append("- 변환 내역: 없음")
    opts = [f"--visit {st['visit']}"] if ev["mode"] == "search" else []
    opts += [f"--max-chars {st['max_chars']}", f"--page-scrolls {st['page_scrolls']}"]
    if no_json:
        opts.append("--no-json")
    L.append("- 설정: " + " · ".join(opts))
    L.append("- 증거 JSON: " + ("생성하지 않음(--no-json)" if no_json else ev["files"]["json"]))
    L.append("- " + _counts_line(ev))
    L.append("- 기계적 경고: " + _warn_counts_line(c))
    L.append("- 사용자 조치 필요: " + ("예" if ev["user_action_required"]["needed"] else "아니오"))
    if ev["mode"] == "search" and c["results"] == 0 and ev["search"].get("zero_results_evidence"):
        L.append(f"- 검색 결과 0건 증거: 검색 페이지 문구 \"{ev['search']['zero_results_evidence']}\"")
    L.append("")
    if ev["mode"] == "search":
        L += [f"## {LABELS['results']}", "", "| 순위 | 제목 | 표시 URL | 방문 상태 |", "|---|---|---|---|"]
        for r in ev["results"]:
            tag = f" [{r['source_id']}]" if r["source_id"] else ""
            L.append(f"| {r['rank']} | {_esc(r['title'])} | {_esc(r['display_url'])} | "
                     f"{_status_ko(r['visit_status'])}{tag} |")
    else:
        L += [f"## {LABELS['inputs']}", "", "| 순서 | URL | 방문 상태 |", "|---|---|---|"]
        for s in ev["sources"]:
            L.append(f"| {s['input_index']} | {s['requested_url']} | {_status_ko(s['status'])} [{s['id']}] |")
    L.append("")
    L += [f"## {LABELS['evidence']}", ""]
    shown = [s for s in ev["sources"] if s["status"] != "failed"]
    if not shown:
        L += [LABELS["none"], ""]
    for s in shown:
        pos = f"순위 {s['rank']}" if s["rank"] is not None else f"입력 {s['input_index']}번"
        title = s["page_title"] or s["requested_url"]
        L.append(f"### [{s['id']}] {pos} · {title}")
        status = _status_ko(s["status"]) + (f" ({', '.join(s['partial_reasons'])})" if s["partial_reasons"] else "")
        L.append(f"- 수집 상태: {status}")
        L.append(f"- 요청 URL: {s['requested_url']}")
        L.append(f"- 최종 URL: {s['final_url'] if s['final_url'] != s['requested_url'] else '(요청 URL과 같음)'}")
        L.append(f"- 접근 시각: {_hm(s['accessed_at'])}")
        L.append(f"- 페이지 제목: {s['page_title']}")
        L.append(f"- 메타 설명: {s['meta_description']}")
        L.append(f"- 헤딩: {' / '.join(s['headings']) if s['headings'] else '없음'}")
        pub = s["published_candidates"]
        L.append("- 게시일·게시 시각 후보: " + (" · ".join(f"{'①②③④⑤⑥⑦⑧⑨'[i] if i < 9 else str(i + 1)} {_cand_line(c)}"
                                                   for i, c in enumerate(pub)) if pub else "없음"))
        oth = s["date_candidates"]
        if oth:
            L.append("- 날짜 후보: " + " ".join(f"{'①②③④⑤⑥⑦⑧⑨'[len(pub) + i] if len(pub) + i < 9 else str(len(pub) + i + 1)} {_cand_line(c)}"
                                            for i, c in enumerate(oth[:8])) + (f" … 외 {len(oth) - 8}건" if len(oth) > 8 else ""))
        else:
            L.append("- 날짜 후보: 없음")
        if s["region_evidence"]:
            re_ = s["region_evidence"]
            L.append(f"- 지역 감지: 본문 {re_['line']}행 \"{re_['text']}\" (선택 지역 {re_['selected_region']}, 검색어 지역 {re_['query_region'] or '없음'})")
        L.append("- 검색어 문자열 발견 횟수: " + (" · ".join(f"{k} {v}" for k, v in s["query_term_counts"].items()) or "해당 없음"))
        L.append("- 경고: " + (" · ".join(f"{w['code']} {w['detail']}" for w in s["warnings"]) if s["warnings"] else "없음"))
        ex = s["extraction"]
        L.append(f"- 추출 정보: 선택된 본문 컨테이너 `{ex['container']}`(선택 근거 {ex['container_basis']})의 추출 텍스트"
                 f"({', '.join(ex['normalization'])}), 표 별도 추출 {ex['table_count']}개")
        b = s["body"]
        L.append(f"- 본문 글자 수: 추출 {b['original_chars']:,}자 · 저장 {b['saved_chars']:,}자 · truncated={str(b['truncated']).lower()}")
        f = _fence(b["text"])
        L += ["", f + "text", b["text"], f, ""]
        for i, rows in enumerate(s["tables"], 1):
            body = "\n".join(rows)
            f2 = _fence(body)
            L += [f"**표 {i}**", "", f2 + "text", body, f2, ""]
    L += [f"## {LABELS['failures']}", ""]
    if ev["failures"]:
        L += ["| 순위·순서 | 제목 | URL | 코드 | 근거 |", "|---|---|---|---|---|"]
        for x in ev["failures"]:
            pos = x["rank"] if x["rank"] is not None else f"입력 {x['input_index']}"
            L.append(f"| {pos} | {_esc(x['title'] or '')} | {x['url']} | {x['code']} | {_esc(x['detail'] or '')} |")
    else:
        L.append(LABELS["none"])
    return "\n".join(L) + "\n"


def render_final_report(ev: dict, md_path, json_path, no_json: bool) -> str:
    c = ev["counts"]
    L = [REPORT_HEADER, f"저장 경로: {md_path}",
         "증거 JSON: " + ("생성하지 않음(--no-json)" if no_json else str(json_path))]
    if ev["mode"] == "search":
        L += [f"검색 결과 수: {c['results']}",
              f"방문 시도 {c['attempted']} · 성공 {c['success']} · 부분 {c['partial']} · 실패 {c['failed']} · 미방문 {c['not_visited']}"]
    else:
        L += [f"입력 URL 수: {c['results']}",
              f"방문 시도 {c['attempted']} · 성공 {c['success']} · 부분 {c['partial']} · 실패 {c['failed']}"]
    L.append("기계적 경고: " + _warn_counts_line(c))
    if ev["failures"]:
        L.append("수집 실패: " + " / ".join(f"[{x['source_id']}] {x['code']}" for x in ev["failures"]))
    else:
        L.append("수집 실패: 없음")
    L.append("사용자 조치 필요: " + ("예" if ev["user_action_required"]["needed"] else "아니오"))
    L += [SCOPE_NOTICE, BLOCK_FOOTER]
    return "\n".join(L)


def render_abort_block(reason: str = "Google 캡차") -> str:
    return "\n".join([
        ABORT_HEADER, f"중단 사유: {reason}", "증거 파일: 생성하지 않음", "사용자 조치 필요: 예",
        "- 열려 있는 Chrome 창에서 로봇 확인을 직접 처리해 주세요.",
        "- 처리한 뒤에도 자동으로 다시 실행하지 않습니다. 다시 실행해도 되는지 승인해 주세요.",
        ABORT_SCOPE_NOTICE, BLOCK_FOOTER])


def safe_stem(text: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in text)[:40]


def nonneg_int(value: str) -> int:
    """argparse용: 0 이상의 정수(브라우저를 열기 전에 잘못된 값을 거른다)."""
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"정수여야 합니다: {value!r}")
    if n < 0:
        raise argparse.ArgumentTypeError(f"0 이상이어야 합니다: {n}")
    return n


def pos_int(value: str) -> int:
    """argparse용: 1 이상의 정수."""
    n = nonneg_int(value)
    if n < 1:
        raise argparse.ArgumentTypeError(f"1 이상이어야 합니다: {n}")
    return n


def resolve_stem(out_dir, stem: str, now=None) -> str:
    """기존 md·json을 덮어쓰지 않는 최종 stem. 비어 있으면 그대로, 하나라도 있으면 실행 시각 suffix(_HHMMSS),
    그래도 겹치면 _2, _3 … 순번. md와 json은 항상 같은 최종 stem을 쓴다(--no-json이어도 같은 규칙)."""
    out_dir = Path(out_dir)

    def taken(s: str) -> bool:
        return (out_dir / f"{s}.md").exists() or (out_dir / f"{s}.json").exists()

    if not taken(stem):
        return stem
    stamped = f"{stem}_{(now or datetime.now()):%H%M%S}"
    if not taken(stamped):
        return stamped
    n = 2
    while taken(f"{stamped}_{n}"):
        n += 1
    return f"{stamped}_{n}"


def write_files(ev: dict, out_dir, stem: str, no_json: bool = False, now=None) -> dict:
    """md(+json)를 저장하고 경로와 최종 보고 블록을 돌려준다. 같은 이름의 파일이 있으면 덮어쓰지 않고 새 이름을 쓴다."""
    out_dir = Path(out_dir)
    stem = resolve_stem(out_dir, stem, now)
    md_path = out_dir / f"{stem}.md"
    json_path = out_dir / f"{stem}.json"
    ev["files"] = {"md": md_path.name, "json": None if no_json else json_path.name}
    ev["settings"]["json"] = not no_json
    block = render_final_report(ev, md_path, json_path, no_json)
    ev["final_report"] = block
    with open(md_path, "x", encoding="utf-8") as f:
        f.write(render_md(ev, no_json))
    if not no_json:
        with open(json_path, "x", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False, indent=2) + "\n")
    return {"md": md_path, "json": None if no_json else json_path, "block": block}
