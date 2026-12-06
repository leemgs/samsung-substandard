#!/usr/bin/env python3
"""화·목 알림 내용을 GitHub 이슈로 기록한다 (하루 1개, 같은 날 추가 발송분은 댓글).

check_items.py 가 메일을 보낸 뒤 issue_out/{meta.json,body.md} 를 만들면 실행된다. 파일이 없으면 아무것도 하지 않는다.
환경변수: GH_TOKEN(=GITHUB_TOKEN, issues: write), GITHUB_REPOSITORY
"""
import json
import os
import subprocess
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "issue_out"
LABEL = "alert"


def gh(*args, data=None):
    cmd = ["gh", "api", *args]
    if data is not None:
        cmd += ["--input", "-"]
    r = subprocess.run(cmd, input=json.dumps(data) if data is not None else None, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"gh api {' '.join(args)} 실패: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout) if r.stdout.strip() else None


def main():
    meta_f, body_f = OUT / "meta.json", OUT / "body.md"
    if not meta_f.exists() or not body_f.exists():
        print("기록할 이슈 내용이 없어 건너뜁니다.")
        return 0
    repo = os.environ["GITHUB_REPOSITORY"]
    meta = json.loads(meta_f.read_text(encoding="utf-8"))
    body = body_f.read_text(encoding="utf-8")
    marker = f"<!-- familynet-alert:{meta['date']} -->"

    try:   # 라벨이 없으면 만든다(이미 있으면 422 → 무시)
        gh(f"repos/{repo}/labels", "-X", "POST", data={"name": LABEL, "color": "1264d8", "description": "등외급몰 화·목 알림 기록"})
    except RuntimeError:
        pass

    existing = None
    issues = gh(f"repos/{repo}/issues?labels={LABEL}&state=all&per_page=50&sort=created&direction=desc") or []
    for it in issues:
        if "pull_request" not in it and marker in (it.get("body") or ""):
            existing = it
            break

    if existing:
        hhmm = meta["checked_at"].split(" ")[1] if " " in meta["checked_at"] else ""
        head = f"### 추가 알림 {hhmm} — 신규 {meta['new']}건 · 판매 중 {meta['total']}건\n\n"
        gh(f"repos/{repo}/issues/{existing['number']}/comments", "-X", "POST", data={"body": head + body})
        print(f"기존 이슈 #{existing['number']} 에 댓글로 추가했습니다.")
    else:
        created = gh(f"repos/{repo}/issues", "-X", "POST",
                     data={"title": meta["title"], "body": f"{marker}\n{body}", "labels": [LABEL]})
        print(f"이슈 #{created['number']} 를 만들었습니다: {created['html_url']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001  보조 기능이므로 실패해도 워크플로는 계속
        print(f"이슈 기록 실패(무시): {e}")
        sys.exit(0)
