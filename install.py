#!/usr/bin/env python3
"""설치 후 한 번 실행: SKILL.md / README.md 의 <SKILL_DIR> 를 이 폴더의 실제 절대 경로로 바꾼다.
여러 번 실행해도 안전하며, 폴더를 옮긴 뒤 다시 실행하면 새 경로로 갱신된다.

    python install.py
"""
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

root = Path(__file__).resolve().parent
marker = root / ".skill_dir"  # 직전에 치환해 넣은 경로 기록
new = str(root)
old = marker.read_text(encoding="utf-8").strip() if marker.exists() else ""
for name in ("SKILL.md", "README.md"):
    f = root / name
    if not f.exists():
        continue
    t = f.read_text(encoding="utf-8")
    n = t.count("<SKILL_DIR>")
    t = t.replace("<SKILL_DIR>", new)
    if old and old != new:
        n += t.count(old)
        t = t.replace(old, new)
    f.write_text(t, encoding="utf-8")
    print(f"{name}: {n}곳 갱신")
marker.write_text(new, encoding="utf-8")
print(f"스킬 경로: {new}")
print("다음: python scripts/visible_browse.py --doctor 로 환경을 점검하세요.")
