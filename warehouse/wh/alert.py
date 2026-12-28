"""Airflow 재시도·실패 알림 — GitHub 이슈 하나로 모으고, 다음 실행이 깨끗하게 끝나면 닫습니다.

GitHub 이 이슈를 메일과 폰 앱으로 알려 주므로 새 계정이나 키가 필요 없습니다. AIRFLOW_ALERT_REPO 가 비어 있으면
이슈는 만들지 않고 사건 기록(events.jsonl)에만 남깁니다. 기록 파일은 실행 기록 화면이 오류 문장을 보여 줄 때도 씁니다.
"""

from __future__ import annotations

import json
import os
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

LABEL = "airflow-alert"


def _events() -> Path:
    return Path(os.environ.get("AIRFLOW_EVENTS") or Path(os.environ.get("AIRFLOW_HOME", ".")) / "events.jsonl")


def _api(method: str, path: str, body: dict | None = None):
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    req = urllib.request.Request(
        f"{base}/repos/{os.environ['AIRFLOW_ALERT_REPO']}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {os.environ.get('GITHUB_TOKEN', '')}",
            "User-Agent": "warehouse-airflow",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read() or b"null")


def _log(kind: str, context) -> dict:
    ti = context["ti"]
    e = {
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kind": kind,
        "run_id": ti.run_id,
        "task": ti.task_id,
        "try": ti.try_number,
        "error": str(context.get("exception") or "")[:600],
        "drill": bool((context["dag_run"].conf or {}).get("drill")),
    }
    p = _events()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")
    return e


def _open_issue():
    found = _api("GET", f"/issues?labels={LABEL}&state=open&per_page=5")
    return next((i for i in found if "pull_request" not in i), None)


def on_retry(context) -> None:
    _log("retry", context)


def on_failure(context) -> None:
    """재시도를 다 쓰고도 실패한 작업. 열린 이슈가 있으면 댓글을, 없으면 새 이슈를 냅니다."""
    e = _log("failed", context)
    if not os.environ.get("AIRFLOW_ALERT_REPO"):
        return
    url = os.environ.get("AIRFLOW_OPEN_URL", "")
    body = (
        f"- 작업: `{e['task']}`\n- 실행: `{e['run_id']}`\n- 시도: {e['try']}번째에서 멈춤\n- 이유: {e['error']}\n"
        + (f"- 로그: {url}\n" if url else "")
        + "\n다음 실행이 모두 성공하면 이 이슈는 자동으로 닫힙니다."
    )
    issue = _open_issue()
    if issue:
        _api("POST", f"/issues/{issue['number']}/comments", {"body": body})
    else:
        _api(
            "POST",
            "/issues",
            {"title": f"{'[훈련] ' if e['drill'] else ''}Airflow 실패: {e['task']}", "body": body, "labels": [LABEL]},
        )


def resolve(note: str, drill: bool = False) -> str:
    """모든 작업이 성공한 날에 부름. 열린 이슈가 있으면 댓글을 남기고 닫습니다. 훈련은 훈련 이슈만 닫습니다."""
    if not os.environ.get("AIRFLOW_ALERT_REPO"):
        return "알림 꺼짐"
    issue = _open_issue()
    if not issue or (drill and not issue["title"].startswith("[훈련]")):
        return "열린 알림 없음"
    _api("POST", f"/issues/{issue['number']}/comments", {"body": note})
    _api("PATCH", f"/issues/{issue['number']}", {"state": "closed", "state_reason": "completed"})
    return f"#{issue['number']} 닫음"
