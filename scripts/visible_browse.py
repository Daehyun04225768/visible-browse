#!/usr/bin/env python3
"""
눈에 보이는 브라우저 웹 조사·증거 수집기 (Playwright + Chrome CDP) — 1.4.0

- 실제 Chrome 창을 띄우고(headed), 마우스 이동 / 타이핑 / 스크롤을 천천히 수행합니다.
- CDP 마우스 이벤트는 OS 커서를 움직이지 않으므로, 화면에 빨간 점(가상 커서)을 그려 보여줍니다.
- 수집만 합니다: 검색 결과(Google 순서 그대로), 방문한 페이지의 추출 텍스트·표·URL·게시일 후보·접근 시각·수집 상태.
  요약·분석·판정은 하지 않으며, 경고는 문자열 일치 같은 기계적 검사입니다(자료를 제외하거나 실패로 바꾸지 않음).

사용법:
    python visible_browse.py "이번 주 코스피 반도체 섹터"
    python visible_browse.py "생성AI 창업" --scrolls 6 --limit 8 --max-chars 0 --no-json

종료 코드: 0 증거 저장(검색 결과 0건 포함) · 1 Chrome·검색 페이지 접근 실패 · 2 Google 캡차(우회하지 않고 중단)
"""

import argparse
import json
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

for _stream in (sys.stdout, sys.stderr):  # cp949 콘솔에서도 특수문자(⚠ 등) 출력이 죽지 않게
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

import evidence as ev

VERSION = "1.4.0"

CURSOR_JS = """
(() => {
  if (window.__fakeCursor) return;
  const dot = document.createElement('div');
  dot.style.cssText = 'position:fixed;z-index:2147483647;width:22px;height:22px;'
    + 'margin:-11px 0 0 -11px;border-radius:50%;background:rgba(255,40,40,.85);'
    + 'border:2px solid #fff;box-shadow:0 0 8px rgba(0,0,0,.6);pointer-events:none;'
    + 'left:-50px;top:-50px;transition:left .02s linear, top .02s linear;';
  const attach = () => document.documentElement.appendChild(dot);
  if (document.documentElement) attach(); else addEventListener('DOMContentLoaded', attach);
  window.__fakeCursor = dot;
  addEventListener('mousemove', e => { dot.style.left = e.clientX + 'px'; dot.style.top = e.clientY + 'px'; }, true);
  addEventListener('mousedown', () => { dot.style.background = 'rgba(40,90,255,.9)'; }, true);
  addEventListener('mouseup', () => { dot.style.background = 'rgba(255,40,40,.85)'; }, true);
})();
"""


PROFILE_DIR = Path.home() / "chrome-visible-profile"  # 전용 프로필 (기존 프로필과 분리)
OUT_DIR = Path.cwd()  # 기본: 명령을 실행한 폴더(작업 폴더)에 저장
ACTIVE_FILE = PROFILE_DIR / "DevToolsActivePort"  # Chrome이 직접 쓰는 파일: 1행 포트, 2행 /devtools/browser/<id>
PID_FILE = PROFILE_DIR / "visible_browse.pid"  # macOS·Linux: 우리가 띄운 Chrome의 프로세스 그룹 기록
WIN_FLAGS = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

# 고정 포트는 사용자가 --port 또는 환경변수로 지정했을 때만 쓴다. 기본(0)은 Chrome이 빈 포트를 고른다.
REQUESTED_PORT = int(os.environ.get("VISIBLE_BROWSE_CDP_PORT") or 0)


def set_requested_port(port: int) -> None:
    global REQUESTED_PORT
    REQUESTED_PORT = port


def find_chrome():
    """Chrome 실행 파일 찾기: CHROME_PATH -> OS별 표준 위치 -> PATH."""
    env = os.environ.get("CHROME_PATH")
    if env and Path(env).exists():
        return env
    cands = []
    if sys.platform == "win32":
        for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            root = os.environ.get(var)
            if root:
                cands.append(str(Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"))
    elif sys.platform == "darwin":
        rel = Path("Google Chrome.app") / "Contents" / "MacOS" / "Google Chrome"
        cands += [str(Path("/Applications") / rel), str(Path.home() / "Applications" / rel)]
    for c in cands:
        if Path(c).exists():
            return c
    if sys.platform != "win32":
        for name in ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser"):
            found = shutil.which(name)
            if found:
                return found
    return None


def read_active():
    """프로필의 DevToolsActivePort에서 (포트, ws 경로)를 읽는다. 없으면 None."""
    try:
        lines = ACTIVE_FILE.read_text(encoding="utf-8").splitlines()
        return int(lines[0].strip()), lines[1].strip()
    except Exception:
        return None


def ws_if_mine():
    """DevToolsActivePort가 가리키는 포트의 응답이 '내 전용 프로필 Chrome'의 것일 때만 ws 주소를 돌려준다.
    다른 프로그램(D5 런처 등)이 같은 포트를 쓰고 있으면 ws 경로가 달라 None이 된다."""
    act = read_active()
    if not act:
        return None
    port, path = act
    try:
        raw = urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2).read()
        ws = json.loads(raw).get("webSocketDebuggerUrl", "")
    except Exception:
        return None
    if urlparse(ws).path != path:
        return None
    return f"ws://127.0.0.1:{port}{path}"


def port_open(port: int) -> bool:
    for host in ("127.0.0.1", "::1"):
        fam = socket.AF_INET6 if ":" in host else socket.AF_INET
        try:
            with socket.socket(fam) as s:
                s.settimeout(0.5)
                if s.connect_ex((host, port)) == 0:
                    return True
        except OSError:
            pass
    return False


def port_holder(port: int) -> str:
    """해당 포트를 쓰는 프로세스 이름과 PID(알 수 없으면 빈 문자열)."""
    try:
        if sys.platform == "win32":
            ps = (f"Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | "
                  "ForEach-Object { $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue; "
                  "'{0} (PID {1})' -f $p.ProcessName, $_.OwningProcess } | Select-Object -Unique")
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=15)
        else:
            r = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True, timeout=10)
        return ", ".join(x.strip() for x in r.stdout.strip().splitlines() if x.strip())
    except Exception:
        return ""


