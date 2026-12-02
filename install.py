#!/usr/bin/env python3
"""설치 후 한 번 실행: SKILL.template.md 의 <SKILL_DIR>, <PYTHON> 를
실제 값으로 치환해 SKILL.md를 생성한다.
여러 번 실행해도 안전하며(매번 템플릿에서 새로 생성), 폴더를 옮긴 뒤 다시 실행하면 새 경로로 갱신된다.

    <PYTHON> install.py
"""
import shutil
import subprocess
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def _probe_executable(candidate: str) -> str:
    """PATH 에서 찾은 python 이 실제로 쓰는 실행 파일 경로를 묻는다(macOS 의 /usr/bin/python3 같은 셈 래퍼 대응).
    고정된 한 줄만 -I 격리 모드로 실행하며, 실패하면 빈 문자열."""
    try:
        out = subprocess.run([candidate, "-I", "-B", "-c", "import sys;print(sys.executable)"],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def detect_python_command(exe=None, version=None, platform=None, which=None, in_venv=None, probe=None) -> str:
    """SKILL.md 에 넣을 python 명령을 정한다.
    - Windows: 기존대로 "python".
    - 가상환경에서 실행했으면: 그 가상환경 python 의 절대 경로(PATH 의 같은 이름 python 은 가상환경이 아닌 기본 인터프리터라서
      패키지가 없을 수 있다).
    - 그 외: install.py 를 **실제로 실행한 인터프리터**를 가리키는 PATH 이름을 찾는다(python3.11 → python3 → python 순서,
      실제 경로 비교, 래퍼는 실행해서 확인). 예: python3.11 로 실행하면 "python3.11".
    - PATH 이름으로 찾을 수 없으면 그 인터프리터의 절대 경로를 쓴다(공백이 있으면 따옴표)."""
    platform = platform or sys.platform
    if platform == "win32":
        return "python"
    exe = Path(exe or sys.executable)
    version = version or (sys.version_info.major, sys.version_info.minor)
    which = which or shutil.which
    probe = probe or _probe_executable
    if in_venv is None:
        in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)

    def absolute() -> str:
        p = str(exe)
        return f'"{p}"' if " " in p else p

    if in_venv:
        return absolute()
    try:
        real = exe.resolve()
    except OSError:
        real = exe
    for name in (f"python{version[0]}.{version[1]}", f"python{version[0]}", "python"):
        found = which(name)
        if not found:
            continue
        try:
            if Path(found).resolve() == real:
                return name
            reported = probe(found)
            if reported and Path(reported).resolve() == real:
                return name
        except OSError:
            continue
    return absolute()


def main() -> None:
    root = Path(__file__).resolve().parent

    # 설치 기록(참고용). 생성본은 항상 템플릿에서 만들어지므로 로직에는 쓰지 않는다.
    SKILL_DIR_MARKER = root / ".skill_dir"
    PYTHON_MARKER = root / ".skill_python"

    new_dir = root.as_posix()  # Windows도 / 경로를 받는다(문서의 / 표기와 일치)
    new_python = detect_python_command()

    # 템플릿 → 생성 파일 매핑
    templates = {
        "SKILL.template.md": "SKILL.md",  # README.md는 사람이 읽는 고정 문서이므로 생성하지 않는다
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


if __name__ == "__main__":
    main()
