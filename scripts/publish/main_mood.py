"""스레드 감성 글 게시 오케스트레이터 (2027 구성, 화·목·일 13:00 알람이 실행).

2026-12-22 수정안 신설. `queue/_mood/YYYY-MM-DD.md`(날짜가 파일 이름) 중 **오늘(한국 시간) 날짜 파일**을
`threads.publish_text`로 올리고, 성공하면 그 파일을 지워 같은 글이 두 번 올라가지 않게 한다.
오늘 파일이 없으면 아무것도 하지 않는다(정상 종료). `_`로 시작하는 폴더라 주간 큐 폴더 탐색
(`common.find_queue_folder`)에는 잡히지 않는다.

- 본문에 치환되지 않은 `{{...}}`가 남아 있으면 게시하지 않고 오류로 멈춘다(`main.py`의 캡션 검사와 같은 규칙).
- 지난 날짜 파일(놓친 글)은 자동으로 올리지 않고 경고만 남긴다 — 날짜가 지난 글이 뒤늦게 나가지 않게.
- DRY_RUN이면 게시도 삭제도 하지 않고 무엇을 올릴지만 출력한다.

실행: python scripts/publish/main_mood.py [--date YYYY-MM-DD]   (저장소 루트에서)
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import threads
from common import DRY_RUN, QUEUE_DIR

MOOD_DIR = QUEUE_DIR / "_mood"


def today_kst() -> str:
    return datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d")


def find_today_file(mood_dir: Path, today: str) -> tuple[Path | None, list[Path]]:
    """(오늘 파일 또는 None, 날짜가 지난 채 남은 파일들)을 돌려준다."""
    if not mood_dir.is_dir():
        return None, []
    files = sorted(p for p in mood_dir.glob("*.md") if p.stem[:4].isdigit())
    todays = next((p for p in files if p.stem == today), None)
    stale = [p for p in files if p.stem < today]
    return todays, stale


def run(today: str | None = None, mood_dir: Path | None = None) -> str:
    """오늘 글을 올린다. 올렸으면 글 id, 올릴 것이 없으면 빈 문자열."""
    today = today or today_kst()
    mood_dir = mood_dir or MOOD_DIR
    target, stale = find_today_file(mood_dir, today)
    for p in stale:
        print(f"::warning::날짜가 지난 감성 글 {p.name}이 남아 있습니다 — 자동으로 올리지 않았습니다(필요하면 직접 확인하세요).")
    if target is None:
        print(f"{today} 감성 글(_mood/{today}.md)이 없음 — 건너뜀")
        return ""
    text = target.read_text(encoding="utf-8").strip()
    if not text:
        raise RuntimeError(f"{target.name}이 비어 있어 게시를 중단합니다.")
    if "{{" in text and "}}" in text:
        raise RuntimeError(f"{target.name}에 치환되지 않은 {{{{...}}}} 자리표시자가 남아 있어 게시를 중단합니다.")
    result_id = threads.publish_text(text)
    if not DRY_RUN:
        target.unlink()
    print(f"[mood] {target.name} 스레드 발행 완료: {result_id}")
    return result_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", help="시험용: 오늘 날짜를 YYYY-MM-DD로 지정")
    args = parser.parse_args()
    run(today=args.date)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 — 실패 원인을 그대로 Actions 로그에 남김
        print(f"감성 글 발행 중 오류 발생: {exc}", file=sys.stderr)
        sys.exit(1)