def clean_profile_state() -> None:
    """프로필의 '비정상 종료' 표시를 지워 '페이지를 복원하시겠습니까?' 창이 뜨지 않게 한다.
    Chrome이 꺼져 있을 때(새로 실행하기 직전)만 호출한다."""
    prefs = PROFILE_DIR / "Default" / "Preferences"
    try:
        data = json.loads(prefs.read_text(encoding="utf-8"))
        prof = data.setdefault("profile", {})
        prof["exit_type"] = "Normal"
        prof["exited_cleanly"] = True
        prefs.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass  # 프로필이 아직 없거나 읽을 수 없으면 무시


def kill_debug_chrome() -> None:
    """우리 전용 프로필(chrome-visible-profile)로 뜬 Chrome만 종료한다. 사용자의 일반 Chrome은 건드리지 않는다."""
    old = read_active()
    if sys.platform == "win32":
        ps = (
            "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
            f"Where-Object {{ $_.CommandLine -like '*{PROFILE_DIR.name}*' }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=30)
        except Exception:
            pass
    else:
        try:  # 우리가 띄운 프로세스 그룹 종료
            os.killpg(int(PID_FILE.read_text().strip()), signal.SIGKILL)
        except Exception:
            pass
        try:  # 기록이 없거나 남은 프로세스: 전용 프로필 경로가 명령줄에 있는 것만
            subprocess.run(["pkill", "-9", "-f", f"user-data-dir={PROFILE_DIR}"], capture_output=True, timeout=10)
        except Exception:
            pass
    if old:
        for _ in range(20):
            if not port_open(old[0]):
                break
            time.sleep(0.5)
    for f in (ACTIVE_FILE, PID_FILE):
        try:
            f.unlink()
        except OSError:
            pass
    time.sleep(1.0)


def launch_chrome() -> str:
    """전용 프로필로 Chrome을 새로 실행하고 ws 주소를 돌려준다.
    포트는 Chrome이 고르며(0), 실행 전에 남은 DevToolsActivePort는 지운다."""
    chrome = find_chrome()
    if not chrome:
        sys.exit("Chrome을 찾지 못했습니다. Chrome을 설치하거나 환경변수 CHROME_PATH에 실행 파일 경로를 지정하세요.")
    PROFILE_DIR.mkdir(exist_ok=True)
    clean_profile_state()
    try:
        ACTIVE_FILE.unlink()
    except OSError:
        pass
    cmd = [
        chrome,
        f"--remote-debugging-port={REQUESTED_PORT}",
        f"--user-data-dir={PROFILE_DIR}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-session-crashed-bubble",
        "--hide-crash-restore-bubble",
        "--noerrdialogs",
        "--disable-infobars",
        "--window-size=1280,900",
        "--window-position=60,40",
    ]
    if sys.platform == "darwin":
        cmd.append("--use-mock-keychain")
    elif sys.platform.startswith("linux"):
        cmd.append("--password-store=basic")
        if (hasattr(os, "geteuid") and os.geteuid() == 0) or Path("/.dockerenv").exists():
            cmd.append("--no-sandbox")
    cmd.append("about:blank")
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    if sys.platform == "win32":
        try:  # 부모의 작업 그룹(Job)이 종료될 때 같이 죽지 않도록 분리 시도
            subprocess.Popen(cmd, creationflags=WIN_FLAGS | 0x01000000, **quiet)  # CREATE_BREAKAWAY_FROM_JOB
        except OSError:
            subprocess.Popen(cmd, creationflags=WIN_FLAGS, **quiet)
    else:
        proc = subprocess.Popen(cmd, start_new_session=True, **quiet)
        try:
            PID_FILE.write_text(str(proc.pid))
        except OSError:
            pass
    for _ in range(60):  # 최대 30초
        ws = ws_if_mine()
        if ws:
            return ws
        time.sleep(0.5)
    msg = "Chrome 디버그 연결이 준비되지 않았습니다(30초)."
    if REQUESTED_PORT:
        who = port_holder(REQUESTED_PORT)
        msg += f" 지정한 포트 {REQUESTED_PORT}를 쓰는 프로세스: {who or '확인 불가'}."
    sys.exit(msg + " `--doctor`로 상태를 확인하세요.")


def ensure_chrome() -> str:
    """내 전용 프로필 Chrome이 살아 있으면 재사용하고, 아니면 정리 후 새로 실행. ws 주소를 돌려준다."""
    ws = ws_if_mine()
    if ws and (not REQUESTED_PORT or read_active()[0] == REQUESTED_PORT):
        return ws
    kill_debug_chrome()  # 우리 전용 프로필 Chrome만 정리된다
    if REQUESTED_PORT and port_open(REQUESTED_PORT):
        who = port_holder(REQUESTED_PORT)
        sys.exit(f"포트 {REQUESTED_PORT}는 다른 프로그램이 사용 중입니다: {who or '확인 불가'}. "
                 "다른 앱에는 연결하지 않습니다. 해당 프로그램을 종료하거나 --port를 바꾸세요.")
    return launch_chrome()


def hard_restart_chrome() -> str:
    kill_debug_chrome()
    return launch_chrome()


def open_session(p):
    """Chrome에 연결해 새 탭으로 동작을 점검한다. 먹통/오류면 Chrome을 다시 시작해 한 번 복구한다."""
    for attempt in (1, 2):
        ws = ensure_chrome() if attempt == 1 else hard_restart_chrome()
        try:
            browser = p.chromium.connect_over_cdp(ws, timeout=15000)
            ctx = browser.contexts[0] if browser.contexts else browser.new_context()
            ctx.add_init_script(CURSOR_JS)
            page = ctx.new_page()
            page.goto("about:blank", timeout=10000)
            if page.evaluate("1 + 1") != 2:
                raise RuntimeError("탭이 응답하지 않음")
            for old in list(ctx.pages):  # 이전 실행에서 남은 먹통/빈 탭 정리 (전용 프로필 한정)
                if old != page:
                    try:
                        old.close()
                    except Exception:
                        pass
            page.bring_to_front()
            return browser, ctx, page
        except Exception as e:
            note = "Chrome을 다시 시작합니다" if attempt == 1 else "복구 실패"
            print(f"   Chrome 점검 실패({type(e).__name__}): {note}")
    sys.exit("Chrome을 정상 상태로 만들지 못했습니다.")


def doctor() -> None:
    """환경 점검: 연결 상대가 내 Chrome인지까지 확인한다."""
    import platform
    print(f"OS: {platform.platform()}")
    print(f"Python: {sys.version.split()[0]}")
    try:
        from importlib.metadata import version
        print(f"playwright: {version('playwright')}")
    except Exception:
        print("playwright: 설치 확인 불가")
    chrome = find_chrome()
    print(f"Chrome 경로: {chrome or '찾지 못함 (CHROME_PATH 지정 필요)'}")
    print(f"프로필 경로: {PROFILE_DIR} ({'있음' if PROFILE_DIR.exists() else '없음'})")
    act = read_active()
    print(f"DevToolsActivePort: {act if act else '없음 (Chrome 미실행 또는 정리됨)'}")
    print(f"요청 포트: {REQUESTED_PORT or '자동(0)'}")
    ports = {9222}
    if act:
        ports.add(act[0])
    if REQUESTED_PORT:
        ports.add(REQUESTED_PORT)
    for pt in sorted(ports):
        if port_open(pt):
            print(f"포트 {pt}: 사용 중 - {port_holder(pt) or '프로세스 확인 불가'}")
        else:
            print(f"포트 {pt}: 비어 있음")
    ws = ws_if_mine()
    print(f"내 Chrome 연결 가능: {('예 ' + ws) if ws else '아니오(실행 중이 아니거나 포트를 다른 프로그램이 점유)'}")
    if chrome:
        try:
            with sync_playwright() as p:
                browser, ctx, page = open_session(p)
                print(f"연결 테스트: 성공 (Browser {browser.version})")
                print(f"  실제 연결: {read_active()}")
        except SystemExit as e:
            print(f"연결 테스트: 실패 - {e}")
        except Exception as e:
            print(f"연결 테스트: 실패 - {type(e).__name__}")


def _activate_other_os() -> None:
    """macOS·Linux: Chrome 창을 앞으로(실패해도 무시)."""
    try:
        if sys.platform == "darwin":
            subprocess.run(["osascript", "-e", 'tell application "Google Chrome" to activate'], capture_output=True, timeout=5)
        elif shutil.which("wmctrl"):
            subprocess.run(["wmctrl", "-xa", "chrome"], capture_output=True, timeout=5)
    except Exception:
        pass


def focus_window(page) -> None:
    """Chrome 창을 화면 맨 앞으로 가져온다(Windows는 ctypes, macOS·Linux는 osascript/wmctrl). 다른 앱 뒤에 가려져 안 보이는 문제 방지.
    탭 제목에 임시 표식을 넣어 우리 Chrome 창을 찾고, 최소화 해제 + 최상위 전환 + 포커스를 시도한다."""
    if sys.platform != "win32":
        _activate_other_os()
        return
    try:
        import ctypes
        from ctypes import wintypes

        marker = f"VBROWSE-{random.randint(100000, 999999)}"
        old_title = page.title()
        page.evaluate(f"document.title = {json.dumps(marker)}")
        time.sleep(0.3)

        user32 = ctypes.windll.user32
        found = []
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            if user32.IsWindowVisible(hwnd):
                n = user32.GetWindowTextLengthW(hwnd)
                if n:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, buf, n + 1)
                    if marker in buf.value:
                        found.append(hwnd)
            return True

        user32.EnumWindows(enum_proc(_cb), 0)
        page.evaluate(f"document.title = {json.dumps(old_title)}")
        if not found:
            return
        hwnd = found[0]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.keybd_event(0x12, 0, 0, 0)  # ALT 눌렀다 떼기: 포그라운드 잠금 완화
        user32.keybd_event(0x12, 0, 2, 0)
        flags = 0x0001 | 0x0002 | 0x0040  # NOSIZE | NOMOVE | SHOWWINDOW
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags)  # HWND_TOPMOST
        user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, flags)  # HWND_NOTOPMOST (맨 앞 유지, 고정 해제)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass  # 포커스 실패는 수집에 영향 없음


