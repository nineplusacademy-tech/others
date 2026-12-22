"""예약 발행 오케스트레이터.

queue/ 아래 폴더 하나를 찾아 6개 채널에 발행한다. 각 단계 성공 여부를
_status.json에 기록해 재실행 시 이미 성공한 채널은 건너뛴다. 전부 성공하면
큐 폴더를 삭제한다.

2026-09-09부로 발행이 **3단계 배치**로 나뉜다(`docs/mainmanager-plan.md` §1-1
참고 — 블로그로 검색 유입을 먼저 잡고, 카드뉴스와 릴스/쇼츠를 하루씩 띄워
같은 팔로워에게 같은 시각 두 게시물이 알고리즘 노출을 서로 갉아먹지 않게 하고,
카드뉴스(저장·정독)와 릴스(발견·확산)가 서로 다른 날 각자의 확산 곡선을
갖게 한다):

- `--phase blog` (화요일 10:00 KST): 구글 블로그만 발행하고 끝낸다. 다른 채널
  캡션이 이 URL을 참조하므로 반드시 먼저 끝나야 한다. 이 단계만으로는
  `_status.json`이 전부 완료되지 않으므로 큐 폴더는 삭제되지 않고 다음 배치를
  기다린다.
- `--phase cardnews` (수요일 10:00 KST, 2026-09-13부로 20:00→10:00): 블로그가 이미
  끝나 있다고 가정하고 (안 끝나 있으면 에러) 카드뉴스 캐러셀 2채널(FB 캐러셀·IG
  캐러셀)을 동시에 발행한다.
- `--phase social` (목요일 10:00 KST, 2026-09-13부로 20:00→10:00): 블로그가 이미 끝나 있다고 가정하고
  릴스/쇼츠 3채널(FB 릴스·IG 릴스·YT 쇼츠)을 스레드풀로 동시에 발행한다 —
  특히 인스타 릴스는 처리 완료까지 최대 5분 폴링이라, 순차 실행이면 그 대기
  시간이 전체 소요 시간에 그대로 더해진다. 동시 실행하면 전체 소요 시간이
  "3개 합산"이 아니라 "3개 중 가장 오래 걸리는 것" 기준으로 줄어든다.
- (2027 추가, 2026-12-22 수정안) `--phase reel1`=수 숏폼①(`social`과 같음), `--phase reel2`=금 숏폼②(`숏폼2/`),
  `--phase photo`=목 학원 사진 인스타 스토리(`목요일사진/`). 폴더에 `숏폼2/`·`목요일사진/`이 있을 때만 필수 단계가 된다.
- `--phase all`(기본값, 생략 시): 예전처럼 블로그+카드뉴스+릴스를 한 번에
  순서대로 전부 실행한다 — 수동 재시도나 dry-run 점검용.

6개 채널 전부 끝나면(세 배치 모두 성공하면) 큐 폴더를 삭제한다.

이 파일은 python scripts/publish/main.py [--phase blog|cardnews|social|all] 로
저장소 루트에서 실행한다(.github/workflows/publish.yml 참고). 실제로
Secrets/토큰 값을 print하지 않는다.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import blogger
import facebook
import instagram
import threads
import youtube
from common import (
    DRY_RUN,
    all_steps_done,
    fill_image_placeholders,
    fill_placeholders,
    find_queue_folder,
    followups_pending,
    load_status,
    log,
    naver_post_not_found,
    parse_caption_sections,
    parse_frontmatter,
    PHOTO_DIR,
    REEL2_DIR,
    reel_dir,
    required_steps,
    save_status,
    step_done,
)

_status_lock = threading.Lock()


def _require_caption(caption: str, channel: str, section: str) -> str:
    """캡션이 빈 문자열이면 발행을 막고 즉시 에러를 낸다.

    2026-09-11 신설 — 채널별_캡션.md의 섹션명이 조회 키와 안 맞으면
    parse_caption_sections()가 조용히 빈 문자열을 반환해, 36주차 릴스가
    캡션 없이 그대로 게시된 실사고가 있었다. 원인 자체는 이미 고쳤지만
    (섹션명 뒤 괄호 정규화), 앞으로 같은 종류의 실수(섹션명 오타 등)가 다시
    생겨도 조용히 넘어가지 않고 여기서 확실히 막는다 — 캡션 없는 발행은
    항상 버그이지 정상 상태가 아니다.
    """
    if not caption or not caption.strip():
        raise RuntimeError(
            f"[{channel}] 캡션이 비어 있어 발행을 중단합니다 — "
            f"채널별_캡션.md의 '## {section}' 섹션을 확인하세요."
        )
    # 치환되지 않은 {{자리표시자}}가 남아 있으면 그대로 게시되므로 발행 전에 막는다
    # (2026-09-24 9주차 유튜브 설명란 실사고 재발 방지).
    if "{{" in caption and "}}" in caption:
        raise RuntimeError(
            f"[{channel}] 캡션에 치환되지 않은 {{{{...}}}} 자리표시자가 남아 있어 발행을 중단합니다 — "
            "fill_placeholders()가 이 채널에 빠져 있는지 확인하세요."
        )
    return caption


def _record(folder: Path, status: dict, key: str, result_field: str, value: str) -> None:
    """여러 스레드에서 동시에 상태를 기록해도 안전하게 (락으로 보호)."""
    with _status_lock:
        status[key] = {"done": True, result_field: value}
        if not DRY_RUN:
            save_status(folder, status)


def _reel_slots(folder: Path, phase: str) -> list[int]:
    """이번 phase에서 올릴 숏폼 번호. social·reel1=1번(수), reel2=2번(금), all=있는 것 전부."""
    if phase in ("social", "reel1"):
        return [1]
    if phase == "reel2":
        return [2]
    if phase == "all":
        return [1] + ([2] if (folder / REEL2_DIR).is_dir() else [])
    return []


def _reel_tasks(folder: Path, blog_url: str, slot: int) -> dict[str, tuple]:
    """숏폼 한 편(릴스 2·유튜브 쇼츠)의 발행 작업. 2번은 상태 키 끝에 2를 붙인다(2027 구성)."""
    sfx = "" if slot == 1 else "2"
    rdir = reel_dir(folder, slot)
    captions = parse_caption_sections(rdir / "채널별_캡션.md")

    def _facebook_reel() -> str:
        caption = fill_placeholders(captions.get("페이스북", ""), BLOG_URL=blog_url)
        caption = _require_caption(caption, f"facebook_reel{sfx}", "페이스북")
        return facebook.publish_reel(rdir / "9x16_facebook.mp4", caption)

    def _instagram_reel() -> str:
        caption = fill_placeholders(captions.get("인스타그램", ""), BLOG_URL=blog_url)
        caption = _require_caption(caption, f"instagram_reel{sfx}", "인스타그램")
        return instagram.publish_reel(rdir / "9x16_instagram.mp4", caption)

    def _youtube_shorts() -> str:
        yt_meta, yt_description = parse_frontmatter(rdir / "캡션_유튜브쇼츠.md")
        # 2026-09-24: 유튜브 설명란만 {{BLOG_URL}} 치환이 빠져 있어 "{{BLOG_URL}}" 글자 그대로
        # 게시된 실사고(9주차) — 다른 채널처럼 여기서도 반드시 채운다.
        yt_description = fill_placeholders(yt_description, BLOG_URL=blog_url)
        yt_description = _require_caption(yt_description, f"youtube_shorts{sfx}", "(캡션_유튜브쇼츠.md 본문)")
        return youtube.upload_shorts(rdir / "9x16_youtube.mp4", yt_meta.get("title", ""), yt_description)

    return {
        f"facebook_reel{sfx}": (_facebook_reel, "id"),
        f"instagram_reel{sfx}": (_instagram_reel, "id"),
        f"youtube_shorts{sfx}": (_youtube_shorts, "url"),
    }


def _publish_photo_stories(folder: Path, status: dict) -> None:
    """목요일 학원 사진을 인스타그램 스토리로 올린다(2027 구성). 사진별로 기록해 재실행해도 중복되지 않는다.

    `목요일사진/` 안의 jpg·jpeg·png를 이름순으로 올린다. 폴더가 없으면 조용히 건너뛴다.
    다른 스토리와 달리 필수 단계(photo_story)이므로 하나라도 실패하면 끝나지 않은 채로 남고 오류로 알린다."""
    pdir = folder / PHOTO_DIR
    if not pdir.is_dir():
        log("[photo_story] 목요일사진/ 폴더가 없음 — 건너뜀")
        return
    if step_done(status, "photo_story"):
        log("[photo_story] 이미 완료됨 — 건너뜀")
        return
    items = sorted(p for p in pdir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
    if not items:
        raise RuntimeError("목요일사진/ 에 사진(jpg·png)이 없습니다.")
    posted: list[str] = list(status.get("photo_story", {}).get("posted", []))
    for item in items:
        if item.name in posted:
            continue
        story_id = instagram.publish_story_image(item)
        posted.append(item.name)
        with _status_lock:
            status["photo_story"] = {"done": False, "posted": posted}
            if not DRY_RUN:
                save_status(folder, status)
        log(f"[photo_story] {item.name} 스토리 게시: {story_id}")
    with _status_lock:
        status["photo_story"] = {"done": True, "posted": posted}
        if not DRY_RUN:
            save_status(folder, status)


def _publish_stories(folder: Path, status: dict, phase: str) -> None:
    """피드 게시물(캐러셀·릴스)과 같은 실행에서 같은 콘텐츠를 인스타그램·페이스북 스토리로도 올린다(2026-11-05 신설).

    - 카드뉴스: 스토리용 세이프존 이미지 `카드뉴스/instagram_story/*.png`(없으면 `카드뉴스/instagram/*.png`) 전부를 순서대로 스토리 프레임으로 올린다.
    - 페이스북은 `카드뉴스/facebook/*.png`와 `숏츠/9x16_facebook_story*.mp4`(없으면 `9x16_facebook.mp4`)를 같은 방식으로 올린다.
    - 릴스: `숏츠/9x16_instagram_story*.mp4`(스토리 영상은 60초 제한이라 긴 릴스는 content-derivation이
      59초 이하로 나눠 만든 조각)가 있으면 그것들을, 없으면 `숏츠/9x16_instagram.mp4`를 그대로 올린다.
    - 피드 단계가 성공한 경우에만 올리고, 프레임별로 `_status.json`에 기록해 재실행해도 중복 게시하지
      않는다. 스토리는 ALL_STEPS(큐 폴더 삭제 조건)에 넣지 않으며 실패해도 워크플로를 실패시키지 않고
      경고만 남긴다(피드 발행이 우선).
    """
    groups: list[tuple[str, list[Path], callable]] = []
    if phase in ("all", "cardnews"):
        if step_done(status, "instagram_carousel"):
            frames = sorted((folder / "카드뉴스" / "instagram_story").glob("*.png")) or sorted(
                (folder / "카드뉴스" / "instagram").glob("*.png"))
            groups.append(("instagram_carousel_story", frames, instagram.publish_story_image))
        if step_done(status, "facebook_carousel"):
            frames = sorted((folder / "카드뉴스" / "facebook_story").glob("*.png")) or sorted(
                (folder / "카드뉴스" / "facebook").glob("*.png"))
            groups.append(("facebook_carousel_story", frames, facebook.publish_story_photo))
    for slot in _reel_slots(folder, phase):
        sfx = "" if slot == 1 else "2"
        rdir = reel_dir(folder, slot)
        if step_done(status, f"instagram_reel{sfx}"):
            clips = sorted(rdir.glob("9x16_instagram_story*.mp4")) or [rdir / "9x16_instagram.mp4"]
            groups.append((f"instagram_reel{sfx}_story", clips, instagram.publish_story_video))
        if step_done(status, f"facebook_reel{sfx}"):
            clips = sorted(rdir.glob("9x16_facebook_story*.mp4")) or [rdir / "9x16_facebook.mp4"]
            groups.append((f"facebook_reel{sfx}_story", clips, facebook.publish_story_video))

    for key, items, publish_fn in groups:
        if step_done(status, key):
            continue
        posted: list[str] = list(status.get(key, {}).get("posted", []))
        failed = False
        for item in items:
            if item.name in posted:
                continue
            try:
                story_id = publish_fn(item)
            except Exception as exc:  # noqa: BLE001 — 스토리 실패가 피드 발행·큐 삭제를 막지 않게 한다
                log(f"::warning::[{key}] {item.name} 스토리 게시 실패(건너뜀, 나머지 중단): {exc}")
                failed = True
                break
            posted.append(item.name)
            with _status_lock:
                status[key] = {"done": False, "posted": posted}
                if not DRY_RUN:
                    save_status(folder, status)
            log(f"[{key}] {item.name} 스토리 게시: {story_id}")
        if not failed and items:
            with _status_lock:
                status[key] = {"done": True, "posted": posted}
                if not DRY_RUN:
                    save_status(folder, status)


def _finish(folder: Path, status: dict, errors: dict[str, Exception]) -> None:
    """이번 배치 실행 후 공통 마무리: 전부 끝났으면 큐 폴더 삭제, 아니면 안내."""
    if not all_steps_done(status, folder):
        remaining = ", ".join(k for k in required_steps(folder) if not step_done(status, k))
        print(f"'{folder.name}' 일부 채널 미완료(남은 단계: {remaining}) — 다음 배치/재실행 때 처리")
    elif DRY_RUN:
        print(f"[DRY RUN] '{folder.name}' 전 채널 시뮬레이션 완료 — 실제로는 아무것도 게시되거나 삭제되지 않음")
    else:
        pending = followups_pending(folder, status)
        if pending:
            # 2026-11-05: 스레드·페이스북 글(네이버 글 공개 뒤에 올라감)이 아직이면 폴더를 지우지 않는다.
            # publish-thread / publish-fb-post catch-up 실행이 올린 뒤 마지막으로 끝낸 쪽이 폴더를 지운다.
            print(
                f"::warning::'{folder.name}' 메인 채널은 끝났지만 후속 게시({', '.join(pending)})가 남아 "
                "큐 폴더를 유지합니다 — 네이버 글 공개·주소 기록 후 catch-up 실행이 올립니다."
            )
        else:
            shutil.rmtree(folder)
            print(f"'{folder.name}' 전 채널 발행 완료 — 큐에서 삭제")

    if errors:
        names = ", ".join(errors)
        raise RuntimeError(f"다음 채널 발행 실패: {names} (자세한 원인은 위 로그 참고)")


def _publish_blog(folder: Path, status: dict) -> None:
    if not step_done(status, "blogger"):
        meta, html = parse_frontmatter(folder / "블로그" / "구글블로그용.md")
        html = fill_image_placeholders(html, folder / "블로그")
        url = blogger.publish(
            meta.get("title", ""),
            html,
            meta.get("labels") or [],
            meta.get("search_description", ""),
        )
        _record(folder, status, "blogger", "url", url)
        log(f"[blogger] 발행 완료: {url}")
    else:
        log("[blogger] 이미 완료됨 — 건너뜀")


def _publish_thread(folder: Path, status: dict) -> None:
    """메인블로그 글 스레드를 블로그 발행과 같은 실행에서 바로 게시한다(2026-09-24 변경 —
    예전엔 화요일 10:15 별도 워크플로). 네이버 블로그 URL이 아직 기록 전이면 게시하지
    않고 경고만 남긴다 — 잘못된 링크로 나가지 않게, 나중에 `publish-thread.yml`
    (workflow_dispatch)로 이어서 올릴 수 있다."""
    if step_done(status, "thread"):
        log("[thread] 이미 완료됨 — 건너뜀")
        return
    thread_md = folder / "스레드.md"
    if not thread_md.exists():
        log("[thread] 스레드.md가 없음 — 이번 주는 자동 게시 대상 아님(건너뜀)")
        return
    naver_url = status.get("naver_blog_url")
    if not naver_url:
        log(
            "::warning::[thread] naver_blog_url이 아직 기록되지 않아 스레드를 게시하지 않았습니다 — "
            "'python scripts/publish/set_naver_url.py <URL>' 기록 후 스레드 워크플로를 수동 실행하세요."
        )
        return
    if not DRY_RUN and naver_post_not_found(naver_url):
        log(
            f"::warning::[thread] 네이버 블로그 글({naver_url})이 아직 공개 전이라 스레드를 미뤘습니다 — "
            "네이버 예약발행 시각 이후 스레드 워크플로(catch-up 예약 또는 수동 실행)가 이어서 올립니다."
        )
        return
    text = fill_placeholders(thread_md.read_text(encoding="utf-8").strip(), BLOG_URL=naver_url)
    text = _require_caption(text, "thread", "스레드.md")
    result_id = threads.publish_text(text)
    _record(folder, status, "thread", "id", result_id)
    log(f"[thread] 발행 완료: {result_id}")


def run(folder: Path, phase: str = "all") -> None:
    # DRY_RUN에서는 실제 상태 파일을 읽거나 쓰지 않는다 — 진짜 실행 때 이 큐가
    # 처리된 것처럼 보이면 안 되고, 매번 처음부터 필요한 단계를 전부 시뮬레이션한다.
    status = {} if DRY_RUN else load_status(folder)

    # 1. 구글 블로그 — 다른 채널 캡션이 이 URL을 참조하므로 반드시 먼저 끝난다.
    thread_error: Exception | None = None
    if phase in ("all", "blog"):
        _publish_blog(folder, status)
        # 블로그가 이미 기록된 뒤이므로 스레드가 실패해도 블로그는 다시 올라가지 않는다.
        try:
            _publish_thread(folder, status)
        except Exception as exc:  # noqa: BLE001
            thread_error = exc
            log(f"[thread] 발행 실패: {exc}")

    if phase == "blog":
        # 화요일 배치는 여기서 끝 — 소셜 채널은 목요일 배치(--phase social)가 처리한다.
        _finish(folder, status, {"thread": thread_error} if thread_error else {})
        return

    if phase == "photo":
        # 목요일 사진 스토리(2027)는 블로그 주소가 필요 없으므로 블로그 확인 앞에서 끝낸다.
        errors: dict[str, Exception] = {}
        try:
            _publish_photo_stories(folder, status)
        except Exception as exc:  # noqa: BLE001
            errors["photo_story"] = exc
            log(f"[photo_story] 발행 실패: {exc}")
        _finish(folder, status, errors)
        return

    if not step_done(status, "blogger"):
        raise RuntimeError(
            "블로그가 아직 발행되지 않았습니다 — 먼저 --phase blog(화요일 배치)를 "
            "실행하거나 --phase all로 전체를 실행하세요."
        )
    # 캡션의 {{BLOG_URL}}은 원문으로 안내하는 자리이므로 실제 학원 블로그(네이버)를
    # 우선한다 — 구글 블로그는 완전자동 발행을 위한 SEO/AEO용 미러일 뿐, 독자가 아는
    # "블로그"는 네이버다. 네이버는 반자동(사람이 직접 예약)이라 자동화가 URL을 알
    # 방법이 없으므로, 사람이 발행 직후 set_naver_url.py로 _status.json에 적어둔
    # naver_blog_url을 읽는다. 아직 안 적혀 있으면 구글 블로그 URL로 대체하되 경고를
    # 남긴다 — 조용히 잘못된 링크로 나가지 않게 한다.
    naver_url = status.get("naver_blog_url")
    if naver_url:
        blog_url = naver_url
    else:
        blog_url = status["blogger"]["url"]
        log(
            "[경고] naver_blog_url이 _status.json에 없어 캡션의 {{BLOG_URL}}에 구글 "
            "블로그 주소를 대신 씁니다 — 네이버 블로그를 발행했다면 "
            "'python scripts/publish/set_naver_url.py <URL>'로 기록해주세요."
        )

    # 2026-09-08부로 카드뉴스·숏츠 모두 채널마다 CTA 문구가 달라(§7) 플랫폼별 파일을
    # 따로 렌더링한다 — 카드뉴스는 "카드뉴스/instagram/"·"카드뉴스/facebook/" 하위
    # 폴더, 숏츠는 "9x16_instagram.mp4"·"9x16_facebook.mp4"·"9x16_youtube.mp4"
    # 파일명으로 구분한다(content-playbook.md §11).
    tasks: dict[str, tuple] = {}

    if phase in ("all", "cardnews"):
        cardnews_captions = parse_caption_sections(folder / "카드뉴스" / "채널별_캡션.md")

        def _facebook_carousel() -> str:
            images = sorted((folder / "카드뉴스" / "facebook").glob("*.png"))
            caption = fill_placeholders(cardnews_captions.get("페이스북", ""), BLOG_URL=blog_url)
            caption = _require_caption(caption, "facebook_carousel", "페이스북")
            return facebook.publish_photo_carousel(images, caption)

        def _instagram_carousel() -> str:
            images = sorted((folder / "카드뉴스" / "instagram").glob("*.png"))
            caption = fill_placeholders(cardnews_captions.get("인스타그램", ""), BLOG_URL=blog_url)
            caption = _require_caption(caption, "instagram_carousel", "인스타그램")
            return instagram.publish_carousel(images, caption)

        tasks["facebook_carousel"] = (_facebook_carousel, "id")
        tasks["instagram_carousel"] = (_instagram_carousel, "id")

    for slot in _reel_slots(folder, phase):
        tasks.update(_reel_tasks(folder, blog_url, slot))

    # 이번 배치에 속한 채널들은 서로 의존하지 않으므로 동시에 실행한다.
    pending = {key: fn_field for key, fn_field in tasks.items() if not step_done(status, key)}

    errors: dict[str, Exception] = {}
    if thread_error:
        errors["thread"] = thread_error
    if pending:
        with ThreadPoolExecutor(max_workers=len(pending)) as pool:
            future_to_key = {pool.submit(fn): (key, field) for key, (fn, field) in pending.items()}
            for future in as_completed(future_to_key):
                key, field = future_to_key[future]
                try:
                    result = future.result()
                    _record(folder, status, key, field, result)
                    log(f"[{key}] 발행 완료: {result}")
                except Exception as exc:  # noqa: BLE001 — 다른 채널 발행을 막지 않고 계속 진행
                    errors[key] = exc
                    log(f"[{key}] 발행 실패: {exc}")

    if phase == "all" and (folder / PHOTO_DIR).is_dir():
        try:
            _publish_photo_stories(folder, status)
        except Exception as exc:  # noqa: BLE001
            errors["photo_story"] = exc
            log(f"[photo_story] 발행 실패: {exc}")

    _publish_stories(folder, status, phase)

    _finish(folder, status, errors)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--phase",
        choices=["all", "blog", "cardnews", "social", "reel1", "reel2", "photo"],
        default="all",
        help="blog=화요일 배치(구글블로그만), cardnews=수요일 배치(카드뉴스 캐러셀 "
             "2채널), social=목요일 배치(릴스·쇼츠 3채널), all=예전처럼 한 번에 "
             "전부(기본값)",
    )
    args = parser.parse_args()

    folder = find_queue_folder()
    if folder is None:
        print("발행할 콘텐츠가 queue/ 에 없음 — 종료")
        return
    run(folder, phase=args.phase)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 — 실패 원인을 그대로 Actions 로그에 남김
        print(f"발행 중 오류 발생: {exc}", file=sys.stderr)
        sys.exit(1)
