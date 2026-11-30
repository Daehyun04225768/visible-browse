#!/usr/bin/env python3
"""
눈에 보이는 브라우저 검색 수집기 (Playwright + Chrome CDP)

- 실제 Chrome 창을 띄우고(headed), 마우스 이동 / 타이핑 / 스크롤을 천천히 수행합니다.
- CDP 마우스 이벤트는 OS 커서를 움직이지 않으므로, 화면에 빨간 점(가상 커서)을 그려 보여줍니다.
- 검색 결과 제목/링크를 마크다운으로 저장합니다.

사용법:
    pip install playwright
    python visible_browse.py "최근 일주일 한국 주식 현황 분석"
    python visible_browse.py "생성AI 창업" --scrolls 6 --limit 8

주의: Google이 캡차/비정상 트래픽 안내를 띄우면 우회하지 않고 중단합니다.
      그 경우 창에서 직접 처리한 뒤 다시 실행하세요.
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
  if (artEls.length) {
    best = artEls[0].el;
  } else if (cands.length) {
    const max = Math.max(...cands.map(c => c.p));
    if (max > 0) {
      best = cands.filter(c => c.p >= 0.85 * max).sort((a, b) => a.t - b.t)[0].el;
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
    best = document.body;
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
    text: lines.join('\n').slice(0, 4000),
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
LAST_SKIPPED: list = []  # (제목, 주소, 사유) - 결과 .md에 기록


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


NEG_WORDS = ("캘린더", "달력", "휴장", "일정 안내", "채용", "로그인", "회원가입")
# 값이 동적으로 채워지는 은행·조회 메뉴 페이지: 본문에 수치가 없는 경우가 많아 후순위로 보낸다
MENU_WORDS = ("환율조회", "기간별환율", "일자별 환율", "환율종합", "환율/환가료율", "환율/외화예금", "고시표", "통화별")



def rank_results(results: list, query: str, year: int) -> list:
    """제목이 검색어와 맞고 오래된 연도/무관한 페이지가 아닌 결과를 앞으로 보낸다(안정 정렬)."""
    tokens = [t for t in re.split(r"\s+", query) if len(t) >= 2 and not re.fullmatch(r"\d+(년|월|일)?", t)]

    def score(r: dict) -> int:
        title = r["title"]
        s = sum(2 for t in tokens if t in title)
        s -= sum(4 for w in NEG_WORDS if w in title)
        s -= 3 if any(w in title for w in MENU_WORDS) else 0
        ys = {int(y) for y in YEAR_RE.findall(title)}
        if ys and year not in ys:
            s -= 6
        return s

    return sorted(results, key=lambda r: -score(r))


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


def visit_sites(page, human, results, count: int, page_scrolls: int,
                query: str = "", login_wait: int = 300) -> list:
    """검색 결과를 우선순위대로 열어 스크롤하며 본문을 수집. 로그인 필요 시 사용자 선택을 기다린다."""
    pages = []
    LAST_SKIPPED.clear()
    try:
        page.expose_function("__vbChoose", lambda c: GATE_STATE.update(v=c))
    except Exception:
        pass  # 이미 등록됨
    focus_window(page)
    ordered = rank_results(results, query, datetime.now().year) if query else list(results)
    for idx, r in enumerate(ordered, 1):
        if len(pages) >= count:
            break
        print(f"5-{idx}) 방문: {r['title'][:40]}")

        def skip(reason: str) -> None:
            LAST_SKIPPED.append((r["title"], r.get("final_url") or r["url"], reason))
            print(f"     건너뜀: {reason}")

        try:
            for attempt in (1, 2):
                try:
                    page.goto(r["url"], wait_until="domcontentloaded", timeout=25000)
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
                pass
            host = (urlparse(page.url).hostname or "")
            if host in SKIP_HOSTS:
                print(f"     건너뜀 (웹페이지 아님): {host}")
                continue
            r["final_url"] = page.url
            inject_cursor(page)
            time.sleep(1.0)
            data = collect_page(page, human, page_scrolls)

            reason = detect_gate(page, data)
            if reason:
                gate_url = page.url
                choice = wait_for_user_login(page, reason, login_wait) if login_wait > 0 else "skip"
                if choice != "done":
                    skip(f"로그인/구독 필요({reason}) - " + ("사용자가 로그인 안 함" if choice == "skip" else "대기 시간 초과"))
                    continue
                print("     로그인 완료 확인: 원래 페이지를 다시 열어 수집합니다")
                page.goto(gate_url, wait_until="domcontentloaded", timeout=25000)
                try:
                    page.wait_for_load_state("load", timeout=8000)
                except PlaywrightTimeout:
                    pass
                inject_cursor(page)
                data = collect_page(page, human, max(2, page_scrolls // 2))
                if detect_gate(page, data):
                    skip("로그인 후에도 본문을 읽지 못함")
                    continue
                r["final_url"] = page.url

            if len(data["text"]) < 150:
                skip(f"본문이 너무 짧음({len(data['text'])}자)")
                continue
            verdict = date_check(data, datetime.now().year, parse_target(query, datetime.now().year))
            if verdict.startswith("⚠"):
                skip(verdict)
                continue
            data["search_title"] = r["title"]
            data["location"], data["location_warn"] = location_check(data, query)
            if data["location_warn"]:
                print(f"     {data['location_warn']}")
            pages.append(data)
            print(f"     수집 완료: {page.url[:70]}")
        except Exception as e:  # 사이트 하나 실패해도 계속 진행
            msg = (str(e).splitlines() or [type(e).__name__])[0]
            m = re.search(r"net::\w+", msg)
            skip("오류 " + (m.group(0) if m else msg[:80]))
            time.sleep(3)  # 차단·인증서 오류 페이지가 정리될 때까지 대기(바로 이동하면 연쇄 실패)
    return pages


YEAR_RE = re.compile(r"(?<!\d)(20[0-3]\d)(?!\d)")
DATE_PATS = (
    re.compile(r"(?<!\d)(20[0-3]\d)\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*(\d{1,2})(?!\d)"),
    re.compile(r"(?<!\d)(20[0-3]\d)\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일"),
    re.compile(r"(?<!\d)(20[0-3]\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])"),  # URL의 20261127 형태
)
MD_RE = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일")


WEEK_RE = re.compile(r"이번\s*주(?:간)?|금주")
RANGE_RE = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일\s*(?:[~\-–]|부터)\s*(?:(\d{1,2})\s*월\s*)?(\d{1,2})\s*일")


def week_range(today: date):
    """'이번 주'의 월~금. 토·일이면 방금 끝난 주(월~금), 평일이면 월요일~오늘."""
    mon = today - timedelta(days=today.weekday())
    end = mon + timedelta(days=4)
    return mon, (end if today.weekday() >= 5 else min(end, today))


def normalize_relative(query: str, today: date) -> str:
    """'이번 주/금주'를 실제 날짜 범위로 바꾼다(모델이 날짜로 바꾸지 않아 오래된 자료가 나온 사례 대응)."""
    if not WEEK_RE.search(query):
        return query
    a, b = week_range(today)
    rng = f"{a.year}년 {a.month}월 {a.day}일 ~ {b.month}월 {b.day}일"
    return WEEK_RE.sub(rng, query, count=1)


def parse_target(query: str, year: int):
    """검색어에서 요청 날짜(월/일)를 읽는다. 기간(11월 23일 ~ 11월 27일)이면 (시작, 끝). 없으면 None."""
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


def found_dates(d: dict) -> set:
    src = " ".join([d.get("final_url", ""), d.get("title", ""), d.get("meta", ""),
                    " ".join(d.get("heads", [])), d.get("text", "")[:600]])
    out = set()
    for pat in DATE_PATS:
        for y, mo, dd in pat.findall(src):
            try:
                out.add(date(int(y), int(mo), int(dd)))
            except ValueError:
                pass
    return out


def date_check(d: dict, year: int, target=None) -> str:
    """수집 본문의 날짜가 요청 연도/날짜와 맞는지 점검한다.
    요청 날짜가 있으면: 일치=OK, 1~3일 전=주의(주말·휴장일 허용), 그 외=⚠."""
    dates = found_dates(d)
    if isinstance(target, tuple) and dates:
        lo, hi = target
        inside = sorted(x for x in dates if lo <= x <= hi)
        if inside:
            return f"OK (게시일 {inside[-1]} 요청 기간 {lo}~{hi} 내)"
        prior = [x for x in dates if 0 < (lo - x).days <= 3]
        if prior:
            latest = max(prior)
            return f"주의: {latest} 자료(기간 시작 {(lo - latest).days}일 전, 주말·휴장일이면 정상) - 기준 날짜를 밝히고 사용"
        shown = ", ".join(str(x) for x in sorted(dates)[-3:])
        return f"⚠ 요청 기간({lo}~{hi})과 다른 날짜 자료: {shown} - 요약에 사용 금지"
    if target and dates and not isinstance(target, tuple):
        if target in dates:
            return f"OK (게시일 {target} 일치)"
        prior = [x for x in dates if 0 < (target - x).days <= 3]
        if prior:
            latest = max(prior)
            return f"주의: {latest} 자료({(target - latest).days}일 전, 주말·휴장일이면 정상) - 기준 날짜를 밝히고 사용"
        shown = ", ".join(str(x) for x in sorted(dates)[-3:])
        return f"⚠ 요청일({target})과 다른 날짜 자료: {shown} - 요약에 사용 금지"
    head = " ".join([d.get("final_url", ""), d.get("title", ""), d.get("meta", ""),
                     " ".join(d.get("heads", [])), d.get("text", "")[:800]])
    years = sorted({int(y) for y in YEAR_RE.findall(head)})
    if not years:
        return "연도 표기 없음 - 날짜를 본문에서 직접 확인할 것"
    if year in years:
        return f"OK ({year}년 표기 확인)"
    return f"⚠ 오래된 자료 의심: 본문 연도 {', '.join(map(str, years))} (요청 연도 {year}) - 요약에 사용 금지"


INTRADAY_HINTS = ("장 마감까지", "장 마감 전", "마감 전", "잠정", "현재 기준",
                  "장중 집계", "장중 현재", "분 현재", "시 현재")
INTRADAY_RE = re.compile(r"오[전후][ ]*[0-9]{1,2}시[ ]*[0-9]{0,2}분?[ ]*(현재|기준)")
FINAL_HINTS = ("마감했", "마감하", "마감한", "마감 후", "종가", "마감 시황", "마감시황")


def timing_check(d: dict) -> str:
    """수치가 '마감 후 확정'인지 '장중·잠정'인지 문구로 추정한다(추정일 뿐이므로 원문 확인 필요)."""
    src = " ".join([d.get("title", ""), d.get("meta", ""), " ".join(d.get("heads", [])), d.get("text", "")[:3000]])
    hit = next((h for h in INTRADAY_HINTS if h in src), "")
    if not hit:
        for m in INTRADAY_RE.finditer(src):
            if m.group(0).replace(" ", "").startswith("오후3시30"):
                continue  # 오후 3시 30분은 장 마감 시각이므로 확정 집계 표기
            hit = m.group(0)
            break
    final = any(h in src for h in FINAL_HINTS)
    if hit:
        return (f"⚠ 장중·잠정 수치 의심('{hit}' 문구) - 증시 지표는 마감 확정치로 인용 금지('장중 기준'이라고 표시), "
                "환율·금 등 실시간 시세는 시각을 적고 가장 최근 값이면 사용 가능")
    if final:
        return "마감 후 자료로 보임"
    return "시점 불명 - 시세·수치를 인용할 때만 본문에서 기준 시각을 확인(일반 정보는 무시)"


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


def location_check(d: dict, query: str):
    """본문 앞부분에 '선택된 지역' 줄(예: 서울특별시 동작구 신대방제2동)이 있으면 돌려주고,
    질문의 지역과 다르면 경고 문구를 함께 돌려준다. (선택 지역 or None, 경고 or None)"""
    loc = None
    for line in d.get("text", "").splitlines()[:60]:
        s = line.strip()
        if len(s) <= 40 and LOCATION_LINE_RE.match(s):
            loc = s
            break
    if not loc:
        return None, None
    want = region_of(query)
    have = region_of(loc)
    if want and have and want != have:
        return loc, (f"⚠ 대상 불일치: 본문 선택 지역은 '{loc}'인데 질문 지역은 '{want}' - "
                     "이 사이트의 지역별 값(예보·가격 등)은 사용 금지")
    return loc, None


def run(query: str, scrolls: int, limit: int, visit: int, page_scrolls: int, login_wait: int = 300) -> Path:
    year = datetime.now().year
    _q = normalize_relative(query, date.today())
    if _q != query:
        print(f"   ('이번 주'를 날짜로 바꿨습니다: {_q})")
        query = _q
    if not YEAR_RE.search(query):
        query = f"{year}년 {query}"
        print(f"   (검색어에 연도가 없어 '{year}년'을 붙였습니다)")
    with sync_playwright() as p:
        browser, ctx, page = open_session(p)
        human = Human(page)

        print("1) Google 접속")
        page.goto("https://www.google.com/?hl=ko", wait_until="load")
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
                sys.exit("Google이 확인(캡차/비정상 트래픽)을 요구합니다. 창에서 직접 처리한 뒤 다시 실행하세요.")
            sys.exit(f"검색 결과를 찾지 못했습니다(선택자 불일치 또는 로딩 실패). 현재 URL: {page.url} / 제목: {page.title()}")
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
        seen, results = set(), []
        for r in rows:
            if r["url"] not in seen and r["title"].strip():
                seen.add(r["url"])
                results.append(r)
        results = results[:limit]
        if not results:
            sys.exit("결과 0건: 저장하지 않고 종료합니다.")

        human.move_to(640, 200)
        page.mouse.wheel(0, -5000)

        visited = []
        if visit > 0:
            visited = visit_sites(page, human, results, visit, page_scrolls, query, login_wait)

    stamp = datetime.now().strftime("%Y%m%d")
    safe = "".join(c if c.isalnum() else "_" for c in query)[:40]
    out = OUT_DIR / f"{stamp}_화면검색_{safe}.md"
    lines = [f"# 화면 검색 결과: {query}", "", f"- 수집 시각: {datetime.now():%Y-%m-%d %H:%M}", ""]
    lines += ["## 검색 결과 목록", ""]
    for i, r in enumerate(results, 1):
        if r.get('final_url'):
            lines.append(f"{i}. [{r['title']}]({r['final_url']})")
        else:  # 미방문: Google 중계 주소는 쓸모없으므로 표시용 주소(cite)만 적는다
            lines.append(f"{i}. {r['title']} - {r.get('display') or '주소 미확인'} (미방문)")
    if visited:
        target = parse_target(query, year)
        checks = [date_check(d, year, target) for d in visited]
        timings = [timing_check(d) for d in visited]
        intraday = sum(t.startswith("⚠") for t in timings)
        stale = sum(c.startswith("⚠") for c in checks)
        caution = sum(c.startswith("주의") for c in checks)
        lines += ["", "## 날짜 검증 요약", ""]
        lines.append(f"- 요청: {(str(target[0]) + ' ~ ' + str(target[1])) if isinstance(target, tuple) else (target or str(year) + '년')} / 수집 {len(visited)}곳 중 일치·허용 {len(visited) - stale}곳, 주의(며칠 전 자료) {caution}곳"
                     + (f", 오래된 자료 의심 {stale}곳 ⚠ 요약에서 제외할 것" if stale else ""))
        if intraday:
            lines.append(f"- 시점: 장중·잠정 수치 의심 {intraday}곳 ⚠ 증시 지표(종가·수급)는 '마감 후 자료로 보임'인 사이트의 값을 기준으로 삼을 것. 환율·금 등 실시간 시세는 가장 최근 시각의 값을 기준값으로 쓰되 시각을 함께 적을 것. 다른 사이트와 크게 다른 값은 이전 날짜 값일 수 있으니 따로 표시할 것")
        mism = [i for i, d in enumerate(visited, 1) if d.get("location_warn")]
        if mism:
            lines.append(f"- 대상: ⚠ 지역 불일치 {len(mism)}곳(사이트 번호 {', '.join(map(str, mism))}) - 해당 사이트의 지역별 값은 질문 지역의 값이 아니므로 사용 금지")
        lines += ["", "## 사이트별 수집 내용", ""]
        for i, d in enumerate(visited, 1):
            lines += [f"### {i}. {d['search_title']}", "", f"- 주소: {d['final_url']}", f"- 페이지 제목: {d['title']}", f"- 날짜 검증: {checks[i - 1]}", f"- 수치 시점: {timings[i - 1]}"]
            if d.get("location"):
                lines.append(f"- 대상 확인: 본문 선택 지역 '{d['location']}'" + (f" / {d['location_warn']}" if d.get("location_warn") else " (질문 지역과 충돌 없음)"))
            if d["meta"]:
                lines.append(f"- 설명: {d['meta']}")
            if d["heads"]:
                lines += ["- 주요 제목: " + " / ".join(d["heads"][:6])]
            lines += ["", f"- 본문 컨테이너: `{d.get('container', '')}`", "", "```text", d["text"][:2500].replace("```", "'''"), "```"]
            for t_i, rows in enumerate(d.get("tables", []), 1):
                lines += ["", f"**표 {t_i}**", "", "```text"] + [r[:200] for r in rows] + ["```"]
            lines.append("")
    if LAST_SKIPPED:
        lines += ["## 수집 실패·건너뛴 사이트", ""]
        for t, u, why in LAST_SKIPPED:
            lines.append(f"- {t} ({u}) - {why}")
        lines.append("")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="눈에 보이는 브라우저 검색 수집기")
    ap.add_argument("query", nargs="?", default="", help="검색어")
    ap.add_argument("--scrolls", type=int, default=4, help="결과 페이지 스크롤 횟수")
    ap.add_argument("--limit", type=int, default=10, help="저장할 결과 개수")
    ap.add_argument("--visit", type=int, default=3, help="직접 방문해 본문을 수집할 사이트 수 (0이면 목록만)")
    ap.add_argument("--page-scrolls", type=int, default=4, help="각 사이트에서 스크롤할 횟수")
    ap.add_argument("--output", default="", help="결과 .md 저장 폴더 (기본: 현재 작업 폴더)")
    ap.add_argument("--login-wait", type=int, default=300,
                    help="로그인이 필요한 사이트에서 사용자를 기다리는 최대 초 (0이면 기다리지 않고 건너뜀)")
    ap.add_argument("--port", type=int, default=0,
                    help="디버그 포트 고정(기본: 자동). 환경변수 VISIBLE_BROWSE_CDP_PORT도 가능")
    ap.add_argument("--doctor", action="store_true", help="환경 점검(Chrome 경로, 포트, 연결 상대 확인) 후 종료")
    args = ap.parse_args()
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
    try:
        out = run(args.query, args.scrolls, args.limit, args.visit, args.page_scrolls, args.login_wait)
    except PlaywrightError as e:  # 실행 중 Chrome이 먹통/종료된 경우: 정리 후 한 번만 재시도
        print(f"실행 오류({type(e).__name__}) -> Chrome을 다시 시작해 한 번 더 시도합니다")
        hard_restart_chrome()
        out = run(args.query, args.scrolls, args.limit, args.visit, args.page_scrolls, args.login_wait)
    print(f"\n완료: {out}")


if __name__ == "__main__":
    main()