class Human:
    """마우스/키보드/스크롤을 사람처럼 천천히 수행."""

    def __init__(self, page):
        self.page = page
        self.x, self.y = 200.0, 200.0

    def move_to(self, x: float, y: float) -> None:
        steps = random.randint(25, 40)
        for i in range(1, steps + 1):
            t = i / steps
            ease = t * t * (3 - 2 * t)  # smoothstep
            nx = self.x + (x - self.x) * ease + random.uniform(-1.2, 1.2)
            ny = self.y + (y - self.y) * ease + random.uniform(-1.2, 1.2)
            self.page.mouse.move(nx, ny)
            time.sleep(0.012)
        self.page.mouse.move(x, y)
        self.x, self.y = x, y

    def click_locator(self, locator) -> None:
        box = locator.bounding_box()
        if not box:
            raise RuntimeError("클릭할 요소의 위치를 찾지 못했습니다.")
        tx = box["x"] + box["width"] / 2 + random.uniform(-4, 4)
        ty = box["y"] + box["height"] / 2 + random.uniform(-3, 3)
        self.move_to(tx, ty)
        time.sleep(0.25)
        self.page.mouse.down()
        time.sleep(0.08)
        self.page.mouse.up()

    def type_text(self, text: str) -> None:
        for ch in text:
            self.page.keyboard.type(ch)
            time.sleep(random.uniform(0.05, 0.14))

    def scroll(self, total: int, step: int = 70) -> None:
        done = 0
        while done < total:
            self.page.mouse.wheel(0, step)
            done += step
            time.sleep(0.03)


def inject_cursor(page) -> None:
    """가상 커서 주입. add_init_script가 기본 경로이므로 실패해도 무시."""
    try:
        page.evaluate(CURSOR_JS)
    except Exception:
        pass


def page_blocked(page) -> bool:
    try:
        text = page.inner_text("body", timeout=3000)[:4000]
    except Exception:
        text = ""
    return "unusual traffic" in text or "비정상적인 트래픽" in text or "recaptcha" in page.url


SKIP_HOSTS = ("play.google.com", "google.com", "www.google.com", "accounts.google.com")

