#!/usr/bin/env python3
"""
지정한 URL을 Chrome 창에서 차례로 방문해 스크롤하며 본문/표를 수집 (Google 검색 생략).
visible_browse.run_urls를 호출하는 얇은 래퍼입니다. 검색 모드와 같은 스키마(mode=urls)로 md·json을 저장하고
같은 최종 보고 블록을 출력합니다. 성공 0건이어도 저장하고 종료 코드 0입니다.

사용법:
    python visit_urls.py --name 주식일별추이 URL1 URL2 ...
"""

import argparse
import sys
from pathlib import Path

import evidence as ev
import visible_browse as vb


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--name", default="직접방문")
    ap.add_argument("--page-scrolls", type=ev.nonneg_int, default=3)
    ap.add_argument("--max-chars", type=ev.nonneg_int, default=ev.DEFAULT_MAX_CHARS, help="출처별 본문 저장 최대 글자 수 (0이면 전체)")
    ap.add_argument("--no-json", action="store_true", help="증거 JSON을 만들지 않고 md만 저장")
    ap.add_argument("--output", default="", help="결과 저장 폴더 (기본: 현재 작업 폴더)")
    ap.add_argument("--login-wait", type=ev.nonneg_int, default=300, help="로그인 필요 시 사용자를 기다리는 최대 초 (0이면 건너뜀)")
    ap.add_argument("--port", type=int, default=0, help="디버그 포트 고정(기본: 자동)")
    args = ap.parse_args(argv)
    if args.port:
        vb.set_requested_port(args.port)
    if args.output:
        vb.OUT_DIR = Path(args.output).resolve()
        vb.OUT_DIR.mkdir(parents=True, exist_ok=True)
    result = vb.run_urls(args.urls, args.name, args.page_scrolls, args.login_wait, args.max_chars, args.no_json)
    sys.exit(vb.emit(result))


if __name__ == "__main__":
    main()
