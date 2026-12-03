"""push_with_retry.sh가 동시에 기록된 _status.json을 덮어쓰지 않는지 확인한다.

실행: python -m unittest discover -s scripts/publish -p "test_*.py"
2026-11-30 실사고 재현: 같은 옛 커밋에서 출발한 두 작업이 각각 facebook_post·thread를
기록하자, 나중 작업의 push 재시도가 앞 작업의 facebook_post 기록을 지웠다.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
BASH = shutil.which("bash")
STATUS = "queue/주제/_status.json"
BASE = {"blogger": {"done": True, "url": "u"}, "naver_blog_url": "n"}


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8").stdout


def write(repo, data):
    path = repo / STATUS
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)


class PushWithRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        git(self.tmp, "init", "--bare", "-b", "main", "origin.git")
        seed = self._clone("seed")
        target = seed / "scripts" / "publish"
        target.mkdir(parents=True)
        for name in ("push_with_retry.sh", "merge_status.py"):
            if (SCRIPTS / name).exists():
                (target / name).write_bytes((SCRIPTS / name).read_bytes().replace(b"\r\n", b"\n"))
        write(seed, BASE)
        commit(seed, "base")
        git(seed, "push", "origin", "HEAD:main")

    def _clone(self, name):
        git(self.tmp, "clone", "origin.git", name)
        repo = self.tmp / name
        for key, value in (("user.name", "t"), ("user.email", "t@example.invalid"), ("core.autocrlf", "false")):
            git(repo, "config", key, value)
        return repo

    def _race(self, first_change, second_change):
        first, second = self._clone("first"), self._clone("second")
        write(first, first_change)
        commit(first, "first")
        git(first, "push")
        write(second, second_change)
        commit(second, "second")
        result = subprocess.run(
            [BASH, "scripts/publish/push_with_retry.sh"], cwd=second,
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=os.environ.copy(),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        check = self._clone("check")
        return json.loads((check / STATUS).read_text(encoding="utf-8"))

    def test_both_records_survive(self):
        merged = self._race(
            {**BASE, "facebook_post": {"done": True, "id": "f"}},
            {**BASE, "thread": {"done": True, "id": "t"}},
        )
        self.assertEqual(merged["facebook_post"], {"done": True, "id": "f"})
        self.assertEqual(merged["thread"], {"done": True, "id": "t"})
        self.assertEqual(merged["naver_blog_url"], "n")

    def test_story_progress_is_combined(self):
        merged = self._race(
            {**BASE, "reel_story": {"done": False, "posted": ["a.mp4"]}},
            {**BASE, "reel_story": {"done": True, "posted": ["a.mp4", "b.mp4"]}},
        )
        self.assertEqual(merged["reel_story"], {"done": True, "posted": ["a.mp4", "b.mp4"]})

    def test_address_recorded_by_person_survives(self):
        merged = self._race(
            {**BASE, "naver_blog_url": "new-address"},
            {**BASE, "thread": {"done": True, "id": "t"}},
        )
        self.assertEqual(merged["naver_blog_url"], "new-address")
        self.assertIn("thread", merged)


if __name__ == "__main__":
    unittest.main()
