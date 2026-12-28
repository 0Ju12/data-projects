"""Airflow 실행 기록 — 메타데이터 DB 에서 시도(try) 하나하나까지 꺼내 파일로 남기고, 보여 줄 화면을 만듭니다.

runs/airflow/runs.jsonl    DAG 실행마다 한 줄: 작업별 결과와 시도 목록(시작 시각·걸린 초·오류 문장)
runs/airflow/opens.jsonl   Airflow 를 연 기록: 언제, 왜(예약·다시 열기·지난 날·훈련), 몇 분, 무엇을 돌렸는지
docs/airflow/index.html    위 두 파일로 만든 화면

숫자는 모두 Airflow 가 스스로 적은 DB 에서 옵니다. 화면에 쓰려고 따로 세지 않습니다.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "runs" / "airflow" / "runs.jsonl"
OPENS = ROOT / "runs" / "airflow" / "opens.jsonl"
PAGE = ROOT / "docs" / "airflow" / "index.html"
TASKS = [
    *("collect_jobs", "collect_market", "collect_packages", "collect_disasters"),
    *("check_sources", "dbt_build", "export_partition", "record", "report", "finish"),
]


def load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def merge(path: Path, new: list[dict], key: str, sort) -> None:
    rows = {r[key]: r for r in load(path)} | {r[key]: r for r in new}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        "".join(
            json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in sorted(rows.values(), key=sort)
        ),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _iso(t: datetime | None) -> str | None:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def export(sql, dag_id: str, since: datetime, events: Path) -> list[dict]:
    """이번에 열린 동안 움직인 DAG 실행. sql(질의, 인자) → 행 목록."""
    errors = {(e["run_id"], e["task"], e["try"]): e["error"] for e in load(events)}
    out = []
    for run_id, rtype, logical, start, end, state, conf in sql(
        "select run_id, run_type, logical_date, start_date, end_date, state, conf from dag_run "
        "where dag_id=%s and (updated_at >= %s or end_date >= %s) and start_date is not null order by logical_date",
        (dag_id, since, since),
    ):
        tasks: dict = {}
        # 재시도 전의 시도는 working_set 이 비어 있는 줄로 남음 (Airflow 3.4). 시작하지 못하고 밀려난 줄은 시도가 아님
        for task, tstate, n, t0, t1, live in sql(
            "select task_id, state, try_number, start_date, end_date, working_set from task_instance "
            "where dag_id=%s and run_id=%s and coalesce(archived_reason,'') <> 'superseded' order by task_id, try_number",
            (dag_id, run_id),
        ):
            t = tasks.setdefault(task, {"state": None, "tries": []})
            if live:
                t["state"] = tstate
            if t0 and n:  # 앞에서 막혀 돌지 않은 작업은 시도가 아님
                a = {"n": n, "state": tstate, "at": _iso(t0), "s": round((t1 - t0).total_seconds(), 1) if t1 else None}
                if errors.get((run_id, task, n)):
                    a["error"] = errors[run_id, task, n]
                t["tries"].append(a)
        out.append(
            {
                "run_id": run_id,
                "type": rtype,
                "drill": bool((conf or {}).get("drill")) if isinstance(conf, dict) else run_id.startswith("drill__"),
                "ds": logical.astimezone(timezone.utc).date().isoformat(),
                "start": _iso(start),
                "end": _iso(end),
                "state": state,
                "tasks": {k: tasks[k] for k in TASKS if k in tasks},
            }
        )
    return out


def summary(runs: list[dict]) -> dict:
    """화면 위쪽 숫자. 훈련은 빼고 셉니다."""
    real = [r for r in runs if not r.get("drill")]
    failed_tries = lambda r: sum(a["state"] == "failed" for t in r["tasks"].values() for a in t["tries"])
    ok = [r for r in real if r["state"] == "success"]
    return {
        "days": len({r["ds"] for r in real}),
        "ok": len(ok),
        "runs": len(real),
        "clean": sum(failed_tries(r) == 0 for r in ok),
        "recovered": sum(
            any(
                t["state"] == "success" and any(a["state"] == "failed" for a in t["tries"]) for t in r["tasks"].values()
            )
            for r in ok
        ),
        "late": sum((r["start"] or "")[:10] > r["ds"] for r in real),
        "drills": len(runs) - len(real),
        "first": min((r["ds"] for r in real), default=None),
        "last": max((r["ds"] for r in real), default=None),
    }


def build_page(runs: Path = RUNS, opens: Path = OPENS, out: Path = PAGE) -> Path:
    rs = load(runs)
    data = {"summary": summary(rs), "tasks": TASKS, "runs": rs[-60:], "opens": load(opens)[-30:]}
    tpl = (Path(__file__).parent / "airflow_page.html").read_text(encoding="utf-8")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        tpl.replace("__DATA__", json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")),
        encoding="utf-8",
    )
    return out
