"""install.py 의 python 명령 감지 시험 (실제 설치 폴더를 건드리지 않고 임시 폴더만 쓴다).
실행: PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests
"""
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_install():
    spec = importlib.util.spec_from_file_location("install_under_test", ROOT / "install.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # main() 은 __main__ 일 때만 실행되므로 부작용 없음
    return mod


class DetectPythonCommand(unittest.TestCase):
    def setUp(self):
        self.inst = load_install()
        self.tmp = Path(tempfile.mkdtemp())

    def fake_exe(self, rel):
        p = self.tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")
        return p

    def test_windows_keeps_python(self):
        self.assertEqual(self.inst.detect_python_command(platform="win32"), "python")

    def test_python311_is_detected_by_real_interpreter(self):
        exe = self.fake_exe("bin/python3.11")
        which = {"python3.11": str(exe), "python3": str(self.fake_exe("sys/python3.9"))}.get
        self.assertEqual(self.inst.detect_python_command(exe=exe, version=(3, 11), platform="darwin", which=which, in_venv=False), "python3.11")

    def test_python3_system_is_detected(self):
        exe = self.fake_exe("usr/python3")
        which = {"python3": str(exe)}.get
        self.assertEqual(self.inst.detect_python_command(exe=exe, version=(3, 9), platform="darwin", which=which, in_venv=False), "python3")

    def test_name_pointing_to_other_interpreter_is_not_used(self):
        exe = self.fake_exe("bin/python3.11")
        which = {"python3.11": str(self.fake_exe("other/python3.11"))}.get
        got = self.inst.detect_python_command(exe=exe, version=(3, 11), platform="darwin", which=which, in_venv=False, probe=lambda c: "")
        self.assertEqual(got, str(exe))

    def test_not_found_on_path_uses_absolute_path(self):
        exe = self.fake_exe("somewhere/bin/python")
        got = self.inst.detect_python_command(exe=exe, version=(3, 11), platform="darwin", which={}.get, in_venv=False)
        self.assertEqual(got, str(exe))

    def test_venv_uses_absolute_path_even_if_base_python_is_on_path(self):
        base = self.fake_exe("base/python3.11")
        venv_exe = self.tmp / "venv/bin/python"
        venv_exe.parent.mkdir(parents=True)
        venv_exe.symlink_to(base)  # 실제 venv 처럼 기본 인터프리터를 가리키는 링크
        which = {"python3.11": str(base)}.get
        got = self.inst.detect_python_command(exe=venv_exe, version=(3, 11), platform="darwin", which=which, in_venv=True)
        self.assertEqual(got, str(venv_exe))

    def test_wrapper_shim_is_matched_by_probing(self):
        real_exe = self.fake_exe("clt/usr/bin/python3")   # sys.executable
        shim = self.fake_exe("usr/bin/python3")           # PATH 의 /usr/bin/python3 (다른 파일)
        which = {"python3": str(shim)}.get
        got = self.inst.detect_python_command(exe=real_exe, version=(3, 9), platform="darwin", which=which,
                                              in_venv=False, probe=lambda c: str(real_exe))
        self.assertEqual(got, "python3")

    def test_wrapper_pointing_elsewhere_is_not_matched(self):
        real_exe = self.fake_exe("clt/usr/bin/python3")
        shim = self.fake_exe("usr/bin/python3")
        which = {"python3": str(shim)}.get
        got = self.inst.detect_python_command(exe=real_exe, version=(3, 9), platform="darwin", which=which,
                                              in_venv=False, probe=lambda c: str(self.fake_exe("other/python3")))
        self.assertEqual(got, str(real_exe))

    def test_absolute_path_with_space_is_quoted(self):
        exe = self.fake_exe("my dir/venv/bin/python")
        got = self.inst.detect_python_command(exe=exe, version=(3, 11), platform="darwin", which={}.get, in_venv=False)
        self.assertEqual(got, f'"{exe}"')


class InstallWritesDetectedCommand(unittest.TestCase):
    def test_install_in_temp_copy(self):
        tmp = Path(tempfile.mkdtemp())
        for name in ("install.py", "SKILL.template.md"):
            (tmp / name).write_text((ROOT / name).read_text(encoding="utf-8"), encoding="utf-8")
        out = subprocess.run([sys.executable, "-B", str(tmp / "install.py")], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(out.returncode, 0, out.stderr)
        cmd = (tmp / ".skill_python").read_text(encoding="utf-8")
        skill = (tmp / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(cmd)
        self.assertNotIn("<PYTHON>", skill)
        self.assertNotIn("<SKILL_DIR>", skill)
        self.assertIn(f'{cmd} "{tmp.resolve().as_posix()}/scripts/visible_browse.py"', skill)
        self.assertEqual((tmp / ".skill_dir").read_text(encoding="utf-8"), tmp.resolve().as_posix())


if __name__ == "__main__":
    unittest.main()
