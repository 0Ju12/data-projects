"""Airflow DAG — 매일: 수집 4개 → 원본 확인 → dbt build → 그날 파티션 내보내기·대시보드 → 결과 받아들이기

작업은 얇은 껍데기이고, 실제 일은 wh.pipeline 과 wh.daily 의 함수가 합니다 (명령줄·테스트와 같은 코드).
- 실행 날짜 ds 는 UTC 0시(한국 9시). 그때 막 끝난 하루(ds − 1)를 받습니다.
- 놓친 날: catchup=True 라, 스케줄러가 하루 이상 꺼져 있었으면 다음에 열릴 때 빠진 날을 차례로 돌립니다.
- 재시도: 수집은 1~2분, 2~4분, 4~8분 뒤로 간격을 벌리며 3번까지. dbt 테스트 실패는 다시 돌려도 같으므로 바로 멈춥니다.
- 알림: 재시도를 다 쓰면 GitHub 이슈 (wh.alert)
- 지난 날 다시 돌리기: `airflow backfill create --dag-id warehouse_daily --from-date … --to-date … --reprocess-behavior completed`
- 훈련: `airflow dags trigger warehouse_daily --conf '{"drill": {"collect_market": 2}}'` 는 그 작업을 2번 일부러 실패시키고,
  `{"drill": {"bad_data": 1}}` 는 잘못된 시세 한 줄을 넣어 dbt 테스트가 막는지 봅니다. 훈련 결과는 저장소에 남기지 않습니다.
- dbt 는 DBT_BIN 환경변수로 다른 가상환경의 것을 씁니다 (Airflow 와 의존성이 부딪히지 않게)
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from airflow.exceptions import AirflowFailException, AirflowSkipException
from airflow.sdk import DAG, get_current_context, task

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from wh import alert  # noqa: E402

DB = str(ROOT / "target" / "warehouse.duckdb")
FIRST_DAY = datetime.fromisoformat(os.environ.get("AIRFLOW_FIRST_DAY", "2025-01-01")).replace(tzinfo=timezone.utc)
RETRY_BASE = timedelta(seconds=int(os.environ.get("AIRFLOW_RETRY_SECONDS", "60")))


def drill() -> dict:
    """훈련 실행이면 설정을 돌려주고, 이 작업을 실패시킬 차례면 실패시킵니다."""
    c = get_current_context()
    spec = (c["dag_run"].conf or {}).get("drill") or {}
    ti = c["ti"]
    if ti.try_number <= int(spec.get(ti.task_id, 0)):
        raise ConnectionError(f"훈련: {ti.task_id} 를 일부러 실패시킴 ({ti.try_number}번째 시도)")
    return spec


with DAG(
    dag_id="warehouse_daily",
    start_date=FIRST_DAY,
    schedule="0 0 * * *",
    catchup=os.environ.get("AIRFLOW_CATCHUP", "0") == "1",
    max_active_runs=1,  # 같은 DuckDB 파일을 동시에 쓰지 않도록
    is_paused_upon_creation=False,
    dagrun_timeout=timedelta(minutes=40),
    default_args={
        "retries": 3,
        "retry_delay": RETRY_BASE,
        "retry_exponential_backoff": True,
        "execution_timeout": timedelta(minutes=10),
        "on_retry_callback": alert.on_retry,
        "on_failure_callback": alert.on_failure,
    },
    tags=["warehouse", "dbt"],
) as dag:

    @task
    def collect_jobs(ds: str | None = None) -> list:
        """'최근 공고 N건'만 주는 피드라 지난 날 몫은 다시 받을 수 없습니다 → 뒤늦게 돌리는 날은 건너뜀"""
        from wh import daily

        drill()
        if daily.is_late(ds):
            raise AirflowSkipException(f"{ds}: 지난 날의 공고 목록은 다시 받을 수 없음")
        return daily.collect_jobs(ds)

    @task
    def collect_market(ds: str | None = None) -> dict:
        from wh import daily

        drill()
        return daily.collect_market(ds)

    @task
    def collect_packages(ds: str | None = None) -> dict:
        from wh import daily

        drill()
        return daily.collect_packages(ds)

    @task
    def collect_disasters(ds: str | None = None) -> dict:
        from wh import daily

        drill()
        return daily.collect_disasters(ds)

    @task(trigger_rule="all_done")
    def check_sources() -> dict:
        """수집이 실패했어도 모아 둔 자료로 계속합니다. 파일이 없거나 열이 빠졌으면 여기서 멈춥니다."""
        from wh import pipeline as P

        if drill().get("bad_data"):
            f = ROOT / "data" / "market_candles.csv"
            head, *_, last = f.read_text(encoding="utf-8").splitlines()
            row = dict(zip(head.split(","), last.split(",")))
            row |= {"day_utc": "2020-01-01", "low": "999999999"}  # 저가가 고가보다 높은 봉
            with f.open("a", encoding="utf-8") as out:
                out.write(",".join(row.values()) + "\n")
        try:
            return P.check_sources()
        except P.SourceError as e:
            raise AirflowFailException(str(e)) from e

    @task
    def dbt_build(src: dict) -> dict:
        from wh import pipeline as P

        drill()
        Path(DB).unlink(missing_ok=True)  # 앞 날짜나 막힌 실행의 표가 섞이지 않게 매번 새로 만듦
        (ROOT / "target" / "run_results.json").unlink(missing_ok=True)
        P.restore_state(DB, ROOT / "state")  # 어제까지의 변경 이력 위에 이어 쌓기
        p = P.dbt(["build"], db=DB)
        if not (ROOT / "target" / "run_results.json").exists():
            raise RuntimeError(f"dbt 가 끝까지 돌지 못함:\n{(p.stdout or p.stderr)[-1500:]}")
        summary = P.run_results(ROOT / "target")
        if p.returncode != 0:
            raise AirflowFailException(f"dbt 테스트에 걸림: {', '.join(summary['failed'])}")
        P.save_state(DB, ROOT / "state")
        return summary

    @task(retries=1)
    def export_partition(summary: dict, ds: str | None = None) -> dict:
        """그날(ds − 1)의 지진·시세·공고 파티션. 전력 수요는 2025년 자료뿐이라 월·일을 2025년으로 옮겨 내보냅니다."""
        from wh import daily
        from wh import pipeline as P

        drill()
        demand = P.export_day(P.map_to_data_year(ds), DB, ROOT / "exports")
        return daily.export_day(ds, DB, ROOT / "exports") | {"demand_rows": demand["rows"]}

    @task(trigger_rule="all_done", retries=0)
    def record(ds: str | None = None, ti=None, dag_run=None) -> dict:
        """앞에서 막혔어도 실행 기록은 남깁니다 (runs/history.csv · runs/airflow/days.csv)"""
        from wh import daily
        from wh import pipeline as P

        built, exported = ti.xcom_pull(task_ids="dbt_build"), ti.xcom_pull(task_ids="export_partition")
        src, ok = ti.xcom_pull(task_ids="check_sources"), bool(built and exported)
        row = {
            "run_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "logical_date": ds,
            "status": "success" if ok else "failed",
        }
        row.update({k: v for k, v in (built or {}).items() if k in P.RUN_FIELDS})
        if src:
            row["sources_sha"] = "-".join(src[k]["sha"][:6] for k in P.SOURCES)
        if ok:
            row["exported_rows"] = exported["demand_rows"]
            row.update(P.table_counts(DB))
            daily.record_day(exported | {"late": int(daily.is_late(ds))})
        P.record_run(ROOT / "runs" / "history.csv", row)
        return {"ok": ok}

    @task(retries=1)
    def report(summary: dict) -> str:
        from wh.report import build_report

        drill()
        return str(build_report())

    @task(trigger_rule="all_done", retries=0, on_failure_callback=None)  # 알림은 막힌 작업이 이미 보냄
    def finish(ds: str | None = None, ti=None, dag_run=None) -> dict:
        """성공한 날의 결과만 받아들이고, 실행 전체의 성패를 정합니다.

        그래프의 마지막 작업이라 이 작업의 결과가 곧 DAG 실행의 결과입니다. 앞에서 dbt 가 막혔으면 여기서도 실패로
        끝내야 all_done 때문에 실행 전체가 '성공'으로 보이는 일이 없습니다. 수집 하나가 끝내 실패한 날은 모아 둔
        자료로 대시보드를 냈으므로 성공이되, 빠진 출처를 돌려주고 알림 이슈는 열어 둡니다.
        """
        from wh import daily

        ok = bool(ti.xcom_pull(task_ids="report")) and (ti.xcom_pull(task_ids="record") or {}).get("ok", False)
        is_drill = bool((dag_run.conf or {}).get("drill"))
        collectors = ["collect_jobs", "collect_market", "collect_packages", "collect_disasters"]
        skipped = {"collect_jobs"} if daily.is_late(ds) else set()
        missing = [c for c in collectors if c not in skipped and ti.xcom_pull(task_ids=c) is None]
        if os.environ.get("AIRFLOW_ACCEPT") == "1":
            daily.accept(ds, ok and not is_drill, keep_runs=not is_drill)
        if is_drill:
            alert.resolve("훈련이 끝나서 닫습니다.", drill=True)
        elif ok and not missing:
            alert.resolve(f"{ds} 실행이 모두 성공해서 닫습니다.")
        if not ok:
            raise AirflowFailException("대시보드를 새로 내지 못한 날입니다. 어제 것을 그대로 둡니다.")
        return {"missing": missing}

    s = check_sources()
    [collect_jobs(), collect_market(), collect_packages(), collect_disasters()] >> s
    b = dbt_build(s)
    c = record()
    r = report(b)
    export_partition(b) >> c >> r >> finish()