# 본문 추출: 링크 비율이 낮고 글이 많은 컨테이너를 점수로 선택 -> 광고/메뉴 제거 ->
# 화면 밖에 렌더링해서 innerText로 줄바꿈 보존 -> 표는 별도 수집
EXTRACT_JS = r"""
() => {
  const NOISE = 'script,style,noscript,nav,header,footer,aside,form,iframe,svg,button,select,'
    + '[role=navigation],[role=banner],[role=complementary],[aria-hidden=true],'
    + '[class*=cookie],[id*=cookie],[class*=consent],[class*=popup],[class*=modal],'
    + '[class*=advert],[id*=advert],[class*=-ad-],[class*=_ad_],[class*=sidebar],[class*=breadcrumb],'
    + '[class*=related],[class*=recommend],[class*=popular],[class*=ranking],[class*=comment],'
    + '[class*=share],[class*=sns],[class*=ticker],[class*=breaking],[class*=reporter-other]';
  const linkLen = el => [...el.querySelectorAll('a')].reduce((n, a) => n + (a.textContent || '').trim().length, 0);

  // 1순위: 기사 본문을 가리키는 전용 컨테이너(있으면 점수 계산보다 우선)
  const ART = '[itemprop=articleBody],#articleBody,#article-view-content-div,#newsct_article,#dic_area,'
    + '[class*=article-body],[class*=article_body],[class*=articleBody],[id*=article-body],[id*=article_body],'
    + '[class*=news_body],[class*=newsBody],[class*=news_text],[class*=view_con],[class*=view-content]';
  const artEls = [...document.querySelectorAll(ART)]
    .map(el => ({el, t: (el.textContent || '').trim().length}))
    .filter(c => c.t > 300).sort((a, b) => b.t - a.t);

  const cands = [...document.querySelectorAll('article,main,[role=main],section,div')].slice(0, 2500)
    .map(el => { const t = (el.textContent || '').trim().length; return {el, t, p: t - 2 * linkLen(el)}; })
    .filter(c => c.t > 200);
  let best = document.body;
  let basis = 'body_fallback';
  if (artEls.length) {
    best = artEls[0].el; basis = 'article_selector';
  } else if (cands.length) {
    const max = Math.max(...cands.map(c => c.p));
    if (max > 0) {
      best = cands.filter(c => c.p >= 0.85 * max).sort((a, b) => a.t - b.t)[0].el; basis = 'link_ratio_score';
    }
  }

  const render = el => {
    const box = document.createElement('div');
    box.style.cssText = 'position:absolute;left:-99999px;top:0;width:900px;';
    const clone = el.cloneNode(true);
    clone.querySelectorAll(NOISE).forEach(e => e.remove());
    box.appendChild(clone);
    document.body.appendChild(box);
    const raw = clone.innerText || '';
    box.remove();
    const out = [], seen = new Set();
    for (const r of raw.split('\n')) {
      const l = r.replace(/\s+/g, ' ').trim();
      if (l.length < 2 || seen.has(l)) continue;
      seen.add(l); out.push(l);
    }
    return out;
  };
  let lines = render(best);
  // 선택한 컨테이너가 비었으면(로그인 창 등을 잘못 고른 경우) body 전체로 재시도
  if (lines.join('').length < 80 && best !== document.body) {
    best = document.body; basis = 'body_fallback';
    lines = render(best);
  }

  // 본문 컨테이너를 찾았으면 그 안의 표만 수집(게시판/사이드 표 제외)
  const tableRoot = best === document.body ? document : best;
  const tables = [...tableRoot.querySelectorAll('table')].map(t =>
    [...t.querySelectorAll('tr')].slice(0, 15).map(r =>
      [...r.children].map(c => (c.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean).join(' | ')
    ).filter(Boolean)
  ).filter(rows => rows.length >= 3).slice(0, 3);

  const scope = best.querySelectorAll('h1,h2,h3').length ? best : document;
  const heads = [...scope.querySelectorAll('h1,h2,h3')].map(h => (h.innerText || '').trim()).filter(Boolean).slice(0, 10);
  const meta = (document.querySelector('meta[name=description]') || document.querySelector('meta[property="og:description"]') || {}).content || '';
  return {
    title: document.title, meta: meta, heads: heads, tables: tables,
    container: best.tagName.toLowerCase() + (best.id ? '#' + best.id : ''),
    container_basis: basis, table_count: tables.length,
    text: lines.join('\n'),
  };
}
"""


# ---- 로그인/구독 장벽 처리 ----
GATE_PATTERNS = (
    "구독자 전용", "프리미엄 구독", "로그인이 필요", "로그인 후", "로그인하세요", "로그인 하세요",
    "로그인해 주세요", "로그인해주세요", "회원 전용", "멤버십 전용", "유료 회원", "유료 콘텐츠",
    "본인인증", "성인인증", "sign in to", "log in to", "subscribe to",
)

GATE_OVERLAY_JS = r"""
(msg) => {
  if (document.getElementById('__vb_gate')) return;
  const d = document.createElement('div');
  d.id = '__vb_gate';
  d.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;background:#1f2937;color:#fff;'
    + 'padding:14px 20px;font:15px sans-serif;display:flex;gap:14px;align-items:center;'
    + 'box-shadow:0 2px 12px rgba(0,0,0,.5)';
  const t = document.createElement('span'); t.textContent = msg; t.style.flex = '1';
  const mk = (label, color, val) => {
    const b = document.createElement('button'); b.textContent = label;
    b.style.cssText = 'padding:8px 16px;border:0;border-radius:6px;font-size:15px;cursor:pointer;color:#fff;background:' + color;
    b.onclick = () => { window.__vbChoose(val); };
    return b;
  };
  d.append(t, mk('로그인 완료 - 이어서 수집', '#2563eb', 'done'), mk('로그인 안 함 - 다음 사이트로', '#6b7280', 'skip'));
  document.documentElement.appendChild(d);
}
"""

GATE_STATE = {"v": None}


def detect_gate(page, data) -> str:
    """로그인/구독이 필요해 본문을 못 읽은 페이지면 사유를, 아니면 빈 문자열을 돌려준다."""
    text = data.get("text", "")
    if len(text) >= 900:
        return ""
    low = (data.get("title", "") + "\n" + text).lower()
    hit = next((p for p in GATE_PATTERNS if p.lower() in low), "")
    if hit:
        return f"'{hit}' 문구"
    try:
        if page.locator("input[type=password]:visible").count() > 0:
            return "로그인 입력창"
    except Exception:
        pass
    return ""


