#!/usr/bin/env python3
"""설치 후 한 번 실행: SKILL.template.md / README.template.md 의 <SKILL_DIR>, <PYTHON> 를
실제 값으로 치환해 SKILL.md / README.md를 생성한다.
여러 번 실행해도 안전하며, 폴더를 옮긴 뒤 다시 실행하면 새 경로로 갱신된다.

    <PYTHON> install.py
"""
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

root = Path(__file__).resolve().parent

# 자리표시자 치환 이력 기록 파일들
SKILL_DIR_MARKER = root / ".skill_dir"       # 직전에 치환해 넣은 <SKILL_DIR> 경로
PYTHON_MARKER = root / ".skill_python"       # 직전에 치환해 넣은 <PYTHON> 명령

new_dir = str(root)

# OS에 맞는 python 명령 결정
if sys.platform == "win32":
    new_python = "python"
else:
    new_python = "python3"

# 이전 값 읽기
old_dir = SKILL_DIR_MARKER.read_text(encoding="utf-8").strip() if SKILL_DIR_MARKER.exists() else ""
old_python = PYTHON_MARKER.read_text(encoding="utf-8").strip() if PYTHON_MARKER.exists() else ""

# 템플릿 → 생성 파일 매핑
templates = {
    "SKILL.template.md": "SKILL.md",
    "README.template.md": "README.md",
}

for tmpl_name, out_name in templates.items():
    tmpl_path = root / tmpl_name
    out_path = root / out_name
    if not tmpl_path.exists():
        print(f"⚠ 템플릿 없음: {tmpl_name}")
        continue

    t = tmpl_path.read_text(encoding="utf-8")

    # <SKILL_DIR> 치환
    t = t.replace("<SKILL_DIR>", new_dir)
    if old_dir and old_dir != new_dir:
        t = t.replace(old_dir, new_dir)

    # <PYTHON> 치환
    t = t.replace("<PYTHON>", new_python)
    if old_python and old_python != new_python:
        t = t.replace(old_python, new_python)

    out_path.write_text(t, encoding="utf-8")
    print(f"{out_name}: 생성/갱신 완료 ({tmpl_name} → {out_name})")

# 이력 기록 갱신
SKILL_DIR_MARKER.write_text(new_dir, encoding="utf-8")
PYTHON_MARKER.write_text(new_python, encoding="utf-8")

print(f"스킬 경로: {new_dir}")
print(f"Python 명령: {new_python}")
print("다음: <PYTHON> scripts/visible_browse.py --doctor 로 환경을 점검하세요.")
