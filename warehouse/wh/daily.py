"""Airflow 가 날짜마다 부르는 일 — 그날 구간만 받기, 그날 파티션 내보내기, 결과 받아들이기.

명령줄의 collect-* 는 "마지막으로 가진 날부터 오늘까지"를 받지만, Airflow 는 실행 날짜(ds)가 곧 받을 구간입니다.
그래서 며칠 뒤에 다시 돌려도 그날 구간을 받습니다. ds 는 UTC 0시에 끝난 하루의 다음 날이므로, 받을 날은 ds − 1 입니다.

명령줄 수집은 한 출처가 막히면 기록만 남기고 넘어갑니다. 여기서는 받은 것까지 저장한 뒤 오류를 던져, 재시도와 알림이 걸리게 합니다.
"""

from __future__ import annotations

import csv
import hashlib
import os
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import pipeline as P
from .sources import extras, jobs, market

ROOT = P.ROOT
DAYS = ROOT / "runs" / "airflow" / "days.csv"
DAY_FIELDS = ["logical_date", "data_day", "quakes", "candles", "jobs", "demand_rows", "sha", "late"]
WINDOW = 7  # 받을 날과 그 앞 6일을 함께 다시 받음 (늦게 고쳐진 값, 놓친 날)


class Incomplete(RuntimeError):
    """일부 출처가 막혔거나 그날 값이 아직 없을 때. 받은 것은 이미 저장했으므로 다시 시도하면 나머지만 채워짐."""


def data_day(ds: str) -> date:
    return date.fromisoformat(ds) - timedelta(days=1)


def is_late(ds: str, now: datetime | None = None) -> bool:
    """지난 날을 뒤늦게 돌리는 중인지. '최근 공고 N건'만 주는 피드는 지난 날 몫을 다시 받을 수 없습니다."""
    now = now or datetime.now(timezone.utc)
    return date.fromisoformat(ds) < now.date()


def collect_market(ds: str, candles=market.CANDLES, fx=market.FX, get=market.http_json, pause=0.15) -> dict:
    day = data_day(ds)
    start = day - timedelta(days=WINDOW - 1)
    have = market._load(candles, lambda r: (r["exchange"], r["asset"], r["day_utc"]))
    rates = market._load(fx, lambda r: (r["day"], r["quote"]))
    st = {"day": day.isoformat(), "new": 0, "changed": 0, "fx_new": 0}
    problems = []
    for exchange, fetch in (("upbit", market.upbit_days), ("coinbase", market.coinbase_days)):
        for asset in market.ASSETS:
            try:
                rows = fetch(asset, start, day, get, pause)
            except Exception as e:
                problems.append(f"{exchange}:{asset}:{type(e).__name__}")
                continue
            for r in rows:
                k = (r["exchange"], r["asset"], r["day_utc"])
                st["new"] += k not in have
                st["changed"] += k in have and any(have[k][f] != str(r[f]) for f in ("open", "close", "volume"))
                have[k] = r
            if (exchange, asset, day.isoformat()) not in have:
                problems.append(f"{exchange}:{asset}:그날 값이 아직 없음")
    try:
        for r in market.fx_days(start, day, get):
            k = (r["day"], r["quote"])
            st["fx_new"] += k not in rates
            rates[k] = r
    except Exception as e:
        problems.append(f"fx:{type(e).__name__}")
    market._save(have, candles, market.C_FIELDS)
    market._save(rates, fx, market.F_FIELDS)
    if problems:
        raise Incomplete(f"시세·환율 {day}: {', '.join(problems)}")
    return st


def collect_packages(ds: str, path=extras.PKG, seed=extras.PKG_SEED, get=extras.http_json, pause=1.2) -> dict:
    import time

    end = data_day(ds) - timedelta(days=1)  # 어제 값도 덜 찬 경우가 있어 이틀 전까지
    start = end - timedelta(days=extras.PKG_OVERLAP)
    rows = extras._load(path, lambda r: (r["registry"], r["package"], r["day"]))
    st, problems = {"end": end.isoformat(), "new": 0, "changed": 0}, []
    for registry, package in extras.packages(seed):
        try:
            got = (extras.pypi_days if registry == "pypi" else extras.npm_days)(package, start, end, get)
        except Exception as e:
            problems.append(f"{registry}:{package}:{type(e).__name__}")
            continue
        for r in got:
            k = (r["registry"], r["package"], r["day"])
            st["new"] += k not in rows
            st["changed"] += k in rows and str(rows[k]["downloads"]) != str(r["downloads"])
            rows[k] = r
        time.sleep(pause if registry == "pypi" else pause / 4)
    extras._save(rows, path, extras.P_FIELDS)
    if problems:
        raise Incomplete(f"패키지 {start}~{end}: {', '.join(problems)}")
    return st


