"""2027 구성(주 2편 숏폼·목요일 사진·감성 글·페이스북 교육뉴스 캐러셀) 시험.

실행(저장소 루트): python -m unittest discover -s scripts/publish -p "test_*.py"
실제 게시는 하지 않는다 — 폴더 판단·날짜 선택·상태 기록 같은 순수 로직과 DRY_RUN만 확인한다.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["DRY_RUN"] = "true"  # common을 불러오기 전에 켠다 — 어떤 경로로도 실제 게시가 일어나지 않게
sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402
import main  # noqa: E402
import main_mood  # noqa: E402

BASE_DONE = {k: {"done": True} for k in common.ALL_STEPS}


class RequiredSteps(unittest.TestCase):
    def test_2026_folder_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "숏츠").mkdir()
            self.assertEqual(common.required_steps(folder), common.ALL_STEPS)
            self.assertTrue(common.all_steps_done(BASE_DONE, folder))

    def test_no_folder_is_legacy(self):
        self.assertEqual(common.required_steps(None), common.ALL_STEPS)

    def test_reel2_and_photo_become_required(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "숏폼2").mkdir()
            (folder / "목요일사진").mkdir()
            steps = common.required_steps(folder)
            for k in common.REEL2_STEPS + common.PHOTO_STEPS:
                self.assertIn(k, steps)
            self.assertFalse(common.all_steps_done(BASE_DONE, folder))  # 기존 6단계만 끝났으면 폴더를 지우지 않는다
            full = dict(BASE_DONE, **{k: {"done": True} for k in common.REEL2_STEPS + common.PHOTO_STEPS})
            self.assertTrue(common.all_steps_done(full, folder))

    def test_reel_dir(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            self.assertEqual(common.reel_dir(folder, 1), folder / "숏츠")  # 올해 방식
            (folder / "숏폼1").mkdir()
            self.assertEqual(common.reel_dir(folder, 1), folder / "숏폼1")  # 2027 방식
            self.assertEqual(common.reel_dir(folder, 2), folder / "숏폼2")


class ReelSlots(unittest.TestCase):
    def test_slots(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            self.assertEqual(main._reel_slots(folder, "social"), [1])
            self.assertEqual(main._reel_slots(folder, "reel1"), [1])
            self.assertEqual(main._reel_slots(folder, "reel2"), [2])
            self.assertEqual(main._reel_slots(folder, "blog"), [])
            self.assertEqual(main._reel_slots(folder, "cardnews"), [])
            self.assertEqual(main._reel_slots(folder, "photo"), [])
            self.assertEqual(main._reel_slots(folder, "all"), [1])
            (folder / "숏폼2").mkdir()
            self.assertEqual(main._reel_slots(folder, "all"), [1, 2])


class MoodPicking(unittest.TestCase):
    def test_pick_today_only(self):
        with tempfile.TemporaryDirectory() as d:
            mood = Path(d)
            for name in ("2027-01-03.md", "2027-01-05.md", "2027-01-07.md"):
                (mood / name).write_text("글", encoding="utf-8")
            today, stale = main_mood.find_today_file(mood, "2027-01-05")
            self.assertEqual(today.name, "2027-01-05.md")
            self.assertEqual([p.name for p in stale], ["2027-01-03.md"])  # 지난 글은 올리지 않고 알리기만
            today, stale = main_mood.find_today_file(mood, "2027-01-06")
            self.assertIsNone(today)

    def test_missing_dir(self):
        self.assertEqual(main_mood.find_today_file(Path("없는폴더"), "2027-01-05"), (None, []))

    def test_dry_run_keeps_file(self):
        with tempfile.TemporaryDirectory() as d:
            mood = Path(d)
            f = mood / "2027-01-05.md"
            f.write_text("오늘의 글", encoding="utf-8")
            self.assertEqual(main_mood.run(today="2027-01-05", mood_dir=mood), "dryrun-threads-text")
            self.assertTrue(f.exists())  # DRY_RUN이면 지우지 않는다

    def test_placeholder_blocks(self):
        with tempfile.TemporaryDirectory() as d:
            mood = Path(d)
            (mood / "2027-01-05.md").write_text("주소 {{BLOG_URL}}", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                main_mood.run(today="2027-01-05", mood_dir=mood)

    def test_nothing_today(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(main_mood.run(today="2027-01-05", mood_dir=Path(d)), "")


class PhotoStories(unittest.TestCase):
    def test_photo_phase_dry_run(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "목요일사진").mkdir()
            for n in ("a.jpg", "b.png", "메모.txt"):
                (folder / "목요일사진" / n).write_bytes(b"x")
            status = {}
            main._publish_photo_stories(folder, status)
            self.assertTrue(status["photo_story"]["done"])
            self.assertEqual(status["photo_story"]["posted"], ["a.jpg", "b.png"])  # 사진만, 이름순

    def test_empty_photo_dir_errors(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "목요일사진").mkdir()
            with self.assertRaises(RuntimeError):
                main._publish_photo_stories(folder, {})


class EduFacebookCarouselCleanup(unittest.TestCase):
    def test_cleanup_waits_for_both(self):
        import main_fb_post as fb
        os.environ["DRY_RUN"] = "false"
        fb.DRY_RUN = False
        try:
            with tempfile.TemporaryDirectory() as d:
                ig_dir = Path(d) / "_edu_ig"
                ig_dir.mkdir()
                fb.EDU_IG_DIR = ig_dir
                fb.IG_DONE = ig_dir / ".instagram_done"
                fb.FB_DONE = ig_dir / ".facebook_done"
                fb.EDU_FB_CAPTION = ig_dir / "캡션_페이스북.md"
                # 페이스북 캡션이 없으면(올해 방식) 인스타만 끝나도 지운다
                fb.IG_DONE.write_text("1")
                fb._cleanup_edu_ig_dir()
                self.assertFalse(ig_dir.exists())
                # 페이스북 캡션이 있으면 둘 다 끝나야 지운다
                ig_dir.mkdir()
                fb.EDU_FB_CAPTION.write_text("캡션")
                fb.IG_DONE.write_text("1")
                fb._cleanup_edu_ig_dir()
                self.assertTrue(ig_dir.exists())
                fb.FB_DONE.write_text("2")
                fb._cleanup_edu_ig_dir()
                self.assertFalse(ig_dir.exists())
        finally:
            fb.DRY_RUN = True
            os.environ["DRY_RUN"] = "true"


if __name__ == "__main__":
    unittest.main()
