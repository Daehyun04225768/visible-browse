#!/usr/bin/env python3
"""
지정한 URL을 Chrome 창에서 차례로 방문해 스크롤하며 본문/표를 수집 (Google 검색 생략).
visible_browse.py의 브라우저 제어 로직을 그대로 재사용합니다.

사용법:
    python visit_urls.py --name 주식일별추이 URL1 URL2 ...
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

import visible_browse as vb


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--name", default="직접방문")
    ap.add_argument("--page-scrolls", type=int, default=3)
    ap.add_argument("--output", default="", help="결과 .md 저장 폴더 (기본: 현재 작업 폴더)")
    ap.add_argument("--login-wait", type=int, default=300, help="로그인 필요 시 사용자를 기다리는 최대 초 (0이면 건너뜀)")
    ap.add_argument("--port", type=int, default=0, help="디버그 포트 고정(기본: 자동)")
    args = ap.parse_args()
    if args.port:
        vb.set_requested_port(args.port)
    if args.output:
        vb.OUT_DIR = Path(args.output).resolve()
        vb.OUT_DIR.mkdir(parents=True, exist_ok=True)

    results = [{"title": u, "url": u} for u in args.urls]
    with sync_playwright() as p:
        browser, ctx, page = vb.open_session(p)
        human = vb.Human(page)
        visited = vb.visit_sites(page, human, results, len(results), args.page_scrolls, "", args.login_wait)

    if not visited:
        sys.exit("수집된 페이지가 없습니다.")

    if vb.LAST_SKIPPED:
        print("건너뛴 사이트:")
        for t, u, why in vb.LAST_SKIPPED:
            print(f"  - {u} : {why}")

    out = vb.OUT_DIR / f"{datetime.now():%Y%m%d}_{args.name}.md"
    lines = [f"# {args.name}", "", f"- 수집 시각: {datetime.now():%Y-%m-%d %H:%M}", ""]
    for i, d in enumerate(visited, 1):
        loc, _ = vb.location_check(d, "")
        lines += [f"## {i}. {d['title']}", "", f"- 주소: {d['final_url']}", ""]
        if loc:
            lines += [f"- 본문 선택 지역: '{loc}' (질문 지역과 같은지 확인할 것)", ""]
        for t_i, rows in enumerate(d.get("tables", []), 1):
            lines += [f"**표 {t_i}**", "", "```text"] + [r[:220] for r in rows] + ["```", ""]
        lines += ["본문 발췌:", "", "```text", d["text"][:1500].replace("```", "'''"), "```", ""]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n완료: {out}")


if __name__ == "__main__":
    main()
