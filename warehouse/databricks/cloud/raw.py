"""원본 CSV 10개의 위치와, 클라우드에 넣기 전에 하는 유일한 손질(한글 열 이름 → 영문)."""

import csv
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
REPO = HERE.parents[1]

HOURS = {f"{h}시": f"h{h:02d}" for h in range(1, 25)}
FILES = {
    "quakes": ("geo-data-pipeline/data/events.csv", {}),
    "demand": ("power-demand/data/kpx_hourly_demand_2025.csv", {"날짜": "demand_date", **HOURS}),
    "weather": (
        "power-demand/data/weather_2025.csv",
        {
            "서울": "temp_seoul",
            "부산": "temp_busan",
            "대전": "temp_daejeon",
            "광주": "temp_gwangju",
            "mean": "temp_mean",
        },
    ),
    "solar": ("warehouse/data/solar_2025.csv", {}),
    "jobs": ("warehouse/data/jobs.csv", {}),
    "jobs_fetch": ("warehouse/data/jobs_fetch_log.csv", {"new": "new_jobs"}),
    "candles": ("warehouse/data/market_candles.csv", {}),
    "fx": ("warehouse/data/fx_rates.csv", {}),
    "pkg": ("warehouse/data/pkg_downloads.csv", {}),
    "disasters": ("warehouse/data/disasters.csv", {}),
}


def prepare(name: str, out_dir: Path) -> tuple[Path, list[str], int]:
    """열 이름만 바꾼 사본을 만들고 (파일, 열 이름, 행 수)를 돌려줌. 행 수는 넣은 뒤 대조에 씀."""
    path, rename = FILES[name]
    out = out_dir / f"{name}.csv"
    with (REPO / path).open(encoding="utf-8", newline="") as src, out.open("w", encoding="utf-8", newline="") as dst:
        rows, w = csv.reader(src), csv.writer(dst, lineterminator="\n")
        cols = [rename.get(c, c) for c in next(rows)]
        bad = [c for c in cols if not c.isascii() or not c.replace("_", "").isalnum()]
        if bad:
            raise ValueError(f"{name}: 이름을 정하지 않은 열 {bad}")
        w.writerow(cols)
        n = 0
        for r in rows:
            w.writerow(r)
            n += 1
    if n == 0:
        raise ValueError(f"{name}: 원본이 비어 있음")
    return out, cols, n


def check_count(name: str, expected: int, loaded: int) -> None:
    if loaded != expected:
        raise RuntimeError(f"raw.{name}: CSV {expected}행인데 표에는 {loaded}행 (따옴표·줄바꿈 해석을 확인)")