def wait_for_user_login(page, reason: str, timeout_s: int) -> str:
    """로그인 창을 사용자에게 보이고 선택을 기다린다. 반환: 'done' | 'skip' | 'timeout'."""
    GATE_STATE["v"] = None
    focus_window(page)
    msg = f"이 페이지는 로그인/구독이 필요합니다 ({reason}). 로그인한 뒤 [로그인 완료]를, 로그인하지 않으려면 [로그인 안 함]을 누르세요."
    print(f"     로그인 필요({reason}): 창에서 로그인하거나 [로그인 안 함]을 누르세요 (최대 {timeout_s}초 대기)")
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if GATE_STATE["v"]:
            return GATE_STATE["v"]
        try:
            page.evaluate(GATE_OVERLAY_JS, msg)  # 이동으로 사라졌으면 다시 표시
            page.wait_for_timeout(1000)
        except PlaywrightError:
            page.wait_for_timeout(1000)  # 페이지 전환 중
    return "timeout"




def collect_page(page, human, page_scrolls: int) -> dict:
    human.move_to(640, 420)
    for _ in range(page_scrolls):
        human.scroll(380)
        time.sleep(random.uniform(0.7, 1.4))
    try:
        page.wait_for_load_state("networkidle", timeout=5000)  # SPA 데이터 로딩 대기
    except PlaywrightTimeout:
        pass
    try:
        page.evaluate("document.getElementById('__vb_gate') && document.getElementById('__vb_gate').remove()")
    except Exception:
        pass
    data = page.evaluate(EXTRACT_JS)
    data["final_url"] = page.url
    return data


BOT_PATTERNS = (
    "just a moment", "checking your browser", "verify you are human", "verifying you are human",
    "attention required", "enable javascript and cookies", "ddos protection", "are you a robot",
    "access denied", "request blocked", "ray id", "cloudflare", "captcha", "security check",
    "보안 검증", "보안 확인", "사람인지 확인", "로봇이 아닙니다", "비정상적인 접근", "비정상적인 트래픽", "접근이 차단",
)


def detect_bot_block(data: dict) -> str:
    """Cloudflare·보안 검증·봇 차단 페이지면 해당 문구를, 아니면 빈 문자열을 돌려준다(본문이 짧은 페이지만 판정)."""
    text = data.get("text", "")
    if len(text) >= 1500:
        return ""
    low = (data.get("title", "") + "\n" + text).lower()
    return next((p for p in BOT_PATTERNS if p in low), "")


EXTRACTION_NORMALIZATION = ["whitespace_collapsed", "lines_under_2_chars_dropped", "duplicate_lines_removed", "noise_selectors_removed"]
WEEKDAYS = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def extraction_record(data: dict) -> dict:
    """추출 방식 기록(어떤 컨테이너에서 어떤 정리를 거쳐 얻은 텍스트인지)."""
    return {"schema_version": ev.EXTRACTION_SCHEMA_VERSION, "method": "container innerText",
            "container": data.get("container", ""), "container_basis": data.get("container_basis", "none"),
            "normalization": list(EXTRACTION_NORMALIZATION), "tables_extracted_separately": True,
            "table_count": len(data.get("tables", [])), "table_caps": {"max_tables": 3, "max_rows": 15}, "headings_cap": 10}


def gate_phrase_hit(data: dict) -> bool:
    """제목·본문에 로그인/구독 안내 문구가 있는지(문자열 일치). 본문이 충분히 길면 수집은 계속하고 '부분'으로만 기록한다."""
    low = (data.get("title", "") + "\n" + data.get("text", "")).lower()
    return any(p.lower() in low for p in GATE_PATTERNS)


