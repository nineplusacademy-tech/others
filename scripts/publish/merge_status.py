"""_status.json 전용 git 병합 도구 — 두 쪽이 기록한 항목을 모두 남긴다.

push_with_retry.sh가 rebase 때 `merge_status.py %O %A %B`로 부른다.
%O=공통 조상, %A=원격에 먼저 올라간 쪽(결과도 여기에 씀), %B=지금 다시 얹는 우리 커밋.
"""

import json
import sys
from pathlib import Path

MISSING = object()


def merge(base, remote, mine):
    if mine == remote or mine == base:
        return remote
    if remote == base:
        return mine
    if isinstance(remote, dict) and isinstance(mine, dict):
        old = base if isinstance(base, dict) else {}
        result = {}
        for key in list(remote) + [k for k in mine if k not in remote]:
            value = merge(old.get(key, MISSING), remote.get(key, MISSING), mine.get(key, MISSING))
            if value is not MISSING:
                result[key] = value
        return result
    if isinstance(remote, list) and isinstance(mine, list):
        return remote + [item for item in mine if item not in remote]
    if remote is MISSING:
        return mine
    if mine is MISSING:
        return remote
    if remote is True or mine is True:  # 한쪽이라도 게시 완료면 완료
        return True
    return mine


def load(path):
    text = Path(path).read_text(encoding="utf-8")
    return json.loads(text) if text.strip() else {}


if __name__ == "__main__":
    base_path, remote_path, mine_path = sys.argv[1:4]
    merged = merge(load(base_path), load(remote_path), load(mine_path))
    Path(remote_path).write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
