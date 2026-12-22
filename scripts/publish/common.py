"""여러 발행 스크립트가 공유하는 작은 헬퍼들.

절대 시크릿(토큰) 값을 print/log 하지 않는다 — 이 저장소는 퍼블릭이라
GitHub Actions 로그도 공개되며, 새로 발급받은(아직 Secrets에 등록되지 않은)
토큰은 GitHub의 자동 마스킹 대상이 아니다.
"""

from __future__ import annotations

import json
import shutil
import os
import re
import threading
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
import yaml

QUEUE_DIR = Path("queue")

_SENSITIVE_QUERY_KEYS = {"access_token", "client_secret", "refresh_token"}


def redact_url(url: str) -> str:
    """URL 쿼리스트링에서 access_token 등 민감한 값을 [REDACTED]로 가린다.

    Graph API 호출은 토큰을 쿼리 파라미터로 넘기는 경우가 많아(GET 요청 등),
    `resp.url`을 그대로 에러 메시지에 넣으면 토큰이 그대로 노출된다 — 2026-09-12
    docs/sns-analysis-log.md에 실제 토큰 값이 여러 번 커밋되는 사고로 확인됨
    (이 저장소는 퍼블릭이라 커밋되는 순간 사실상 공개됨). 에러 메시지에 URL을
    넣는 모든 경로가 이 함수를 거쳐야 한다.
    """
    parts = urlsplit(url)
    query = [
        (k, "[REDACTED]" if k in _SENSITIVE_QUERY_KEYS else v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
    ]
    return urlunsplit(parts._replace(query=urlencode(query)))

DRY_RUN = os.environ.get("DRY_RUN", "").lower() == "true"

# main.py가 여러 채널을 스레드풀로 동시 실행하므로, 여러 줄짜리 출력이
# 서로 다른 스레드의 print와 섞여 로그가 깨지지 않도록 공유 락으로 감싼다.
_print_lock = threading.Lock()


def dry_run_log(channel: str, **details: str) -> None:
    """DRY_RUN일 때 실제 API 호출 대신 '이렇게 게시될 것입니다'를 출력한다."""
    lines = [f"[DRY RUN] {channel} — 실제로 게시하지 않음. 아래 내용으로 게시될 예정:"]
    for key, value in details.items():
        preview = value if len(value) <= 200 else value[:200] + "…"
        lines.append(f"    {key}: {preview}")
    with _print_lock:
        print("\n".join(lines))


def log(message: str) -> None:
    """여러 스레드가 동시에 출력해도 줄이 섞이지 않게 락으로 감싸서 print한다."""
    with _print_lock:
        print(message)

# main.py가 각 채널 성공 여부를 기록할 때 쓰는 키 전체 목록.
ALL_STEPS = [
    "blogger",
    "facebook_carousel",
    "instagram_carousel",
    "facebook_reel",
    "instagram_reel",
    "youtube_shorts",
]


# 2027 구성(2026-12-22 수정안): 주 2편 숏폼과 목요일 사진은 폴더에 해당 하위 폴더가 있을 때만 필수 단계가 된다.
# 올해 큐 폴더(숏츠/ 하나)는 하위 폴더가 없으므로 기존 6단계 그대로다.
REEL2_DIR = "숏폼2"
PHOTO_DIR = "목요일사진"
REEL2_STEPS = ["facebook_reel2", "instagram_reel2", "youtube_shorts2"]
PHOTO_STEPS = ["photo_story"]


def required_steps(folder: Path | None = None) -> list[str]:
    """이 큐 폴더가 삭제되려면 끝나야 하는 메인 단계 목록. folder가 없으면 기존 ALL_STEPS."""
    steps = list(ALL_STEPS)
    if folder is not None:
        if (folder / REEL2_DIR).is_dir():
            steps += REEL2_STEPS
        if (folder / PHOTO_DIR).is_dir():
            steps += PHOTO_STEPS
    return steps


def reel_dir(folder: Path, slot: int) -> Path:
    """숏폼 폴더 위치. 1번(수)은 2027식 `숏폼1`이 있으면 그것을, 없으면 올해 `숏츠`를 쓴다. 2번(금)은 `숏폼2`."""
    if slot == 2:
        return folder / REEL2_DIR
    new = folder / "숏폼1"
    return new if new.is_dir() else folder / "숏츠"


def find_queue_folder(for_followups: bool = False) -> Path | None:
    """queue/ 아래에서 처리할 폴더 하나를 찾는다 (.gitkeep 등 파일은 무시).

    기본(main.py·set_naver_url): 메인 발행 단계(ALL_STEPS)가 아직 남은 폴더 중 첫 번째를 돌려준다.
    스레드·페이스북 글이 안 올라가 삭제가 보류된 '완료된 지난 폴더'가 남아 있어도 이번 주 폴더를
    가로막지 않게 하기 위해서다(2026-11-05).
    for_followups=True(main_thread·main_fb_post): 스레드·페이스북 글이 아직 남은 폴더를 우선한다."""
    if not QUEUE_DIR.exists():
        return None
    # '_'로 시작하는 폴더(예: _edu_ig, 교육뉴스 인스타 캐러셀용)는 주간 콘텐츠 큐가 아니므로 제외한다.
    candidates = sorted(p for p in QUEUE_DIR.iterdir() if p.is_dir() and not p.name.startswith("_"))
    if not candidates:
        return None
    if for_followups:
        for p in candidates:
            if followups_pending(p, load_status(p)):
                return p
        return candidates[0]
    for p in candidates:
        if not all_steps_done(load_status(p), p):
            return p
    return None


def followups_pending(folder: Path, status: dict) -> list[str]:
    """메인 4~6채널이 끝나도 큐 폴더를 지우면 안 되는 후속 게시(스레드·페이스북 글)가 남았는지 알려준다.

    2026-11-05 15주차: 네이버 글이 공개되기 전에 실행돼 미뤄진 스레드·페이스북 글이, 폴더가 삭제되는 바람에
    영영 올라가지 못하고 '6채널 완료'로 기록된 실사고가 있었다. 파일이 있는데 게시 기록이 없으면 남은 것으로 본다."""
    pending: list[str] = []
    if (folder / "스레드.md").exists() and not step_done(status, "thread"):
        pending.append("thread")
    if (folder / "페이스북글.md").exists() and not step_done(status, "facebook_post"):
        pending.append("facebook_post")
    return pending


def cleanup_folder_if_complete(folder: Path, status: dict) -> bool:
    """메인 단계와 후속 게시가 모두 끝났으면 큐 폴더를 삭제한다. 삭제했으면 True."""
    if DRY_RUN or not all_steps_done(status, folder) or followups_pending(folder, status):
        return False
    shutil.rmtree(folder)
    print(f"'{folder.name}' 전 채널(스레드·페이스북 글 포함) 발행 완료 — 큐에서 삭제")
    return True


def status_path(folder: Path) -> Path:
    return folder / "_status.json"


def load_status(folder: Path) -> dict:
    p = status_path(folder)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {}


def save_status(folder: Path, status: dict) -> None:
    status_path(folder).write_text(
        json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def step_done(status: dict, key: str) -> bool:
    return bool(status.get(key, {}).get("done"))


def all_steps_done(status: dict, folder: Path | None = None) -> bool:
    return all(step_done(status, k) for k in required_steps(folder))


def parse_frontmatter(path: Path) -> tuple[dict, str]:
    """`---\\nYAML\\n---\\n본문` 형식을 (메타, 본문)으로 분리한다.

    본문에 섞인 `[※ ...]` 작성자용 메모(글자수 확인 등)는 parse_caption_sections()와
    동일하게 여기서도 제거한다 — 유튜브 쇼츠 설명(`캡션_유튜브쇼츠.md`)이 이 함수로
    파싱되는데, 예전엔 이 stripping이 없어서 메모가 실제 유튜브 설명란에 그대로
    올라간 적이 있다(2026-09-11 사용자 리포트로 발견).
    """
    text = path.read_text(encoding="utf-8")
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            meta = yaml.safe_load(parts[1]) or {}
            return meta, _AUTHOR_NOTE_RE.sub("", parts[2]).strip()
    return {}, _AUTHOR_NOTE_RE.sub("", text).strip()


_AUTHOR_NOTE_RE = re.compile(r"\[※.*?\]", re.DOTALL)
_SECTION_SUFFIX_RE = re.compile(r"\s*\([^)]*\)\s*$")


def parse_caption_sections(path: Path) -> dict[str, str]:
    """`## 채널명` 으로 구분된 캡션 파일을 {채널명: 캡션텍스트} 로 파싱한다.

    각 섹션 끝의 `[※ 글자수: ...]` 같은 작성자용 메모(발행에는 포함되면 안 됨)를
    제거한다 — content-playbook.md에 공식화되지 않은 채 content-derivation-team이
    관행적으로 남기던 메모라 이 파서가 몰랐고, 2026-09-09 카드뉴스 발행 때 그대로
    페이스북·인스타그램 캡션에 게시된 걸 확인해 여기서 걸러내도록 고쳤다.

    채널명 뒤에 붙는 `(릴스)` 같은 설명용 괄호는 키에서 제거한다 — 카드뉴스
    캡션 파일은 "## 인스타그램"으로, 숏츠 캡션 파일은 "## 인스타그램(릴스)"로
    적혀 있어서 호출부의 `.get("인스타그램", ...)` 조회가 숏츠 쪽에서만
    조용히 빈 문자열로 빠지던 실사고(2026-09-11, 36주차 릴스 캡션 전부 누락)를
    이 정규화로 막는다.
    """
    sections: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []

    def _finish(name: str) -> None:
        text = _AUTHOR_NOTE_RE.sub("", "\n".join(buf)).strip()
        sections[name] = text

    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            if current is not None:
                _finish(current)
            current = _SECTION_SUFFIX_RE.sub("", line[3:].strip())
            buf = []
        else:
            buf.append(line)
    if current is not None:
        _finish(current)
    return sections


def fill_placeholders(text: str, **values: str) -> str:
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def naver_post_not_found(url: str) -> bool:
    """네이버 블로그 글이 아직 공개 전(예약발행 대기 등)이라 "확실히 없다"고 확인되면 True.

    2026-09-24 신설 — 예약을 5시간 앞당긴 뒤로 GitHub 예약이 네이버 예약발행(10:00)보다 먼저
    실행될 수 있어, 스레드가 아직 안 열린 글 링크를 달고 먼저 나가는 걸 막기 위한 확인이다.
    모바일 주소(m.blog.naver.com/<블로그ID>/<글번호>)가 공개 글이면 200, 없는 글이면 404를
    돌려주는 걸 확인했다. **확실한 404(또는 '삭제/존재하지 않음' 문구)일 때만 True** —
    네이버가 GitHub 서버 IP를 막거나 일시 오류(403·5xx·타임아웃)가 나는 경우는 False로
    두어(=게시 진행) 오탐 때문에 스레드가 영영 안 나가는 일이 없게 한다."""
    m = re.match(r"https?://(?:m\.)?blog\.naver\.com/([^/?#]+)/(\d+)", url or "")
    if not m:
        return False
    try:
        resp = requests.get(
            f"https://m.blog.naver.com/{m.group(1)}/{m.group(2)}",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=20,
        )
    except requests.RequestException:
        return False
    if resp.status_code == 404:
        return True
    if resp.status_code == 200 and any(k in resp.text for k in ("삭제되었거나", "존재하지 않는 게시글", "존재하지 않는 블로그")):
        return True
    # 2026-10-30 추가: 비공개 상태로 올려 두었다가 발행일에 공개로 바꾸는 글은 위 모바일 주소가 껍데기
    # 페이지(200)만 돌려줘 구분이 안 된다. 본문 주소(PostView)는 공개 글이면 본문 컨테이너
    # (se-main-container)가 있고, 비공개 글이면 '비공개' 안내만 있다(11/2호 글로 확인).
    # 비공개 안내가 있고 본문이 없을 때만 True.
    try:
        post = requests.get(
            "https://blog.naver.com/PostView.naver",
            params={"blogId": m.group(1), "logNo": m.group(2)},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=20,
        )
    except requests.RequestException:
        return False
    if post.status_code == 200 and "비공개" in post.text and "se-main-container" not in post.text:
        return True
    return False


def raise_for_status_with_body(resp: requests.Response) -> None:
    """`resp.raise_for_status()`와 같지만, Meta Graph API가 돌려준 실제 오류 메시지
    (JSON 본문)까지 예외 메시지에 포함한다.

    `raise_for_status()`만 쓰면 HTTP 상태 코드(예: "400 Bad Request")만 로그에 남고
    Meta가 알려주는 구체적인 원인(예: 만료된 토큰, 권한 부족, 잘못된 파라미터)이
    사라져 Actions 로그만 보고는 원인을 알 수 없다(2026-09-09 카드뉴스 발행 실패
    때 겪은 문제).
    """
    if resp.ok:
        return
    try:
        body = resp.json()
    except ValueError:
        body = resp.text
    raise requests.HTTPError(
        f"{resp.status_code} {resp.reason} for url: {redact_url(resp.url)} — 응답 본문: {body}",
        response=resp,
    )


def update_github_secret(name: str, value: str) -> None:
    """이 저장소의 GitHub Actions Secret 값을 새로 갱신한다 (토큰 자동 갱신용).

    GH_PAT 환경변수(이 저장소에 "Secrets: Read and write" 권한을 준 fine-grained
    PAT)가 필요하다 — 기본 GITHUB_TOKEN은 Secrets API 쓰기 권한이 없다. 절대
    value를 print/log하지 않는다 — 이 저장소는 퍼블릭이라 Actions 로그도
    공개되고, 새로 발급된 토큰은 아직 Secrets에 등록되지 않아 GitHub의 자동
    마스킹 대상이 아니다.
    """
    import base64

    import requests
    from nacl import encoding, public

    repo = os.environ["GITHUB_REPOSITORY"]
    headers = {
        "Authorization": f"Bearer {os.environ['GH_PAT']}",
        "Accept": "application/vnd.github+json",
    }

    key_resp = requests.get(
        f"https://api.github.com/repos/{repo}/actions/secrets/public-key",
        headers=headers,
        timeout=30,
    )
    key_resp.raise_for_status()
    key_info = key_resp.json()

    pk = public.PublicKey(key_info["key"].encode("utf-8"), encoding.Base64Encoder())
    encrypted = base64.b64encode(public.SealedBox(pk).encrypt(value.encode("utf-8"))).decode("utf-8")

    put_resp = requests.put(
        f"https://api.github.com/repos/{repo}/actions/secrets/{name}",
        headers=headers,
        json={"encrypted_value": encrypted, "key_id": key_info["key_id"]},
        timeout=30,
    )
    put_resp.raise_for_status()


def raw_github_url(rel_path: Path) -> str:
    """queue/ 안의 파일을 인스타그램 API가 읽을 수 있는 공개 URL로 바꾼다.

    저장소가 퍼블릭이어야 동작한다 (raw.githubusercontent.com). GITHUB_SHA로
    커밋을 고정하므로, 나중에 큐 폴더가 삭제되는 커밋이 생겨도 이 URL이 가리키는
    특정 커밋의 blob은 계속 살아있어 링크가 깨지지 않는다(히스토리를 재작성하지
    않는 한).

    경로 세그먼트(주제 폴더명 등 한글 포함)는 반드시 percent-encode해야 한다 —
    curl/브라우저는 인코딩 안 된 UTF-8 경로도 관대하게 처리하지만, 인스타그램의
    media fetcher는 엄격한 RFC 3986 URI를 요구해 raw 한글 경로를 그대로 주면
    "Media download has failed"로 조용히 실패한다(2026-09-09 카드뉴스 발행
    실사고에서 확인).
    """
    import os
    from urllib.parse import quote

    repo = os.environ["GITHUB_REPOSITORY"]  # "owner/repo"
    # QUEUE_SHA는 워크플로가 실제로 받은 커밋이다(대기 후 실행이면 GITHUB_SHA보다 새 커밋).
    sha = os.environ.get("QUEUE_SHA") or os.environ["GITHUB_SHA"]
    encoded_path = "/".join(quote(segment) for segment in rel_path.as_posix().split("/"))
    return f"https://raw.githubusercontent.com/{repo}/{sha}/{encoded_path}"


BLOG_IMAGE_DIR = Path("assets/blog-images")


def blog_image_url(image: Path, blog_folder: Path) -> str:
    """블로그 글에 계속 남는 사진 주소. assets/ 보존본을 브랜치 이름으로 가리킨다.

    커밋 SHA와 queue/ 경로를 쓰면 히스토리 정리 때 게시된 글의 사진이 깨진다. 보존본은
    워크플로가 발행 전에 preserve_blog_images.py로 만든다. 보존본이 없으면 발행을 막지
    않고 예전 방식(SHA 고정)으로 대신하되 경고를 남긴다.
    """
    import sys
    from urllib.parse import quote

    preserved = BLOG_IMAGE_DIR / blog_folder.parent.name / image.name
    branch = os.environ.get("GITHUB_REF_NAME")
    if not preserved.exists() or not branch:
        print(f"::warning::[blogger] {image.name}의 보존본이 없어 queue/ 주소를 씁니다 — 히스토리 정리 전에 옮겨야 합니다", file=sys.stderr)
        return raw_github_url(image)
    repo = os.environ["GITHUB_REPOSITORY"]
    encoded = "/".join(quote(segment) for segment in preserved.as_posix().split("/"))
    return f"https://raw.githubusercontent.com/{repo}/{quote(branch)}/{encoded}"


_IMG_PLACEHOLDER_RE = re.compile(r'<img\s+src="\[사진 자리 \d+\s*·\s*([^\]]+)\]"')


def fill_image_placeholders(html: str, blog_folder: Path) -> str:
    """`<img src="[사진 자리 N · 설명]">`을 실제 이미지의 공개 URL로 치환한다.

    content-playbook.md §2 규칙 9번(`[📷 사진 자리 N · 대표이미지/본문이미지 N — 비율]`)의
    HTML 버전 표기를 그대로 파싱한다. "설명"에서 공백을 제거한 이름
    (예: "대표이미지", "본문이미지 1" → "본문이미지1")과 같은 파일명(.png/.jpg/.jpeg)을
    같은 폴더에서 찾아 raw_github_url로 바꾼다. 매칭되는 파일이 없으면 원본을 그대로
    두고 어떤 자리가 비어있는지 stderr에 남긴다 — 발행을 막지는 않되 눈에 띄게 한다.
    """
    import sys

    def _replace(match: re.Match) -> str:
        label = re.sub(r"\s+", "", match.group(1))
        for ext in (".png", ".jpg", ".jpeg"):
            candidate = blog_folder / f"{label}{ext}"
            if candidate.exists():
                # blog_folder는 이미 저장소 루트 기준 상대경로(queue/.../블로그)이므로
                # 추가 변환 없이 그대로 raw_github_url에 넘긴다.
                return f'<img src="{blog_image_url(candidate, blog_folder)}"'
        print(f"[blogger] 경고: '{label}'에 매칭되는 이미지 파일을 {blog_folder}에서 찾지 못함 — 원본 플레이스홀더 유지", file=sys.stderr)
        return match.group(0)

    return _IMG_PLACEHOLDER_RE.sub(_replace, html)
