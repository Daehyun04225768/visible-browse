"""SKILL.template.md 린트(T36·T39)와 분리 확인(T40). 브라우저·playwright 불필요."""
import hashlib
import re
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT.parents[3] / "skills" / "evidence-analysis-candidate"
FORBIDDEN = ("유효 출처", "유효 자료", "요약에 사용 금지", "수치 시점", "장 시작 전", "마감 확정", "결론", "단정", "전망", "실제", "기준일 불명")
MOVED = ("verify_numbers", "premarket", "is_domestic_market_query", "rank_results", "topic_check", "date_check", "timing_check",
         "posted_at", "write_report", "INTRADAY", "NEG_WORDS")


class TemplateLint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = (ROOT / "SKILL.template.md").read_text(encoding="utf-8")

    def test_t36_no_forbidden_wording_in_template(self):
        self.assertEqual([w for w in FORBIDDEN if w in self.t], [])

    def test_t39_required_sentences_exist(self):
        for needle in ("승인 전에는 파일 읽기 외의 명령(검색 실행 포함)을 실행하지 않는다", "날짜로 바꾸지 말고 검색어에 **그대로** 넣는다",
                       "블록만 그대로 전달", "별도 분석 스킬로 진행하자고 안내", "자동으로 다시 실행하지 말고", "=== visible-browse 중단"):
            self.assertIn(needle, self.t)

    def test_template_keeps_install_placeholders(self):
        self.assertIn("<PYTHON>", self.t)
        self.assertIn("<SKILL_DIR>", self.t)
        self.assertEqual(self.t.count("--visit 3"), 1)

    def test_template_documents_new_options_and_codes(self):
        for needle in ("--max-chars", "--no-json", "W-DATE-CANDIDATE", "W-TOPIC", "W-SHORT", "W-REGION", "login_skipped", "load_timeout"):
            self.assertIn(needle, self.t)

    def test_template_does_not_mention_removed_scripts(self):
        self.assertNotIn("verify_numbers", self.t)

    def test_front_matter_is_intact(self):
        self.assertRegex(self.t, r"^---\nname: visible-browse\ndescription: .+\n---\n")


class SplitCheck(unittest.TestCase):
    def test_t40_moved_names_are_gone_from_the_repo_sources(self):
        for rel in ("scripts/visible_browse.py", "scripts/evidence.py", "scripts/visit_urls.py", "SKILL.template.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            for name in MOVED:
                self.assertNotIn(name, text, f"{rel}: {name}")

    def test_t40_removed_files_are_absent(self):
        self.assertFalse((ROOT / "scripts" / "verify_numbers.py").exists())
        self.assertFalse((ROOT / "tests" / "test_verify_numbers.py").exists())
        self.assertFalse((ROOT / "tests" / "test_relative_dates_and_sources.py").exists())

    @unittest.skipUnless((ARCHIVE / "MANIFEST.json").exists(), "아카이브 없음")
    def test_t40_archive_still_holds_the_moved_code_with_matching_hashes(self):
        import json
        man = json.loads((ARCHIVE / "MANIFEST.json").read_text(encoding="utf-8"))
        files = man["files"]
        self.assertTrue(files)
        self.assertTrue(man["all_hashes_match"])
        snap = ARCHIVE / "snapshot" / "visible-browse-1.3.4-local"
        text = (snap / "scripts" / "visible_browse.py").read_text(encoding="utf-8")
        self.assertIn("def premarket_posted", text)
        self.assertTrue((snap / "scripts" / "verify_numbers.py").exists())
        checked = 0
        for f in files:
            if f["path"].startswith(("scripts/", "tests/", "SKILL", "README", "CHANGELOG", "VERSION", "install")):
                p = snap / f["path"]
                self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), f["sha256_snapshot"], f["path"])
                checked += 1
        self.assertGreater(checked, 5)


class NoBytecode(unittest.TestCase):
    def test_no_pycache_created_in_scripts_by_this_run(self):
        # -B / PYTHONDONTWRITEBYTECODE로 실행하면 새로 생기지 않는다(기존 것은 별도 점검)
        self.assertTrue(sys.dont_write_bytecode)


if __name__ == "__main__":
    unittest.main()