def collect_disasters(ds: str, **kw) -> dict:
    st = extras.collect_disasters(today=ds, **kw)
    if st["errors"]:
        raise Incomplete(f"재해 경보 {ds}: {', '.join(st['errors'])}")
    return st


def collect_jobs(ds: str, **kw) -> list[dict]:
    res = jobs.collect(today=ds, **kw)
    bad = [f"{e['source']}:{str(e['overlap'])[6:]}" for e in res if str(e["overlap"]).startswith("error")]
    if bad:
        raise Incomplete(f"채용 공고 {ds}: {', '.join(bad)}")
    return res


FACTS = {  # 그날 파티션으로 내보내는 표 → (질의, 정렬)
    "quakes": "select * from stg_quakes where cast(occurred_at_utc as date) = ? order by quake_id",
    "candles": "select * from stg_candles where day_utc = ? order by exchange, asset",
    "jobs": "select * exclude (last_seen) from fct_job_postings where cast(posted_at_utc as date) = ? order by job_key",
}


def export_day(ds: str, db: str, out: Path) -> dict:
    """그날의 지진·시세·공고를 파티션 파일로 내보내고, 행 수와 내용 지문을 돌려줍니다.

    같은 자료로 같은 날을 다시 돌리면 지문이 같습니다. 다르면 원본이 그 사이 고쳐진 것입니다.
    """
    day, h, st = data_day(ds).isoformat(), hashlib.sha256(), {}
    con = P._connect(db)
    try:
        for name, sql in FACTS.items():
            rows = con.execute(sql, [day]).fetchall()
            cols = [d[0] for d in con.description]
            h.update(repr((name, cols, rows)).encode())
            st[name] = len(rows)
            part = out / name / f"day={day}"
            part.mkdir(parents=True, exist_ok=True)
            tmp = part / ".part.tmp.csv"
            with tmp.open("w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                w.writerows(rows)
            os.replace(tmp, part / "part.csv")
    finally:
        con.close()
    return {"logical_date": ds, "data_day": day, **st, "sha": h.hexdigest()[:16]}


def record_day(row: dict, path: Path = DAYS) -> None:
    """실행 날짜마다 한 줄. 같은 날을 다시 돌리면 그 줄을 바꿉니다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = {}
    if path.exists():
        with path.open(encoding="utf-8", newline="") as f:
            rows = {r["logical_date"]: r for r in csv.DictReader(f)}
    rows[row["logical_date"]] = {k: row.get(k, "") for k in DAY_FIELDS}
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=DAY_FIELDS)
        w.writeheader()
        w.writerows(rows[k] for k in sorted(rows))
    os.replace(tmp, path)


# ── 결과 받아들이기 ─────────────────────────────────────────────────────
OUTPUTS = ["data", "state", "docs"]


def _git(*args: str, root: Path) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def commit_records(root: Path = ROOT, note: str = "") -> bool:
    """Airflow 를 닫은 뒤, DB 에서 꺼낸 실행 기록과 화면을 커밋합니다."""
    _git("add", "--", "runs/airflow", "docs/airflow", root=root)
    if not _git("diff", "--cached", "--name-only", root=root).strip():
        return False
    _git("commit", "-qm", f"airflow: 실행 기록{note}", root=root)
    return True


def accept(ds: str, ok: bool, root: Path = ROOT, keep_runs: bool = True) -> str:
    """성공한 날의 결과만 저장소에 남깁니다. 날짜 하나가 커밋 하나입니다.

    dbt 테스트에 걸린 날은 받은 자료·이력·대시보드를 어제 것으로 되돌리고 실행 기록만 남깁니다.
    나쁜 자료가 저장소에 들어가면 다음 날 실행까지 같은 이유로 막히기 때문입니다.
    """
    if not ok:
        undo = OUTPUTS if keep_runs else [*OUTPUTS, "runs"]  # 훈련이면 실행 기록도 되돌림
        _git("checkout", "--", *undo, root=root)
        _git("clean", "-fdq", "--", *undo, root=root)
    if not keep_runs:
        return "되돌림"
    paths = [*(OUTPUTS if ok else []), "runs"]
    facts = root.parent / "scripts" / "check_numbers.py"
    if ok and facts.exists():
        subprocess.run(["python", str(facts), "facts"], check=True, capture_output=True)
        paths.append("../facts.json")
    _git("add", "--", *paths, root=root)
    if not _git("diff", "--cached", "--name-only", root=root).strip():
        return "변경 없음"
    _git("commit", "-qm", f"airflow: warehouse {ds}" + ("" if ok else " (실패 기록)"), root=root)
    return _git("rev-parse", "--short", "HEAD", root=root).strip()
