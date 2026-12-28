"""매일 밤 23시 12분에 맞춰 도는 순서. GitHub Actions(.github/workflows/power-live.yml)에서만 씁니다.

    python -m powerfc.nightly plan            # 지금 할 일을 정함: score(23:12 까지 기다린 뒤) · hop(다음 실행에 넘김) · stop
    python -m powerfc.nightly run --dir live  # 23:12 받기 → 내일 예측 → 올리기, 23:57 한 번 더 받기 → 채점 → 올리기

왜 이렇게 하나: 전력거래소 API 는 그날 자료만 줘서 밤 11시대를 놓치면 그날이 사라집니다. 이 저장소의 예약 실행(cron)은
하루 3번쯤만, 몇 시간씩 늦게 시작해(2026년 11~12월 40일 중 25일만 저녁에 걸림) 시각을 맞출 수 없습니다.
그래서 대기 시간(wait timer)이 340분인 환경 `power-clock` 을 거치는 실행이 다음 실행을 부르며 하루 4번 이어집니다.
기다리는 동안에는 서버를 쓰지 않습니다. cron 은 이 사슬이 끊겼을 때 다시 잇는 데만 씁니다.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import collect, live

START = (23, 12)
SECOND = (23, 57)  # 23시대 5분 자료까지 거의 다 나온 때
TIMER = 340  # 분. 저장소 설정의 환경 power-clock 과 같아야 함
MAX_SLEEP = TIMER + 5  # 실행 하나의 한도(6시간)보다 짧게
ACTIVE = ("waiting", "queued", "in_progress", "pending", "requested")


def plan(now: datetime, chained: bool, waited: float, older_active: bool) -> tuple[str, float]:
    """(할 일, 기다릴 초). waited = 이 실행이 만들어진 뒤 지난 분."""
    if older_active:
        return "stop", 0  # 먼저 시작한 사슬이 있음
    if chained and waited < TIMER - 10:
        return "stop", 0  # 환경에 대기 시간이 없음 — 쉬지 않고 도는 것을 막음
    target = now.replace(hour=START[0], minute=START[1], second=0, microsecond=0)
    if target <= now < live.midnight(now.date()) + timedelta(days=1) - live.CUTOFF:
        return "score", 0
    if now >= target:
        target += timedelta(days=1)
    left = (target - now).total_seconds()
    return ("score", left) if left <= MAX_SLEEP * 60 else ("hop", 0)


def run_night(
    folder: Path, key: str, now=live.now_kst, sleep=time.sleep, fetch=collect.fetch, push=collect.commit_push
) -> bool:
    """오늘 자료를 받아 예측·채점까지 올림. 한 번이라도 받았으면 True."""
    today = now().date()
    end = live.midnight(today) + timedelta(days=1)
    h22 = end - 2 * live.HOUR
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    files = (collect.ACTUAL, live.FORECASTS, live.REPORT)

    def get() -> bool:
        try:
            hourly = collect.to_hourly(fetch(key))
        except collect.PortalError as e:
            print(f"받지 못함 — {e}", file=sys.stderr)
            return False
        n = collect.merge_actual(hourly, folder / collect.ACTUAL)
        print(f"{now():%H:%M} 바뀐 시간 {n}개", file=sys.stderr)
        return bool(hourly)

    def ready() -> bool:
        return collect.load_actual(folder / collect.ACTUAL).get(h22, (0, 0))[1] >= collect.MIN_SAMPLES

    got = False
    while now() < end - live.CUTOFF:
        got = get() or got
        if ready():
            break
        sleep(180)
    if got:
        live.tick(folder, now(), run_id)
        push(folder, f"night: {today} 실제 수요와 내일 예측", files)
    second = live.midnight(today).replace(hour=SECOND[0], minute=SECOND[1])
    if now() < second:
        sleep((second - now()).total_seconds())
    for _ in range(3):
        if now() >= end:
            break
        if get():
            got = True
            live.tick(folder, now(), run_id)
            push(folder, f"night: {today} 23시대 실제 수요", files)
            break
        sleep(20)
    return got


def _api(path: str) -> dict:
    return json.loads(subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True).stdout)


def _plan_from_github() -> tuple[str, float]:
    repo, me = os.environ["GITHUB_REPOSITORY"], int(os.environ["GITHUB_RUN_ID"])
    mine = _api(f"repos/{repo}/actions/runs/{me}")
    runs = _api(f"repos/{repo}/actions/workflows/{mine['workflow_id']}/runs?per_page=30")["workflow_runs"]
    older = any(r["id"] < me and r["status"] in ACTIVE for r in runs)
    now = live.now_kst()
    made = datetime.fromisoformat(mine["created_at"].replace("Z", "+00:00")).astimezone(live.KST).replace(tzinfo=None)
    return plan(now, os.environ.get("CHAINED") == "true", (now - made).total_seconds() / 60, older)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="매일 밤 실전 기록")
    ap.add_argument("cmd", choices=["plan", "run"])
    ap.add_argument("--dir", type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "plan":
        action, wait = _plan_from_github()
        print(f"{action}, {wait / 60:.0f}분 기다림", file=sys.stderr, flush=True)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"action={action}\n")
        time.sleep(wait)
        return 0
    key = collect.read_key()
    errors = live.verify(a.dir)
    for e in errors:
        print(f"::error::{e}", file=sys.stderr)
    if errors:
        return 1
    return 0 if run_night(a.dir, key) else 1


if __name__ == "__main__":
    raise SystemExit(main())
