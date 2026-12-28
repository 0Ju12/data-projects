"""README 에 적은 숫자가 실제 결과 파일·테스트 수와 같은지 확인합니다.

면접관이 README 의 숫자와 결과 파일이 다른 것을 먼저 찾으면 나머지 숫자도 믿기 어렵습니다.
그래서 숫자를 손으로 고치는 대신, 결과 파일에서 다시 읽어 문서와 대조하고 다르면 CI 를 실패시킵니다.

    python scripts/check_numbers.py                 # 결과 숫자·프로젝트 수 (네트워크 없음)
    python scripts/check_numbers.py facts           # facts.json 다시 쓰기 (포트폴리오가 이 파일과 대조)
    python scripts/check_numbers.py tests DIR LOG   # DIR 의 실제 테스트 수(LOG = pytest·Django 출력)가 README 와 같은지

규칙
- 고정된 결과(전력 예측·설비 진단·발전 비중): 문서에 그 값이 글자 그대로 있어야 함.
- 매일 바뀌는 결과(지진 b값): 문서의 값이 오늘 추정의 ±2σ 안이면 통과. 벗어나면 문서를 고칠 때.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOT_PROJECTS = {"scripts", ".github"}


def dig(path: str, dotted: str):
    v = json.loads((ROOT / path).read_text(encoding="utf-8"))
    for k in dotted.split("."):
        v = v[k]
    return v


def owid(country: str, year: str, col: str) -> float:
    with (ROOT / "energy-transition/data/owid_yearly.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["country"] == country and r["year"] == year:
                return float(r[col])
    raise KeyError((country, year, col))


def pm(path: str, dotted: str) -> str:
    d = dig(path, dotted)
    return f"{d['mean']:.2f} ± {d['std']:.2f}"


SENSOR = "sensor-anomaly/reports/results.json"
POWER = "power-demand/reports/results.json"

# (이름, 값을 만드는 함수, 그 값이 글자 그대로 있어야 하는 문서들)
CLAIMS = [
    (
        "전력 예측 MAPE (롤링 CV로 고른 앙상블)",
        lambda: f"{dig(POWER, 'selection.selected_test.mape'):.2f}",
        ["README.md", "power-demand/README.md"],
    ),
    (
        "전력 예측 MAPE (기온 예보 없이)",
        lambda: f"{dig(POWER, 'selection.selected_without_temperature_test.mape'):.2f}",
        ["README.md", "power-demand/README.md"],
    ),
    (
        "일 최대수요 MAPE",
        lambda: f"{dig(POWER, 'selection.selected_test.peak_mape'):.2f}",
        ["README.md", "power-demand/README.md"],
    ),
    (
        "기준선(지난주 같은 시각) MAPE",
        lambda: f"{dig(POWER, 'results.naive_week.mape'):.2f}",
        ["power-demand/README.md"],
    ),
    (
        "밸브 진단 RF (시계열 CV 5겹)",
        lambda: pm(SENSOR, "diagnosis_cv.valve.random_forest.accuracy"),
        ["README.md", "sensor-anomaly/README.md"],
    ),
    (
        "밸브 진단 LDA (시계열 CV 5겹)",
        lambda: pm(SENSOR, "diagnosis_cv.valve.lda.accuracy"),
        ["README.md", "sensor-anomaly/README.md"],
    ),
    ("설비 사이클 수", lambda: f"{dig(SENSOR, 'dataset.cycles'):,}", ["README.md"]),
    (
        "한국 석탄 비중 2009",
        lambda: f"{owid('South Korea', '2009', 'coal_share_elec'):.1f}",
        ["README.md", "energy-transition/README.md"],
    ),
    (
        "한국 석탄 비중 2025",
        lambda: f"{owid('South Korea', '2025', 'coal_share_elec'):.1f}",
        ["README.md", "energy-transition/README.md"],
    ),
]

# 매일 바뀌는 값: (이름, 문서, 문서에서 값을 찾는 정규식, 오늘 값·σ)
LIVE = [
    (
        "동아시아 M4+ b값",
        "README.md",
        r"동아시아 M4\+ b = ([\d.]+) ± ([\d.]+)",
        lambda: next(
            (r["gr"]["b"], r["gr"]["sigma"])
            for r in dig("geo-data-pipeline/data/summary.json", "regions")
            if r["region"].startswith("동아시아")
        ),
    ),
]


def projects() -> list[str]:
    return sorted(
        p.name
        for p in ROOT.iterdir()
        if p.is_dir() and not p.name.startswith(".") and p.name not in NOT_PROJECTS and (p / "README.md").exists()
    )


def readme_test_counts() -> dict[str, int]:
    """루트 README 의 '테스트 수: geo 11 · sensor 8 …' 줄 → {이름: 수}"""
    line = next(
        ln for ln in (ROOT / "README.md").read_text(encoding="utf-8").splitlines() if ln.startswith("테스트 수:")
    )
    return {k: int(v) for k, v in re.findall(r"([\w-]+) (\d+)", line.split(":", 1)[1])}


# README 의 짧은 이름 → 폴더
SHORT = {"geo": "geo-data-pipeline", "sensor": "sensor-anomaly", "power": "power-demand", "dart": "dart-analyzer"}
SHORT |= {"wildfire": "wildfire-watch", "agent": "data-agent", "energy": "energy-transition", "crash": "crash-hotspots"}


def folder_of(short: str) -> str:
    return SHORT.get(short, short)


def check_claims() -> list[str]:
    errors = []
    for name, value, docs in CLAIMS:
        v = value()
        for doc in docs:
            if v not in (ROOT / doc).read_text(encoding="utf-8"):
                errors.append(f"{doc}: '{name}' 결과 파일 값 {v} 이(가) 문서에 없음")
    for name, doc, pattern, today in LIVE:
        m = re.search(pattern, (ROOT / doc).read_text(encoding="utf-8"))
        b, s = today()
        if not m:
            errors.append(f"{doc}: '{name}' 를 찾지 못함")
        elif abs(float(m.group(1)) - b) > 2 * s:
            errors.append(f"{doc}: '{name}' 문서 {m.group(1)} ↔ 오늘 {b} ± {s} (2σ 밖 — 문서를 고칠 때)")
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    names = projects()
    m = re.search(r"프로젝트 (\d+)개", text)
    if not m or int(m.group(1)) != len(names):
        errors.append(f"README.md: 프로젝트 수 {m and m.group(1)} ↔ 폴더 {len(names)}개")
    for n in names:
        if f"({n}/)" not in text:
            errors.append(f"README.md: {n}/ 폴더로 가는 링크가 없음")
    counts = readme_test_counts()
    tested = {folder_of(k) for k in counts}
    for n in names:
        if (ROOT / n / "tests").is_dir() and n not in tested and n != "project-lab":
            errors.append(f"README.md: 테스트 수 줄에 {n} 이(가) 빠짐")
    return errors


def count_from_log(text: str) -> int | None:
    """pytest '12 passed, 1 skipped' 또는 Django 'Ran 34 tests' → 실행한 테스트 수"""
    m = re.search(r"Ran (\d+) tests?", text)
    if m:
        return int(m.group(1))
    tail = [ln for ln in text.splitlines() if re.search(r"\d+ (passed|failed)", ln)]
    if not tail:
        return None
    return sum(int(n) for n, _ in re.findall(r"(\d+) (passed|failed|skipped|error)", tail[-1]))


def check_tests(folder: str, log: str) -> list[str]:
    n = count_from_log(Path(log).read_text(encoding="utf-8", errors="replace"))
    if n is None:
        return [f"{log}: 테스트 수를 읽지 못함"]
    errors = []
    want = {folder_of(k): v for k, v in readme_test_counts().items()}.get(folder)
    if want is None:
        errors.append(f"README.md: 테스트 수 줄에 {folder} 이(가) 없음 (실제 {n})")
    elif want != n:
        errors.append(f"README.md: {folder} 테스트 {want} ↔ 실제 {n}")
    own = (ROOT / folder / "README.md").read_text(encoding="utf-8")
    for m in re.finditer(r"#\s*(\d+) passed", own):
        if int(m.group(1)) != n:
            errors.append(f"{folder}/README.md: '{m.group(0)}' ↔ 실제 {n} passed")
    return errors


def facts() -> dict:
    """포트폴리오·이력서가 대조할 숫자. 결과 파일에서 다시 만들어 저장소에 둠."""
    out = {name: value() for name, value, _ in CLAIMS}
    for name, _, _, today in LIVE:
        b, s = today()
        out[name] = f"{b} ± {s}"
    out["프로젝트 수"] = len(projects())
    counts = readme_test_counts()
    out["자동 테스트 수"] = sum(counts.values())
    out["테스트가 있는 폴더 수"] = len(counts)
    return out | warehouse_facts()


def warehouse_facts() -> dict:
    """웨어하우스가 매일 새로 만드는 요약(warehouse/docs/summary.json)에서 포트폴리오가 인용하는 숫자."""
    f = ROOT / "warehouse/docs/summary.json"
    if not f.exists():
        return {}
    w = json.loads(f.read_text(encoding="utf-8"))
    out = {"웨어하우스 모델 수": w["models"], "dbt 테스트 수": w["dbt_tests"]}
    roles = w["roles"]
    if roles:
        out["데이터 직무 공고"] = {
            "건수": sum(r["postings"] for r in roles.values()),
            "시작": min(r["first_seen"] for r in roles.values()),
            "끝": max(r["last_seen"] for r in roles.values()),
            "직무": {k: {"건수": r["postings"], "기술": r["share_pct"]} for k, r in roles.items()},
        }
    return out


def main(argv: list[str]) -> int:
    if argv[:1] == ["facts"]:
        (ROOT / "facts.json").write_text(json.dumps(facts(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return 0
    errors = check_tests(argv[1], argv[2]) if argv[:1] == ["tests"] else check_claims()
    if not argv:
        saved = json.loads((ROOT / "facts.json").read_text(encoding="utf-8")) if (ROOT / "facts.json").exists() else {}
        fresh = facts()
        stale = [k for k in fresh if k not in LIVE_NAMES and saved.get(k) != fresh[k]]
        if stale:
            errors.append(
                f"facts.json 이 결과 파일과 다름 ({', '.join(stale)}) → python scripts/check_numbers.py facts"
            )
    for e in errors:
        print(f"::error::{e}" if "GITHUB_ACTIONS" in __import__("os").environ else e)
    print(f"숫자 대조: 문제 {len(errors)}건")
    return 1 if errors else 0


LIVE_NAMES = {name for name, *_ in LIVE} | {"데이터 직무 공고"}  # 공고는 매일 쌓여 바뀜

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