def visit_page(page, human, url: str, page_scrolls: int, login_wait: int = 300) -> dict:
    """URL 하나를 방문해 증거 재료를 모은다. 판정은 ev.classify_page가 한다(예외는 access_error로 기록)."""
    info = {"requested_url": url, "final_url": url, "accessed_at": now_iso(), "nav_error": None, "host_blocked": False,
            "bot_phrase": "", "gate_failed": False, "gate_phrase": False, "load_timeout": False, "detail": None, "data": None}
    try:
        for attempt in (1, 2):
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                break
            except Exception as ge:
                # 직전 사이트의 차단·인증서 오류 페이지가 남아 있으면 이동이 끼어들기로 실패한다: 잠시 기다린 뒤 한 번만 재시도
                if attempt == 1 and "interrupted by another navigation" in str(ge):
                    time.sleep(3)
                    continue
                raise
        try:
            page.wait_for_load_state("load", timeout=8000)
        except PlaywrightTimeout:
            info["load_timeout"] = True
        info["final_url"] = page.url
        host = urlparse(page.url).hostname or ""
        if host in SKIP_HOSTS:
            info["host_blocked"] = True
            info["detail"] = f"검색 엔진 주소로 이동됨({host})"
            return info
        inject_cursor(page)
        time.sleep(1.0)
        data = collect_page(page, human, page_scrolls)
        info["data"] = data
        bot = detect_bot_block(data)
        if bot:
            info["bot_phrase"] = bot
            return info
        reason = detect_gate(page, data)
        if reason:
            gate_url = page.url
            choice = wait_for_user_login(page, reason, login_wait) if login_wait > 0 else "skip"
            if choice != "done":
                info["gate_failed"] = True
                info["detail"] = f"로그인/구독 필요({reason}) - " + ("사용자가 로그인 안 함" if choice == "skip" else "대기 시간 초과")
                return info
            print("     로그인 완료 확인: 원래 페이지를 다시 열어 수집합니다")
            page.goto(gate_url, wait_until="domcontentloaded", timeout=25000)
            try:
                page.wait_for_load_state("load", timeout=8000)
            except PlaywrightTimeout:
                info["load_timeout"] = True
            inject_cursor(page)
            data = collect_page(page, human, max(2, page_scrolls // 2))
            info["data"] = data
            if detect_gate(page, data):
                info["gate_failed"] = True
                info["detail"] = "로그인 후에도 본문을 읽지 못함"
                return info
            info["final_url"] = page.url
        info["gate_phrase"] = gate_phrase_hit(data)
    except Exception as e:  # 사이트 하나 실패해도 계속 진행
        msg = (str(e).splitlines() or [type(e).__name__])[0]
        m = re.search(r"net::\w+", msg)
        info["nav_error"] = m.group(0) if m else msg[:80]
        info["detail"] = "오류 " + info["nav_error"]
        time.sleep(3)  # 차단·인증서 오류 페이지가 정리될 때까지 대기(바로 이동하면 연쇄 실패)
    return info


def build_source(sid: str, rank, input_index, info: dict, qc: dict, max_chars: int) -> dict:
    """방문 결과를 증거 레코드로 만든다. 경고는 문자열 일치 같은 기계적 검사이며 자료를 제외하거나 실패로 바꾸지 않는다."""
    data = info.get("data") or {}
    text = data.get("text", "")
    title, meta, heads = data.get("title", ""), data.get("meta", ""), list(data.get("heads", []))
    st = ev.classify_page(nav_error=info["nav_error"], host_blocked=info["host_blocked"], bot_phrase=info["bot_phrase"],
                          gate_failed=info["gate_failed"], text_len=len(text), gate_phrase=info["gate_phrase"],
                          load_timeout=info["load_timeout"])
    detail = None
    if st["failure"] == "bot_block":
        detail = f"봇·보안 검증 문구 '{info['bot_phrase']}'"
    elif st["failure"] == "empty_body":
        detail = "추출 본문 0자"
    elif st["failure"]:
        detail = info.get("detail")
    saved, orig, n, trunc = ev.truncate_body(text, max_chars)
    final_url = info["final_url"]
    pub, oth = ev.extract_date_candidates(title, final_url, meta, heads, saved, qc["query_year"], qc["system_year"])
    counts = ev.query_term_counts(qc["terms"], title, meta, " ".join(heads), saved)
    reg = region_evidence(data, qc["executed"]) if data else None
    warnings = []
    if st["status"] != "failed":
        warnings = ev.build_warnings(len(text), counts, ev.date_candidate_warning(pub + oth, qc["target"]), reg)
    return ev.make_source(sid, rank, input_index, info["requested_url"], final_url, info["accessed_at"], st, detail,
                          title, meta, heads, pub, oth, reg, counts, warnings, extraction_record(data),
                          {"original_chars": orig, "saved_chars": n, "truncated": trunc, "text": saved},
                          [list(t) for t in data.get("tables", [])])


def collect_sources(page, human, targets: list, visit: int, page_scrolls: int, qc: dict,
                    login_wait: int = 300, max_chars: int = ev.DEFAULT_MAX_CHARS) -> list:
    """목록 순서 그대로 방문한다(재정렬·제외 없음). 수집 성공(부분 포함)이 visit개가 될 때까지 시도하고, 실패도 모두 기록한다."""
    sources, done = [], 0
    try:
        page.expose_function("__vbChoose", lambda c: GATE_STATE.update(v=c))
    except Exception:
        pass  # 이미 등록됨
    focus_window(page)
    for n, t in enumerate(targets, 1):
        if done >= visit:
            break
        print(f"5-{n}) 방문: {(t.get('title') or t['url'])[:40]}")
        info = visit_page(page, human, t["url"], page_scrolls, login_wait)
        src = build_source(f"S{len(sources) + 1}", t.get("rank"), t.get("input_index"), info, qc, max_chars)
        sources.append(src)
        if src["failure"]:
            print(f"     수집 실패: {src['failure']['code']} - {src['failure']['detail']}")
        else:
            done += 1
            print(f"     수집 {'완료' if src['status'] == 'success' else '(부분)'}: {src['final_url'][:70]}")
    return sources



YEAR_RE = re.compile(r"(?<!\d)(20[0-3]\d)(?!\d)")
MD_RE = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일")


WEEK_RE = re.compile(r"이번\s*주(?:간)?|금주")
RANGE_RE = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일\s*(?:[~\-–]|부터)\s*(?:(\d{1,2})\s*월\s*)?(\d{1,2})\s*일")


def week_range(today: date):
    """'이번 주' 범위. 평일이면 그 주 월요일~오늘(아직 오지 않은 날짜는 넣지 않는다, 월요일이면 그날 하루),
    토·일이면 방금 끝난 주의 월요일~금요일. 자료가 부족해도 이전 주나 미래 날짜로 임의 확대하지 않는다."""
    mon = today - timedelta(days=today.weekday())
    if today.weekday() >= 5:
        return mon, mon + timedelta(days=4)
    return mon, today


def _range_text(a: date, b: date) -> str:
    if a == b:
        return f"{a.year}년 {a.month}월 {a.day}일"
    return f"{a.year}년 {a.month}월 {a.day}일 ~ {b.month}월 {b.day}일"


def normalize_relative(query: str, today: date) -> str:
    """'이번 주/금주'를 실제 날짜(범위)로 바꾼다(모델이 날짜를 직접 계산하면 틀리므로 스크립트가 시스템 날짜로 변환).
    범위가 하루뿐이면(월요일) 단일 날짜로 바꾼다."""
    if not WEEK_RE.search(query):
        return query
    a, b = week_range(today)
    return WEEK_RE.sub(_range_text(a, b), query, count=1)


def parse_target(query: str, year: int):
    """검색어에서 요청 날짜(월/일)를 읽는다. 기간(11월 23일 ~ 11월 27일)이면 (시작, 끝). 없으면 None."""
    ym = re.search(r"(?<!\d)(20[0-3]\d)\s*년", query)
    if ym:
        year = int(ym.group(1))  # 검색어에 연도가 있으면 그 연도를 쓴다(현재 연도로 덮어쓰지 않는다)
    r = RANGE_RE.search(query)
    if r:
        try:
            m1, d1, m2, d2 = int(r.group(1)), int(r.group(2)), int(r.group(3) or r.group(1)), int(r.group(4))
            return (date(year, m1, d1), date(year, m2, d2))
        except ValueError:
            pass
    m = MD_RE.search(query)
    if not m:
        return None
    try:
        return date(year, int(m.group(1)), int(m.group(2)))
    except ValueError:
        return None


REGION_SHORT = ("서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "경기", "강원",
                "충북", "충남", "전북", "전남", "경북", "경남", "제주")
REGION_LONG = ("서울특별시", "부산광역시", "대구광역시", "인천광역시", "광주광역시", "대전광역시", "울산광역시",
               "세종특별자치시", "경기도", "강원특별자치도", "강원도", "충청북도", "충청남도", "전북특별자치도",
               "전라북도", "전라남도", "경상북도", "경상남도", "제주특별자치도")
LOCATION_LINE_RE = re.compile(
    r"^(?:" + "|".join(REGION_LONG) + r")\s+\S+[시군구](?:\s+\S+)?$")


def region_of(text: str):
    """문자열에서 시·도 약칭(서울, 대구 ...)을 찾는다. 없으면 None."""
    for short in REGION_SHORT:
        if short in text:
            return short
    for long, short in (("충청북도", "충북"), ("충청남도", "충남"), ("전라북도", "전북"), ("전라남도", "전남"),
                        ("경상북도", "경북"), ("경상남도", "경남")):
        if long in text:
            return short
    return None


def region_evidence(data: dict, query: str):
    """본문 앞부분에 '선택된 지역' 줄(예: 서울특별시 동작구 신대방제2동)이 있으면 그 줄과 위치를 기록한다.
    검색어의 지역과 다르면 differs=True(W-REGION 경고 재료). 줄이 없으면 None."""
    for i, line in enumerate(data.get("text", "").splitlines()[:60], 1):
        s = line.strip()
        if len(s) <= 40 and LOCATION_LINE_RE.match(s):
            want, have = region_of(query), region_of(s)
            return {"selected_region": s, "query_region": want, "line": i, "text": s,
                    "differs": bool(want and have and want != have)}
    return None


def prepare_query(query: str, today: date) -> dict:
    """'이번 주'를 시스템 날짜로 바꾸고 연도가 없으면 붙인다. 변환은 모두 기록하고, 검색어의 다른 부분은 건드리지 않는다."""
    conversions, executed = [], query
    m = WEEK_RE.search(query)
    if m:
        a, b = week_range(today)
        to = _range_text(a, b)
        executed = WEEK_RE.sub(to, query, count=1)
        conversions.append({"type": "relative_date", "from": m.group(0), "to": to, "basis": "system_date",
                            "system_date": today.isoformat(), "weekday": WEEKDAYS[today.weekday()]})
    if not YEAR_RE.search(executed):
        executed = f"{today.year}년 {executed}"
        conversions.append({"type": "year_prefix", "to": f"{today.year}년", "basis": "system_year"})
    return {"user": query, "executed": executed, "conversions": conversions, "terms": ev.query_terms(executed)}


def query_context(qi: dict, today: date) -> dict:
    ym = re.search(r"(?<!\d)(20[0-3]\d)\s*년", qi["user"])
    return {"terms": qi["terms"], "executed": qi["executed"], "query_year": int(ym.group(1)) if ym else None,
            "system_year": today.year, "target": parse_target(qi["executed"], today.year)}


def search_google(page, human, query: str, scrolls: int, limit: int) -> dict:
    """Google 검색 후 결과를 Google 순서 그대로 읽는다. 반환 status: ok | zero | captcha | fail."""
    try:
        print("1) Google 접속")
        page.goto("https://www.google.com/?hl=ko", wait_until="load")
        if page_blocked(page):
            return {"status": "captcha"}
        focus_window(page)
        inject_cursor(page)
        time.sleep(1.0)
        print("2) 검색창 클릭 후 타이핑")
        box = page.locator("textarea[name='q'], input[name='q']").first
        human.click_locator(box)
        human.type_text(query)
        time.sleep(0.5)
        page.keyboard.press("Enter")
        # 검색 후 추가 이동이 있을 수 있으므로 '결과가 실제로 뜰 때까지' 기다린다.
        try:
            page.wait_for_selector("a:has(h3), #search a:has(h3), #rso a[href]", state="attached", timeout=40000)
        except PlaywrightTimeout:
            if page_blocked(page):
                return {"status": "captcha"}
            phrase = ev.zero_results_phrase(_body_text(page))
            if phrase:
                return {"status": "zero", "results": [], "zero_phrase": phrase}
            return {"status": "fail", "detail": f"검색 결과 영역을 찾지 못했습니다. 현재 URL: {page.url}"}
        inject_cursor(page)
        time.sleep(1.0)
        print(f"3) 결과 페이지 스크롤 ({scrolls}회)")
        human.move_to(640, 450)
        for i in range(scrolls):
            human.scroll(420)
            print(f"   스크롤 {i + 1}/{scrolls}")
            time.sleep(random.uniform(0.8, 1.6))
        print("4) 결과 수집")
        rows = page.eval_on_selector_all(
            "a:has(h3)",
            "els => els.map(a => ({title: a.querySelector('h3').innerText, url: a.href, "
            "display: ((a.querySelector('cite') || {}).innerText || '').split('\\n')[0]}))",
        )
    except PlaywrightError as e:
        if page_blocked(page):
            return {"status": "captcha"}
        return {"status": "fail", "detail": (str(e).splitlines() or [type(e).__name__])[0][:120]}
    seen, results = set(), []
    for r in rows:  # Google 순서 그대로, 같은 주소만 한 번으로
        if r["url"] not in seen and r["title"].strip():
            seen.add(r["url"])
            results.append({"rank": len(results) + 1, "title": r["title"], "display": r["display"], "url": r["url"]})
    results = results[:limit]
    if not results:
        phrase = ev.zero_results_phrase(_body_text(page))
        if phrase:
            return {"status": "zero", "results": [], "zero_phrase": phrase}
        return {"status": "fail", "detail": "검색 결과 영역은 있으나 결과를 읽지 못했습니다."}
    human.move_to(640, 200)
    page.mouse.wheel(0, -5000)
    return {"status": "ok", "results": results}


def _body_text(page) -> str:
    try:
        return page.inner_text("body", timeout=3000)
    except Exception:
        return ""


def finish_evidence(mode: str, qi: dict, name, started: str, settings: dict, search: dict, results: list,
                    sources: list, no_json: bool, stem: str, out_dir=None) -> dict:
    """증거 구조를 만들어 md(+json)를 저장하고 최종 보고 블록을 돌려준다(브라우저 없이 시험할 수 있다)."""
    json_name = None if no_json else f"{stem}.json"
    e = ev.build_evidence(mode, qi, name, started, now_iso(), settings, search, results, sources, VERSION,
                          f"{stem}.md", json_name)
    out = ev.write_files(e, out_dir or OUT_DIR, stem, no_json)
    return {"code": 0, "block": out["block"], "md": out["md"], "json": out["json"]}


def run(query: str, scrolls: int, limit: int, visit: int, page_scrolls: int, login_wait: int = 300,
        max_chars: int = ev.DEFAULT_MAX_CHARS, no_json: bool = False) -> dict:
    """검색 → 방문 → 증거 저장. 반환: {"code": 0|1|2, "block": 출력할 블록, ...} (0 증거 저장 · 1 접근 실패 · 2 캡차)."""
    today = date.today()
    qi = prepare_query(query, today)
    for c in qi["conversions"]:
        print(f"   (검색어 변환: {c.get('from', '연도 없음')} → {c['to']})")
    started = now_iso()
    with sync_playwright() as p:
        browser, ctx, page = open_session(p)
        human = Human(page)
        found = search_google(page, human, qi["executed"], scrolls, limit)
        if found["status"] == "captcha":
            return {"code": 2, "block": ev.render_abort_block()}
        if found["status"] == "fail":
            return {"code": 1, "block": f"검색 페이지 접근 실패: {found['detail']}"}
        results = found["results"]
        sources = []
        if results and visit > 0:
            sources = collect_sources(page, human, results, visit, page_scrolls, query_context(qi, today),
                                      login_wait, max_chars)
    settings = {"visit": visit, "limit": limit, "page_scrolls": page_scrolls, "max_chars": max_chars}
    search = {"engine": "google", "result_count": len(results), "zero_results_evidence": found.get("zero_phrase")}
    stem = f"{today:%Y%m%d}_화면검색_{ev.safe_stem(qi['executed'])}"
    return finish_evidence("search", qi, None, started, settings, search, results, sources, no_json, stem)


def run_urls(urls: list, name: str, page_scrolls: int, login_wait: int = 300,
             max_chars: int = ev.DEFAULT_MAX_CHARS, no_json: bool = False) -> dict:
    """Google 검색 없이 URL을 입력 순서대로 방문해 같은 스키마(mode=urls)로 저장한다. 성공 0건이어도 저장한다."""
    today = date.today()
    started = now_iso()
    targets = [{"rank": None, "input_index": i, "title": u, "url": u} for i, u in enumerate(urls, 1)]
    qi = {"user": name, "executed": name, "conversions": [], "terms": []}
    qc = {"terms": [], "executed": "", "query_year": None, "system_year": today.year, "target": None}
    with sync_playwright() as p:
        browser, ctx, page = open_session(p)
        human = Human(page)
        sources = collect_sources(page, human, targets, len(targets), page_scrolls, qc, login_wait, max_chars)
    settings = {"visit": 0, "limit": len(urls), "page_scrolls": page_scrolls, "max_chars": max_chars}
    results = [{"rank": None, "title": u, "url": u} for u in urls]
    return finish_evidence("urls", qi, name, started, settings, {}, results, sources, no_json,
                           f"{today:%Y%m%d}_{ev.safe_stem(name)}")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="눈에 보이는 브라우저 검색 수집기(증거 수집)")
    ap.add_argument("query", nargs="?", default="", help="검색어")
    ap.add_argument("--scrolls", type=ev.nonneg_int, default=4, help="결과 페이지 스크롤 횟수")
    ap.add_argument("--limit", type=ev.pos_int, default=10, help="저장할 결과 개수")
    ap.add_argument("--visit", type=ev.nonneg_int, default=3, help="수집 성공(부분 포함) 기준으로 방문할 사이트 수, Google 순서대로 (0이면 목록만)")
    ap.add_argument("--page-scrolls", type=ev.nonneg_int, default=4, help="각 사이트에서 스크롤할 횟수")
    ap.add_argument("--max-chars", type=ev.nonneg_int, default=ev.DEFAULT_MAX_CHARS, help="출처별 본문 저장 최대 글자 수 (0이면 전체)")
    ap.add_argument("--no-json", action="store_true", help="증거 JSON을 만들지 않고 md만 저장")
    ap.add_argument("--output", default="", help="결과 저장 폴더 (기본: 현재 작업 폴더)")
    ap.add_argument("--login-wait", type=ev.nonneg_int, default=300,
                    help="로그인이 필요한 사이트에서 사용자를 기다리는 최대 초 (0이면 기다리지 않고 건너뜀)")
    ap.add_argument("--port", type=int, default=0,
                    help="디버그 포트 고정(기본: 자동). 환경변수 VISIBLE_BROWSE_CDP_PORT도 가능")
    ap.add_argument("--doctor", action="store_true", help="환경 점검(Chrome 경로, 포트, 연결 상대 확인) 후 종료")
    return ap


def emit(result: dict) -> int:
    print("\n" + result["block"])
    return result["code"]


def main(argv=None) -> None:
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.port:
        set_requested_port(args.port)
    if args.doctor:
        doctor()
        return
    if not args.query:
        ap.error("검색어가 필요합니다 (환경 점검은 --doctor)")
    global OUT_DIR
    if args.output:
        OUT_DIR = Path(args.output).resolve()
        OUT_DIR.mkdir(parents=True, exist_ok=True)
    call = (args.query, args.scrolls, args.limit, args.visit, args.page_scrolls, args.login_wait, args.max_chars, args.no_json)
    try:
        result = run(*call)
    except PlaywrightError as e:  # 실행 중 Chrome이 먹통/종료된 경우: 정리 후 한 번만 재시도
        print(f"실행 오류({type(e).__name__}) -> Chrome을 다시 시작해 한 번 더 시도합니다")
        try:
            hard_restart_chrome()
            result = run(*call)
        except PlaywrightError as e2:
            print(f"Chrome 실행·연결 실패({type(e2).__name__}): 증거 파일을 만들지 않았습니다.")
            sys.exit(1)
    sys.exit(emit(result))


if __name__ == "__main__":
    main()
