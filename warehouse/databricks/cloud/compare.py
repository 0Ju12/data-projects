"""DuckDB 결과와 옮긴 쪽 결과를 표마다 대조. 행 수만이 아니라 모든 열의 값을 봅니다."""

import datetime as dt
import json
import math
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import duckdb

from .raw import FILES

HOME = Path(__file__).resolve().parents[2]  # warehouse/
REL = 1e-9  # 실수는 더하는 순서에 따라 끝자리가 달라질 수 있어, 상대 오차 10억분의 1 까지만 같다고 봄
SCD = ("dbt_scd_id", "dbt_updated_at", "dbt_valid_from", "dbt_valid_to")  # 실행 시각·해시라 두 쪽이 다른 것이 정상

RENAME = {"stg_demand_wide": FILES["demand"][1]}  # 옮기면서 열 이름을 영문으로 바꾼 표

Rows = tuple[list[str], list[tuple]]


def tables(manifest: Path) -> list[str]:
    """manifest.json 에서 모델·스냅샷 이름 (시드는 같은 파일을 그대로 넣으므로 뺌)."""
    nodes = json.loads(manifest.read_text(encoding="utf-8"))["nodes"].values()
    return sorted(n["name"] for n in nodes if n["resource_type"] in ("model", "snapshot"))


def test_names(manifest: Path) -> set[str]:
    nodes = json.loads(manifest.read_text(encoding="utf-8"))["nodes"].values()
    return {n["name"] for n in nodes if n["resource_type"] == "test"}


def clean(v):
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() and v.as_tuple().exponent >= 0 else float(v)
    if isinstance(v, dt.datetime):
        if v.tzinfo:
            v = v.astimezone(dt.timezone.utc).replace(tzinfo=None)
        return v.isoformat(timespec="milliseconds")
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


def order(row: tuple) -> tuple:
    exact = tuple("" if v is None else str(v) for v in row if not isinstance(v, float))
    return exact, tuple(v for v in row if isinstance(v, float))


def same(a, b) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        return a is not None and b is not None and math.isclose(a, b, rel_tol=REL, abs_tol=REL)
    return a == b


def places(values) -> int:
    """그 열이 소수 몇째 자리까지 반올림돼 있는지."""
    return max(
        (len(repr(v).partition(".")[2]) for v in values if isinstance(v, float) and "e" not in repr(v)), default=0
    )


def last_digit(p, q, d: int) -> bool:
    """반올림한 끝자리만 1 다른가. 16.825 처럼 딱 반에 걸린 값은 DuckDB 가 2진수 값으로, Spark 가 10진수 표기로
    반올림해 16.82 와 16.83 으로 갈립니다. 어느 쪽도 틀린 값이 아니어서 숨기지 않고 따로 셉니다."""
    return isinstance(p, float) and isinstance(q, float) and 0 < d <= 4 and abs(p - q) <= 1.001 * 10**-d


def diff(left: Rows, right: Rows) -> tuple[list[str], dict[str, int]]:
    """(다른 점을 적은 문장들, {열: 반올림 끝자리만 다른 칸 수}). 둘 다 비어 있으면 완전히 같음."""
    cols = [c for c in left[0] if c not in SCD]
    missing = sorted(set(cols) ^ {c for c in right[0] if c not in SCD})
    if missing:
        return [f"한쪽에만 있는 열: {missing}"], {}
    if len(left[1]) != len(right[1]):
        return [f"행 수 {len(left[1])} ↔ {len(right[1])}"], {}
    pick = [[side[0].index(c) for c in cols] for side in (left, right)]
    a, b = (
        sorted((tuple(clean(r[i]) for i in ix) for r in side[1]), key=order) for side, ix in zip((left, right), pick)
    )
    digits = [places([r[i] for r in a] + [r[i] for r in b]) for i in range(len(cols))]
    out, bad, rounded = [], {}, {}
    for x, y in zip(a, b):
        for c, d, p, q in zip(cols, digits, x, y):
            if same(p, q):
                continue
            if last_digit(p, q, d):
                rounded[c] = rounded.get(c, 0) + 1
            else:
                bad.setdefault(c, []).append((x[0], p, q))
    for c, hits in bad.items():
        k, p, q = hits[0]
        out.append(f"{c}: {len(hits)}행 다름 (예: {k} → {p!r} ↔ {q!r})")
    return out, rounded


def compare(db: Path, names: list[str], fetch: Callable[[str], Rows]) -> dict:
    """{표: {rows, columns, diff}}. fetch 는 옮긴 쪽 표를 (열, 행들)로 돌려주는 함수."""
    out = {}
    with duckdb.connect(str(db), read_only=True) as con:
        con.execute(f"set file_search_path = '{HOME}'")  # 원본의 staging 은 CSV 를 상대 경로로 읽는 뷰
        for t in names:
            cur = con.execute(f'select * from "{t}"')
            left = ([RENAME.get(t, {}).get(d[0], d[0]) for d in cur.description], cur.fetchall())
            problems, rounded = diff(left, fetch(t))
            out[t] = {"rows": len(left[1]), "columns": len(left[0]), "diff": problems, "last_digit": rounded}
    return out


def summary(result: dict) -> str:
    bad = {t: r["diff"] for t, r in result.items() if r["diff"]}
    near = {t: r["last_digit"] for t, r in result.items() if r["last_digit"] and not r["diff"]}
    cells = sum(r["rows"] * r["columns"] for r in result.values())
    lines = [
        f"표 {len(result)}개({cells:,}칸): 완전히 같음 {len(result) - len(bad) - len(near)}개, 반올림 끝자리만 다름 {len(near)}개, 다름 {len(bad)}개"
    ]
    lines += [f"  끝자리 {t}: " + ", ".join(f"{c} {n}칸" for c, n in cs.items()) for t, cs in near.items()]
    lines += [f"  다름 {t}: {'; '.join(d)}" for t, d in bad.items()]
    return "\n".join(lines)
