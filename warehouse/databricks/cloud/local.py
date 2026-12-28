"""계정 없이 확인하기: 이 컴퓨터의 Spark + Delta Lake 에서 같은 dbt 프로젝트를 돌리고 DuckDB 결과와 대조합니다.

    python -m cloud.local              # 원본 넣기 → dbt build → 표마다 대조
    python -m cloud.local --rerun      # 이어서 한 번 더: 지진 한 건을 고쳐 증분·이력이 맞게 움직이는지까지

Databricks 그 자체는 아닙니다. 확인되는 것은 SQL 문법·값·Delta MERGE 이고, 로그인·업로드·웨어하우스는 cloud.databricks 에서 봅니다.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import compare as C
from . import raw as R

os.environ["TZ"] = "UTC"
os.environ.setdefault("DBT_SEND_ANONYMOUS_USAGE_STATS", "false")
time.tzset()

WORK = R.HERE / "target" / "local"


def session():
    from delta import configure_spark_with_delta_pip
    from pyspark.sql import SparkSession

    b = (
        SparkSession.builder.master("local[4]")
        .appName("warehouse")
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
        .config("spark.sql.warehouse.dir", str(WORK / "spark"))
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.sql.shuffle.partitions", "4")
        .config("spark.databricks.delta.snapshotPartitions", "2")
        .config("spark.ui.enabled", "false")
        .config("spark.ui.showConsoleProgress", "false")
        .config("spark.driver.memory", "4g")
    )
    spark = configure_spark_with_delta_pip(b).getOrCreate()
    spark.sparkContext.setLogLevel("ERROR")
    return spark


def load(spark, tmp: Path) -> None:
    spark.sql("create schema if not exists raw")
    for name in R.FILES:
        path, cols, n = R.prepare(name, tmp)
        df = spark.read.csv(
            str(path), header=True, schema=", ".join(f"{c} string" for c in cols), multiLine=True, escape='"'
        )
        df.write.format("delta").mode("overwrite").saveAsTable(f"raw.{name}")
        R.check_count(name, n, spark.table(f"raw.{name}").count())


def dbt_local(*extra: str) -> None:
    from dbt.cli.main import dbtRunner

    where = ["--project-dir", str(R.HERE), "--profiles-dir", str(R.HERE)]
    res = dbtRunner().invoke(["build", "--target", "local", *where, "--quiet", *extra])
    if not res.success:
        for r in getattr(res.result, "results", None) or []:
            if r.status in ("error", "fail"):
                print(f"  {r.node.name}: {(r.message or '')[:600]}")
        raise SystemExit("옮긴 쪽 dbt build 실패")
    done = [str(r.status) for r in res.result.results]
    print(
        f"Spark dbt build: {len(done)}개 (통과 {done.count('pass')}, 만듦 {done.count('success')}, 경고 {done.count('warn')})"
    )


def dbt_duckdb(db: Path, *extra: str) -> None:
    """원본 프로젝트를 새 DuckDB 파일에 돌림. 매일 도는 쪽의 파일은 건드리지 않음."""
    cmd = ["dbt", "build", "--profiles-dir", ".", "--quiet", "--target-path", str(WORK / "duckdb-target"), *extra]
    env = {**os.environ, "WH_DB": str(db), "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"}
    subprocess.run(cmd, cwd=R.HERE.parent, env=env, check=True)


def fetch_from(spark):
    def fetch(table):
        df = spark.table(f"warehouse.{table}")
        return df.columns, [tuple(r) for r in df.collect()]

    return fetch


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rerun", action="store_true")
    a = ap.parse_args()
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    db = WORK / "original.duckdb"
    dbt_duckdb(db)
    spark = session()
    with tempfile.TemporaryDirectory() as tmp:
        load(spark, Path(tmp))
    dbt_local()
    mine, orig = R.HERE / "target/manifest.json", WORK / "duckdb-target/manifest.json"
    names = C.tables(orig)
    if C.test_names(orig) - C.test_names(mine):
        raise SystemExit(f"옮기지 않은 테스트: {sorted(C.test_names(orig) - C.test_names(mine))}")
    if names != C.tables(mine):
        raise SystemExit(f"한쪽에만 있는 모델: {sorted(set(names) ^ set(C.tables(mine)))}")
    result = C.compare(db, names, fetch_from(spark))
    print(C.summary(result))
    failed = any(r["diff"] for r in result.values())
    if a.rerun:
        failed |= rerun(spark, db, names)
    return 1 if failed else 0


def rerun(spark, db: Path, names: list[str]) -> bool:
    """USGS 가 지난 지진 한 건의 규모를 고친 날을 흉내: 증분은 그 묶음만 바꾸고, 이력은 옛 판을 닫고 새 판을 더해야 함."""
    q = spark.sql(
        "select id, cast(mag as double) + 0.3 as mag from raw.quakes where type = 'earthquake' order by id"
    ).first()
    now = int(time.time() * 1000)
    edited = WORK / "quakes_edited.csv"
    src = (R.REPO / R.FILES["quakes"][0]).read_text(encoding="utf-8").splitlines()
    import csv

    rows = list(csv.reader(src))
    head = rows[0]
    for r in rows[1:]:
        if r[0] == q.id:
            r[head.index("mag")], r[head.index("updated")] = f"{q.mag:.1f}", str(now)
    with edited.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(rows)
    spark.sql(f"update raw.quakes set mag = '{q.mag:.1f}', updated = '{now}' where id = '{q.id}'")
    only = ("--select", "stg_quakes+")
    dbt_duckdb(db, *only, "--vars", f'{{"quakes_csv": "{edited}"}}')
    dbt_local(*only)
    names = [n for n in names if "quake" in n or n == "dim_region"]
    result = C.compare(db, names, fetch_from(spark))
    print(f"다시 돌림 (지진 {q.id} 를 고침): " + C.summary(result))
    versions = spark.sql(
        f"select count(*) n, count(dbt_valid_to) closed from warehouse.snap_quakes where quake_id = '{q.id}'"
    ).first()
    merged = spark.sql("describe history warehouse.fct_quakes_monthly").first()
    print(
        f"  이력: {versions.n}판, 닫힌 판 {versions.closed} · 증분: {merged.operation} {merged.operationMetrics.get('numTargetRowsUpdated')}행 바꿈"
    )
    ok = versions.n == 2 and versions.closed == 1 and merged.operation == "MERGE"
    return any(r["diff"] for r in result.values()) or not ok


if __name__ == "__main__":
    raise SystemExit(main())
