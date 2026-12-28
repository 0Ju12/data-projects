"""매일 실전 채점: 내일 24시간을 오늘 밤에 예측해 남기고, 그날이 지나면 실제 수요와 견줍니다.

    python -m powerfc.live tick --dir live     # 검사 → 채점 → 내일 예측 (매일 밤에는 powerfc.nightly 가 부름)
    python -m powerfc.live verify --dir live   # 예측을 고치거나 늦게 넣은 적이 없는지 git 이력으로 검사

순서 (power-live 브랜치에 쌓임)
1. GitHub Actions 가 23시 12분에 오늘 실제 수요를 받음 (powerfc.nightly, powerfc.collect)
2. 이어서 내일 0~23시 예측을 forecasts.csv 끝에 덧붙이고 커밋
3. 23시 57분에 한 번 더 받아 오늘을 마저 채우고 채점 → live.json

지키는 것
- 예측은 대상 날짜가 시작되기 전(전날 23:50 까지)에만 씁니다. 그 시각이 지났으면 그날은 '예측 없음'으로 남고, 뒤늦게 채우지 않습니다.
- 한 번 쓴 예측은 고치지 않습니다. verify 가 forecasts.csv 의 모든 커밋이 '끝에 덧붙이기'였는지, 커밋 시각이
  대상 날짜보다 앞서는지 확인하고, 어긋나면 채점 전체를 멈춥니다.
- 비교 기준은 '지난주 같은 시각' 값이고, 모델 예측과 같은 순간에 같은 파일에 기록합니다.
- 실제 수요가 한 시간이라도 비면 그날은 채점하지 않고 '실제 수요 없음'으로 보여 줍니다.

모델은 2025 시험 구간에서 '기온 없는 후보 중 롤링 CV 최선'으로 고른 선형 + GBM 평균입니다. 매일 그날까지의 실제 수요로 다시 학습합니다.
23시 구간은 예측할 때 아직 끝나지 않아, '지난주 23시 × (오늘 22시 ÷ 지난주 22시)'로 어림합니다(학습에는 넣지 않음).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from . import data, model, run
from .collect import ACTUAL, MIN_SAMPLES, git, load_actual

ROOT = Path(__file__).resolve().parent.parent
KST = timezone(timedelta(hours=9))
MODEL_NAME = "avg(linear, gbm)"
NAIVE = "naive_week"
FORECASTS, REPORT = "forecasts.csv", "live.json"
FIELDS = ["made_at", "target_date", "hour", "model", "pred_mw", "run"]
HOUR = timedelta(hours=1)
WEEK = timedelta(hours=168)
CUTOFF = timedelta(minutes=10)  # 예측을 쓰고 올리는 사이 자정이 지나지 않게, 23:50 뒤에는 새로 예측하지 않음


def now_kst() -> datetime:
    return datetime.now(KST).replace(tzinfo=None)


def midnight(d: date) -> datetime:
    return datetime(d.year, d.month, d.day)


# ---------- 예측 ----------


def history(live: Path) -> dict[datetime, float]:
    """2025 공식 시간별 수요 + 매일 모은 확정 시간"""
    s = dict(data.load_demand(ROOT / "data" / "kpx_hourly_demand_2025.csv"))
    s.update({h: v for h, (v, n) in load_actual(live / ACTUAL).items() if n >= MIN_SAMPLES})
    return s


def predict_day(series: dict[datetime, float], day: date) -> dict[str, list[float]]:
    """day 의 0~23시. 전날 22시까지의 수요만 있으면 됨. 모자라면 ValueError."""
    t0 = midnight(day)
    past = {t: v for t, v in series.items() if t < t0}  # 대상 날짜 이후 값은 있어도 보지 않음
    h22, h23 = t0 - 2 * HOUR, t0 - HOUR
    estimated = h23 not in past
    if estimated:
        if any(t not in past for t in (h22, h22 - WEEK, h23 - WEEK)):
            raise ValueError(f"{day}: 전날 22시나 지난주 수요가 없음")
        past[h23] = past[h23 - WEEK] * past[h22] / past[h22 - WEEK]
    hours = [t0 + h * HOUR for h in range(24)]
    missing = [t for h in hours for t in (h - 24 * HOUR, h - WEEK) if t not in past]
    if missing:
        raise ValueError(f"{day}: 어제·지난주 같은 시각 수요 {len(missing)}시간이 모자람")
    tmp = past | dict.fromkeys(hours, 0.0)  # 특징 계산용 자리(목표값은 쓰지 않음)
    ts, X, y = model.build_features(tmp, None, use_temp=False)
    train_end = h23 if estimated else t0
    tr = np.array([t < train_end for t in ts])
    te = np.array([t >= t0 for t in ts])
    preds = {name: mk().fit(X[tr], y[tr]).predict(X[te]) for name, mk in run.MODELS.items()}
    return {
        MODEL_NAME: [float(v) for v in (preds["linear"] + preds["gbm"]) / 2],
        NAIVE: [past[h - WEEK] for h in hours],
    }


def forecast_rows(series: dict[datetime, float], day: date, made_at: datetime, run_id: str = "") -> list[dict]:
    if made_at >= midnight(day):
        raise ValueError(f"{day}: 이미 시작한 날은 예측하지 않음")
    at = made_at.strftime("%Y-%m-%d %H:%M")
    return [
        dict(zip(FIELDS, (at, day.isoformat(), h, m, round(v, 1), run_id)))
        for m, vals in predict_day(series, day).items()
        for h, v in enumerate(vals)
    ]


def load_forecasts(live: Path) -> list[dict]:
    path = live / FORECASTS
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def forecast(live: Path, now: datetime, run_id: str = "") -> int:
    """내일 예측을 끝에 덧붙임. 이미 있으면 아무것도 하지 않음."""
    day = now.date() + timedelta(days=1)
    if any(r["target_date"] == day.isoformat() for r in load_forecasts(live)):
        return 0
    if now > midnight(day) - CUTOFF:
        raise ValueError(f"{day}: 자정까지 {int(CUTOFF.total_seconds() // 60)}분이 남지 않음")
    rows = forecast_rows(history(live), day, now, run_id)
    path = live / FORECASTS
    new = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, FIELDS, lineterminator="\n")
        if new:
            w.writeheader()
        w.writerows(rows)
    return len(rows)


# ---------- 검사 ----------


def check_rows(rows: list[dict]) -> list[str]:
    errors, seen = [], set()
    for r in rows:
        key = (r["target_date"], r["model"], r["hour"])
        if key in seen:
            errors.append(f"같은 예측이 두 번 있음: {key}")
        seen.add(key)
        if datetime.fromisoformat(r["made_at"]) >= datetime.fromisoformat(r["target_date"]):
            errors.append(f"대상 날짜가 시작된 뒤에 만든 예측: {key}")
    return errors


def verify(live: Path) -> list[str]:
    """forecasts.csv 의 모든 커밋이 끝에 덧붙이기였고, 커밋 시각이 대상 날짜보다 앞서는지."""
    errors = check_rows(load_forecasts(live))
    prev = ""
    for line in git(live, "log", "--reverse", "--format=%H %ct", "--", FORECASTS).splitlines():
        sha, ct = line.split()
        at = datetime.fromtimestamp(int(ct), KST).replace(tzinfo=None)
        try:
            text = git(live, "show", f"{sha}:./{FORECASTS}")
        except RuntimeError:  # 파일을 지운 커밋
            text = ""
        if not text.startswith(prev):
            errors.append(f"{sha[:7]}: 앞서 기록한 예측이 바뀜")
        for r in csv.DictReader(text[len(prev) :].splitlines(), FIELDS):
            if r["target_date"] != "target_date" and at >= datetime.fromisoformat(r["target_date"]):
                errors.append(f"{sha[:7]}: {r['target_date']} 예측이 그날이 시작된 뒤에 올라옴")
                break
        prev = text
    path = live / FORECASTS
    if path.exists() and path.read_text(encoding="utf-8") != prev:
        errors.append("커밋하지 않은 예측이 있음")
    return errors


# ---------- 채점 ----------


def score_days(rows: list[dict], actual: dict[datetime, float], now: datetime) -> list[dict]:
    """첫 예측 날짜부터 하루도 빼지 않고. status: scored · no_forecast · no_actual · waiting"""
    by_day: dict[str, dict[str, dict[int, float]]] = {}
    info: dict[str, dict] = {}
    for r in rows:
        by_day.setdefault(r["target_date"], {}).setdefault(r["model"], {})[int(r["hour"])] = float(r["pred_mw"])
        info[r["target_date"]] = {"made_at": r["made_at"], "run": r["run"]}
    if not by_day:
        return []
    first, last = date.fromisoformat(min(by_day)), max(date.fromisoformat(max(by_day)), now.date())
    out = []
    for i in range((last - first).days + 1):
        day = first + timedelta(days=i)
        d, t0 = day.isoformat(), midnight(day)
        y = [actual.get(t0 + h * HOUR) for h in range(24)]
        row: dict = {"date": d, "holiday": data.is_holiday(day)}
        if d in by_day:
            row |= info[d]
            row["model"] = [round(by_day[d][MODEL_NAME][h]) for h in range(24)]
            row["naive"] = [round(by_day[d][NAIVE][h]) for h in range(24)]
        if any(v is not None for v in y):
            row["actual"] = [None if v is None else round(v) for v in y]
        n_missing = sum(v is None for v in y)
        if d not in by_day:
            row["status"] = "no_forecast"
        elif not n_missing:
            row["status"] = "scored"
            ya = np.array(y)
            for m, key in ((MODEL_NAME, "model"), (NAIVE, "naive")):
                p = np.array([by_day[d][m][h] for h in range(24)])
                row[f"{key}_mape"] = round(model.mape(ya, p), 2)
                row[f"{key}_peak_err"] = round(abs(p.max() - ya.max()) / ya.max() * 100, 2)
        elif now < t0 + timedelta(days=1):
            row["status"] = "waiting"
        else:
            row["status"] = "no_actual"
            row["missing_hours"] = n_missing
        out.append(row)
    return out


def summarize(days: list[dict]) -> dict:
    ok = [d for d in days if d["status"] == "scored"]

    def avg(rows, key):
        return round(float(np.mean([d[key] for d in rows])), 2) if rows else None

    last7 = ok[-7:]
    return {
        "scored_days": len(ok),
        "missing_days": sum(d["status"] in ("no_forecast", "no_actual") for d in days),
        "better_days": sum(d["model_mape"] < d["naive_mape"] for d in ok),
        "model_mape": avg(ok, "model_mape"),
        "naive_mape": avg(ok, "naive_mape"),
        "model_peak_err": avg(ok, "model_peak_err"),
        "naive_peak_err": avg(ok, "naive_peak_err"),
        "model_mape_7d": avg(last7, "model_mape"),
        "naive_mape_7d": avg(last7, "naive_mape"),
        "worse_7d": len(last7) == 7 and avg(last7, "model_mape") > avg(last7, "naive_mape"),
    }


def write_report(path: Path, kind: str, days: list[dict], **extra) -> dict:
    out = {"kind": kind, "model": MODEL_NAME, "baseline": NAIVE, **extra, **summarize(days), "days": days}
    path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    return out


def score(live: Path, now: datetime) -> dict:
    act = {h: v for h, (v, n) in load_actual(live / ACTUAL).items() if n >= MIN_SAMPLES}
    days = score_days(load_forecasts(live), act, now)
    collected = len({h.date() for h in act})
    last = max(act).strftime("%Y-%m-%d %H") if act else None
    return write_report(
        live / REPORT,
        "live",
        days,
        updated=now.strftime("%Y-%m-%d %H:%M"),
        collected_days=collected,
        last_actual=last,
    )


def tick(live: Path, now: datetime, run_id: str = "") -> dict:
    try:
        print(f"내일 예측 {forecast(live, now, run_id)}행", file=sys.stderr)
    except ValueError as e:  # 처음 8일, 자료가 빈 다음 날, 자정이 지난 실행
        print(f"예측하지 않음 — {e}", file=sys.stderr)
    s = score(live, now)
    print(f"채점 {s['scored_days']}일 · 빠진 날 {s['missing_days']}일 · 모델 {s['model_mape']}%", file=sys.stderr)
    return s


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="매일 실전 채점")
    ap.add_argument("cmd", choices=["tick", "verify"])
    ap.add_argument("--dir", type=Path, required=True, help="power-live 브랜치를 받아 둔 폴더")
    a = ap.parse_args(argv)
    errors = verify(a.dir)
    for e in errors:
        print(f"::error::{e}" if "GITHUB_ACTIONS" in os.environ else e, file=sys.stderr)
    if errors:
        return 1
    print("예측 기록 검사 통과", file=sys.stderr)
    if a.cmd == "tick":
        tick(a.dir, now_kst(), os.environ.get("GITHUB_RUN_ID", ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
