"""Databricks 에 올리기: 원본 넣기 → dbt build → DuckDB 결과와 표마다 대조 → 기록.

    export DATABRICKS_HOST=…  DATABRICKS_HTTP_PATH=…  DATABRICKS_TOKEN=…    # 값은 파일에 적지 않음
    python -m cloud.remote

1. CSV 를 Unity Catalog 볼륨(raw.files)에 올리고, 글자 그대로 Delta 표(raw.*)로 만듦 — 형 변환은 dbt staging 의 일
2. dbt build --target cloud (모델·시드·이력·테스트)
3. 같은 CSV 로 DuckDB 원본도 새로 만들어 모든 표를 대조하고 target/cloud_run.json 에 남김
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import compare as C
from . import raw as R

NEED = ("DATABRICKS_HOST", "DATABRICKS_HTTP_PATH", "DATABRICKS_TOKEN")
CATALOG = os.environ.get("DATABRICKS_CATALOG") or "workspace"
WORK = R.HERE / "target" / "cloud"


def load_sql(name: str, cols: list[str], local: Path, catalog: str = CATALOG) -> list[str]:
    """파일 하나를 올려 표로 만드는 문장들. 열 이름은 raw.prepare 가 영문·숫자·밑줄만 남는지 확인한 것."""
    volume = f"/Volumes/{catalog}/raw/files/{name}.csv"
    schema = ", ".join(f"`{c}` STRING" for c in cols)
    names = ", ".join(f"`{c}`" for c in cols)
    return [
        f"PUT '{local}' INTO '{volume}' OVERWRITE",
        f"CREATE OR REPLACE TABLE `{catalog}`.`raw`.`{name}` AS SELECT {names} FROM read_files('{volume}', "
        f"format => 'csv', header => true, multiLine => true, escape => '\"', mode => 'FAILFAST', schema => '{schema}')",
    ]


def load(cur, tmp: Path, catalog: str = CATALOG) -> dict[str, int]:
    cur.execute(f"CREATE SCHEMA IF NOT EXISTS `{catalog}`.`raw`")
    cur.execute(f"CREATE VOLUME IF NOT EXISTS `{catalog}`.`raw`.`files`")
    counts = {}
    for name in R.FILES:
        path, cols, n = R.prepare(name, tmp)
        for stmt in load_sql(name, cols, path, catalog):
            cur.execute(stmt)
        cur.execute(f"SELECT count(*) FROM `{catalog}`.`raw`.`{name}`")
        R.check_count(name, n, cur.fetchone()[0])
        counts[name] = n
    return counts


def dbt(cwd: Path, *args: str, **env: str) -> None:
    path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"
    full = {**os.environ, "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "PATH": path, **env}
    subprocess.run(["dbt", "build", "--profiles-dir", ".", *args], cwd=cwd, env=full, check=True)


def main() -> int:
    missing = [k for k in NEED if not os.environ.get(k)]
    if missing:
        print(f"환경변수가 없습니다: {', '.join(missing)}")
        return 2
    os.environ["DATABRICKS_HOST"] = os.environ["DATABRICKS_HOST"].strip().removeprefix("https://").split("/")[0]
    from databricks import sql

    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    t0 = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        with (
            sql.connect(
                server_hostname=os.environ["DATABRICKS_HOST"],
                http_path=os.environ["DATABRICKS_HTTP_PATH"],
                access_token=os.environ["DATABRICKS_TOKEN"],
                staging_allowed_local_path=tmp,
                session_configuration={"timezone": "UTC"},
            ) as con,
            con.cursor() as cur,
        ):
            counts = load(cur, Path(tmp))
            t1 = time.time()
            dbt(R.HERE, "--target", "cloud")
            t2 = time.time()
            db = WORK / "original.duckdb"
            dbt(R.HERE.parent, "--quiet", "--target-path", str(WORK / "duckdb-target"), WH_DB=str(db))

            def fetch(table):
                cur.execute(f"SELECT * FROM `{CATALOG}`.`warehouse`.`{table}`")
                return [d[0] for d in cur.description], [tuple(r) for r in cur.fetchall()]

            result = C.compare(db, C.tables(WORK / "duckdb-target/manifest.json"), fetch)
            cur.execute("SELECT current_version().dbsql_version")
            version = cur.fetchone()[0]
    print(C.summary(result))
    record = {
        "ran_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0)),
        "dbsql_version": version,
        "seconds": {"load": round(t1 - t0), "dbt_build": round(t2 - t1)},
        "raw_rows": counts,
        "tables": result,
    }
    (WORK / "cloud_run.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if any(r["diff"] for r in result.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
