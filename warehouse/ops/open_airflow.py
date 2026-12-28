"""하루 한 번 Airflow 를 열어, 밀린 실행을 끝내고, 상태를 저장하고 닫습니다 (GitHub Actions · 내 컴퓨터 공용).

    python -m ops.open_airflow plan                       # 열 일이 있는지만 봄 (Airflow 없이, 몇 초)
    python -m ops.open_airflow open --action run          # 예약된 실행과 놓친 날을 스케줄러가 돌림
    python -m ops.open_airflow open --action heal         # 오늘 실패로 남은 작업과 그 뒤를 다시 돌림
    python -m ops.open_airflow open --action backfill --from 2026-12-25 --to 2026-12-27
    python -m ops.open_airflow open --action drill --conf '{"collect_market": 2}'

상시 서버가 아니므로 이어짐은 메타데이터 DB 가 맡습니다. 닫을 때 pg_dump 로 저장하고, 다음에 열 때 되살립니다.
스케줄러는 '마지막으로 돌린 날'을 그 DB 에서 읽어, 그 뒤로 빠진 날이 있으면 차례로 만듭니다(catchup).
사람이 볼 기록은 runs/airflow/*.jsonl 에 따로 남깁니다. DB 를 잃어도 그 기록의 다음 날부터 이어 갑니다.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from wh import airflow_runs as R  # noqa: E402
from wh import daily  # noqa: E402

DAG_ID = "warehouse_daily"
MAX_HEALS = 3  # 하루에 다시 여는 횟수
DONE = {"success", "failed"}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# ── 열 일이 있는지 ──────────────────────────────────────────────────────
def plan(runs: list[dict], opens: list[dict], now: datetime) -> dict:
    """run: 예약 날짜가 지났는데 기록이 없음 / heal: 오늘 실행에 실패한 작업이 남음 / none"""
    due = now.date().isoformat()
    mine = [r for r in runs if r["type"] != "manual"]
    latest = max((r["ds"] for r in mine), default=None)
    if latest is None or latest < due:
        return {"action": "run", "due": due, "why": f"마지막 실행 {latest or '없음'}"}
    last = next(r for r in mine if r["ds"] == latest)
    broken = [t for t, v in last["tasks"].items() if v["state"] in ("failed", "upstream_failed")]
    heals = sum(o["action"] == "heal" and o["due"] == due for o in opens)
    if (broken or last["state"] != "success") and heals < MAX_HEALS:
        return {"action": "heal", "due": due, "why": f"실패로 남은 작업: {', '.join(broken) or last['state']}"}
    return {"action": "none", "due": due, "why": "오늘 실행이 끝나 있음" if not broken else "오늘 다시 열기를 다 씀"}


def first_day(runs: list[dict], db_restored: bool, today: date) -> str:
    """DAG 시작일. 저장한 DB 가 없으면 기록의 다음 날부터 — 그러지 않으면 예전 날을 전부 다시 돌립니다."""
    days = sorted(r["ds"] for r in runs if r["type"] != "manual")
    if not days:
        return today.isoformat()
    if db_restored:
        return days[0]
    return min(date.fromisoformat(days[-1]) + timedelta(days=1), today).isoformat()


# ── Airflow 여닫기 ──────────────────────────────────────────────────────
class Session:
    def __init__(self, env: dict):
        self.env, self.procs = env, []
        self.dsn = env["AIRFLOW__DATABASE__SQL_ALCHEMY_CONN"].replace("+psycopg2", "")
        self.logs = Path(env["AIRFLOW_HOME"]) / "services"
        self.logs.mkdir(parents=True, exist_ok=True)

    def cli(self, *args: str, check=True) -> str:
        p = subprocess.run(["airflow", *args], env=self.env, cwd=ROOT, capture_output=True, text=True)
        if check and p.returncode:
            raise RuntimeError(f"airflow {' '.join(args)}\n{(p.stderr or p.stdout)[-2000:]}")
        return p.stdout

    def sql(self, q: str, args=()) -> list[tuple]:
        import psycopg2

        con = psycopg2.connect(self.dsn)
        try:
            with con.cursor() as c:
                c.execute(q, args)
                return c.fetchall()
        finally:
            con.close()

    def start(self) -> None:
        for name in ("api-server", "dag-processor", "scheduler"):
            log = (self.logs / f"{name}.log").open("ab")
            self.procs.append(
                (name, subprocess.Popen(["airflow", name], env=self.env, cwd=ROOT, stdout=log, stderr=log))
            )

    def alive(self) -> None:
        dead = [n for n, p in self.procs if p.poll() is not None]
        if dead:
            tail = (self.logs / f"{dead[0]}.log").read_text(errors="replace")[-1500:]
            raise RuntimeError(f"{', '.join(dead)} 가 멈춤\n{tail}")

    def stop(self) -> None:
        for _, p in reversed(self.procs):
            p.terminate()
        for _, p in self.procs:
            try:
                p.wait(30)
            except subprocess.TimeoutExpired:
                p.kill()

    def wait(self, ready, minutes: float, what: str, every=3.0):
        end = time.time() + minutes * 60
        while time.time() < end:
            self.alive()
            if ready():
                return
            time.sleep(every)
        raise TimeoutError(f"{minutes:g}분 안에 끝나지 않음: {what}")

    def has_run(self, ds: str) -> bool:
        q = "select 1 from dag_run where dag_id=%s and run_type<>'manual' and logical_date >= %s"
        return bool(self.sql(q, (DAG_ID, ds)))

    def busy(self) -> int:
        return self.sql("select count(*) from dag_run where dag_id=%s and state in ('queued','running')", (DAG_ID,))[0][
            0
        ]


def settings(first: str, catchup: bool) -> dict:
    env = dict(os.environ)
    env.setdefault("AIRFLOW_HOME", str(ROOT / "airflow_home"))
    env.setdefault(
        "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN", "postgresql+psycopg2://airflow:airflow@localhost:5432/airflow"
    )
    env.update(
        AIRFLOW__CORE__DAGS_FOLDER=str(ROOT / "dags"),
        AIRFLOW__CORE__LOAD_EXAMPLES="False",
        AIRFLOW__CORE__EXECUTOR="LocalExecutor",
        AIRFLOW__CORE__PARALLELISM="4",
        AIRFLOW__API_AUTH__JWT_SECRET=secrets.token_urlsafe(48),  # 열 때마다 새로 만들고 저장하지 않음
        AIRFLOW__CORE__FERNET_KEY="",
        AIRFLOW_FIRST_DAY=first,
        AIRFLOW_CATCHUP="1" if catchup else "0",
        AIRFLOW_EVENTS=str(Path(env["AIRFLOW_HOME"]) / "events.jsonl"),
    )
    return env


def pg(env: dict, tool: str, *args: str, **io) -> None:
    """pg_dump·pg_restore 는 서버와 판이 다르면 서로 못 읽는 일이 있어, 서버 컨테이너 안의 것을 쓸 수 있게 함
    (PG_EXEC="docker exec -i 컨테이너"). 비어 있으면 이 컴퓨터의 것."""
    dsn = env["AIRFLOW__DATABASE__SQL_ALCHEMY_CONN"].replace("+psycopg2", "")
    p = subprocess.run(
        [*env.get("PG_EXEC", "").split(), tool, "--no-owner", *args, "-d", dsn], stderr=subprocess.PIPE, **io
    )
    if p.returncode:
        raise RuntimeError(f"{tool} 실패: {p.stderr.decode(errors='replace')[-800:].replace(dsn, 'DB')}")


def restore(env: dict, dump: Path) -> bool:
    if not dump.exists():
        return False
    with dump.open("rb") as f:
        pg(env, "pg_restore", "--clean", "--if-exists", "--exit-on-error", stdin=f)
    return True


def save(env: dict, dump: Path) -> int:
    tmp = dump.with_suffix(".tmp")
    with tmp.open("wb") as f:
        pg(env, "pg_dump", "-Fc", stdout=f)
    os.replace(tmp, dump)
    return dump.stat().st_size


def session(env: dict, action: str, a, due: str, runs: list[dict]) -> None:
    """서비스를 켜고, 한 가지 일을 시키고, 끝날 때까지 기다렸다 끕니다."""
    s = Session(env)
    since = now_utc() - timedelta(seconds=5)
    try:
        s.start()
        s.wait(
            lambda: s.sql(
                "select 1 from dag where dag_id=%s and not is_stale and last_parsed_time > %s", (DAG_ID, since)
            ),
            3,
            "DAG 읽기",
        )
        if action == "run":
            s.wait(lambda: s.has_run(due), 5 + a.minutes, f"{due} 실행 만들어지기")
        elif action == "heal":
            ds = max(r["ds"] for r in runs if r["type"] != "manual")
            last = next(r for r in runs if r["ds"] == ds and r["type"] != "manual")
            # 수집만 실패한 날은 그 작업과 뒤만, dbt 에서 막힌 날은 받은 자료를 되돌렸으므로 처음부터
            # (--only-failed 는 뒤 작업까지 걸러 내므로 쓰지 않음: 다시 받은 자료가 대시보드에 닿지 않음)
            broken = [t for t, v in last["tasks"].items() if v["state"] == "failed"]
            only = ["-t", f"^({'|'.join(broken)})$", "-d"] if last["state"] == "success" and broken else []
            s.cli("tasks", "clear", DAG_ID, "-s", ds, "-e", ds, "-y", *only)
        elif action == "backfill":
            s.cli(
                *("backfill", "create", "--dag-id", DAG_ID, "--from-date", a.start, "--to-date", a.end),
                *("--reprocess-behavior", "completed", "--max-active-runs", "1"),
            )
        elif action == "drill":
            at = now_utc().replace(microsecond=0)
            s.cli(
                *("dags", "trigger", DAG_ID, "--run-id", f"drill__{at:%Y-%m-%dT%H%M%S}"),
                *("--logical-date", at.isoformat(), "--conf", json.dumps({"drill": json.loads(a.conf)})),
            )
        s.wait(lambda: not s.busy(), a.minutes, "실행 끝나기")
    finally:
        s.stop()


def open_once(a) -> int:
    t0 = now_utc()
    due = t0.date().isoformat()
    runs = R.load(R.RUNS)
    first = first_day(runs, a.dump.exists(), t0.date())
    env = settings(first, catchup=True)
    restored = restore(env, a.dump)
    s = Session(env)
    s.cli("db", "migrate")
    error = None
    since = t0 - timedelta(seconds=5)
    try:
        if a.action != "run" and not s.has_run(due):
            # 밀린 예약 실행부터 끝냄. backfill 은 max_active_runs 를 따로 세어, 같이 두면 두 실행이 한 DB 파일을 씀
            session(env, "run", a, due, runs)
        if a.action == "backfill":  # DAG 시작일보다 앞선 날은 스케줄러가 돌리지 않으므로 그날로 당김
            env = settings(min(first, a.start), catchup=False)
        session(env, a.action, a, due, runs)
    except Exception as e:  # 여는 데 실패해도 거기까지의 상태와 기록은 남김
        error = f"{type(e).__name__}: {e}"[:800]
        print(f"::error::{error}" if "GITHUB_ACTIONS" in os.environ else error)
    touched = R.export(s.sql, DAG_ID, since, Path(env["AIRFLOW_EVENTS"]))
    size = save(env, a.dump)
    R.merge(R.RUNS, touched, "run_id", sort=lambda r: (r["ds"], r["start"] or ""))
    entry = {
        "at": t0.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "due": due,
        "action": a.action,
        "restored": restored,
        "minutes": round((now_utc() - t0).total_seconds() / 60, 1),
        "runs": {r["run_id"]: r["state"] for r in touched},
        "url": os.environ.get("AIRFLOW_OPEN_URL", ""),
    }
    if error:
        entry["error"] = error
    R.merge(R.OPENS, [entry], "at", sort=lambda o: o["at"])
    R.build_page()
    if env.get("AIRFLOW_ACCEPT") == "1":
        daily.commit_records(note=f" {due} ({a.action})")
    print(json.dumps(entry | {"db_bytes": size}, ensure_ascii=False, indent=1))
    drills = a.action == "drill"
    return 1 if error or (not drills and any(r["state"] != "success" for r in touched)) else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="open_airflow")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan")
    o = sub.add_parser("open")
    o.add_argument("--action", choices=["run", "heal", "backfill", "drill"], required=True)
    o.add_argument("--from", dest="start", type=lambda v: date.fromisoformat(v).isoformat())
    o.add_argument("--to", dest="end", type=lambda v: date.fromisoformat(v).isoformat())
    o.add_argument("--conf", default="{}")
    o.add_argument("--dump", type=Path, default=ROOT / "airflow_home" / "airflow.dump")
    o.add_argument("--minutes", type=float, default=45)
    a = ap.parse_args(argv)
    if a.cmd == "plan":
        p = plan(R.load(R.RUNS), R.load(R.OPENS), now_utc())
        print(json.dumps(p, ensure_ascii=False))
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
                f.write(f"action={p['action']}\n")
        return 0
    if a.action == "backfill" and not (a.start and a.end and a.start <= a.end):
        ap.error("--from 과 --to 가 필요합니다")
    a.dump.parent.mkdir(parents=True, exist_ok=True)
    return open_once(a)


if __name__ == "__main__":
    sys.exit(main())
