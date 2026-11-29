#!/usr/bin/env python3
"""설치 후 한 번 실행: SKILL.template.md / README.template.md 의 <SKILL_DIR>, <PYTHON> 를
실제 값으로 치환해 SKILL.md / README.md를 생성한다.
여러 번 실행해도 안전하며(매번 템플릿에서 새로 생성), 폴더를 옮긴 뒤 다시 실행하면 새 경로로 갱신된다.

    <PYTHON> install.py
"""
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

root = Path(__file__).resolve().parent

# 설치 기록(참고용). 생성본은 항상 템플릿에서 만들어지므로 로직에는 쓰지 않는다.
SKILL_DIR_MARKER = root / ".skill_dir"
PYTHON_MARKER = root / ".skill_python"

new_dir = root.as_posix()  # Windows도 / 경로를 받는다(문서의 / 표기와 일치)

# OS에 맞는 python 명령 결정
if sys.platform == "win32":
    new_python = "python"
else:
    new_python = "python3"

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

    # 항상 템플릿에서 새로 생성하므로 이전 값으로 되돌려 치환할 필요가 없다(멱등, 폴더 이동 후 재실행도 안전)
    t = t.replace("<SKILL_DIR>", new_dir).replace("<PYTHON>", new_python)

    out_path.write_text(t, encoding="utf-8")
    print(f"{out_name}: 생성/갱신 완료 ({tmpl_name} → {out_name})")

# 이력 기록 갱신
SKILL_DIR_MARKER.write_text(new_dir, encoding="utf-8")
PYTHON_MARKER.write_text(new_python, encoding="utf-8")

print(f"스킬 경로: {new_dir}")
print(f"Python 명령: {new_python}")
print(f"다음: {new_python} scripts/visible_browse.py --doctor 로 환경을 점검하세요.")
