"""매일 실전 채점: 오늘 24시간 수요를 예측해 기록하고, 실제 수요가 나오면 오차를 쌓습니다.

    python -m powerfc.live fetch      # 전력거래소 5분 단위 수요 → data/live/actual_hourly.csv (한국에서만 됨)
    python -m powerfc.live forecast   # 오늘(KST) 0~23시 예측 → data/live/forecasts.csv (이미 있으면 건너뜀)
    python -m powerfc.live score      # 예측 ↔ 실제 → reports/live.json, README 의 실전 채점 표
    python -m powerfc.live daily      # fetch → score → forecast (매일 0시 20분 작업 스케줄러용)

- 모델: 2025 시험 구간에서 '기온 없는 후보 중 롤링 CV 최선'으로 고른 선형 + GBM 평균(시험 MAPE 3.44%).
  기온 예보를 붙이지 않았으므로 백테스트와 같은 조건입니다. 매일 그날까지의 실제 수요 전체로 다시 학습합니다.
- 예측 시점: 그날 0시 직후. 수요 특징은 24시간 이상 지난 값(어제·지난주 같은 시각, 어제 평균)만 씁니다.
  백테스트의 'D-1 자정 무렵 예측'과 같은 정보량이지만, 실제 하루 전 계획보다는 몇 시간 늦은 시점입니다.
- 한 번 기록한 예측은 고치지 않습니다(같은 날짜·모델이 있으면 건너뜀). 실제 수요가 나중에 바뀌어도 예측은 그대로.
- 경고: 최근 7일 MAPE 가 같은 7일의 '지난주 같은 시각' 기준선보다 나쁘면 drift 로 표시.

전력거래소 자료는 공공데이터포털(apis.data.go.kr)에서 받는데, 해외 IP 를 막아 GitHub Actions·Codespace 에서는 받지 못합니다.
그래서 fetch 와 daily 는 한국 PC 에서 돌리고, 결과 파일만 커밋합니다 (README '매일 실전 채점').
"""

from __future__ import annotations

import csv
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from . import data, model, run

ROOT = Path(__file__).resolve().parent.parent
LIVE = ROOT / "data" / "live"
ACTUAL = LIVE / "actual_hourly.csv"
FORECASTS = LIVE / "forecasts.csv"
REPORT = ROOT / "reports" / "live.json"
README = ROOT / "README.md"
KST = timezone(timedelta(hours=9))
MODEL_NAME = "avg(linear, gbm)"
BACKTEST_MAPE = 3.44  # reports/results.json selected_without_temperature_test.mape
MIN_SAMPLES = 10  # 5분 자료 12개 중 10개 이상이 있는 시간만 '확정'
DT_KEYS = ("baseDatetime", "basedatetime", "datetime", "base_datetime", "tm", "time")
LOAD_KEYS = ("currPwrTot", "currpwrtot", "curr_pwr_tot", "currLoad", "load", "demand")


def now_kst() -> datetime:
    return datetime.now(KST).replace(tzinfo=None)


# ---------- 받기 ----------


def parse_items(body: bytes) -> list[dict]:
    """공공데이터포털 응답(JSON 또는 XML) → item 사전 목록"""
    text = body.decode("utf-8", "replace").strip()
    if text.startswith("{") or text.startswith("["):
        found: list[dict] = []

        def walk(v):
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                found.extend(v)
            elif isinstance(v, dict):
                for x in v.values():
                    walk(x)
            elif isinstance(v, list):
                for x in v:
                    walk(x)

        walk(json.loads(text))
        return found
    root = ET.fromstring(text)
    code = root.findtext(".//resultCode") or root.findtext(".//returnReasonCode")
    if code and code not in ("00", "0000"):
        raise RuntimeError(f"포털 오류 {code}: {root.findtext('.//resultMsg') or root.findtext('.//returnAuthMsg')}")
    return [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]


def parse_time(v: str) -> datetime | None:
    digits = re.sub(r"\D", "", str(v))
    for fmt, n in (("%Y%m%d%H%M%S", 14), ("%Y%m%d%H%M", 12)):
        if len(digits) == n:
            return datetime.strptime(digits, fmt)
    return None


def to_hourly(items: list[dict], load_key: str | None = None) -> dict[datetime, tuple[float, int]]:
    """5분 자료 → {시간 시작: (평균 MW, 표본 수)}. 'HH:05~(HH+1):00' 표본이 HH시 구간(전력거래소 'N시' = N-1~N시와 같은 규칙)."""
    buckets: dict[datetime, list[float]] = {}
    for it in items:
        t = next((parse_time(it[k]) for k in DT_KEYS if k in it and parse_time(it[k])), None)
        key = load_key or next((k for k in LOAD_KEYS if k in it), None)
        if t is None or key is None or it.get(key) in (None, ""):
            continue
        hour = (t - timedelta(minutes=1)).replace(minute=0, second=0)
        buckets.setdefault(hour, []).append(float(it[key]))
    return {h: (float(np.mean(v)), len(v)) for h, v in buckets.items()}


def load_actual(path: Path | None = None) -> dict[datetime, tuple[float, int]]:
    path = path or ACTUAL
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return {datetime.fromisoformat(r["ts"]): (float(r["demand_mw"]), int(r["samples"])) for r in csv.DictReader(f)}


def merge_actual(new: dict[datetime, tuple[float, int]], path: Path | None = None) -> int:
    """표본이 더 많은 값으로만 바꿈 (늦게 받은 온전한 시간이 앞서 받은 일부를 덮음)"""
    path = path or ACTUAL
    cur = load_actual(path)
    changed = 0
    for h, (v, n) in new.items():
        if h not in cur or n > cur[h][1]:
            cur[h] = (v, n)
            changed += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ts", "demand_mw", "samples"])
        for h in sorted(cur):
            w.writerow([h.strftime("%Y-%m-%d %H:%M"), round(cur[h][0], 1), cur[h][1]])
    return changed


def fetch() -> int:
    """KPX_URL: 공공데이터포털 '미리보기'에서 복사한 요청 주소 (serviceKey 포함, 또는 KPX_KEY 로 따로)."""
    url = os.environ.get("KPX_URL")
    if not url:
        raise SystemExit("KPX_URL 이 없습니다. README '매일 실전 채점'의 1단계를 보세요.")
    if os.environ.get("KPX_KEY") and "serviceKey=" not in url:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode({"serviceKey": os.environ["KPX_KEY"]})
    with urllib.request.urlopen(
        urllib.request.Request(url, headers={"User-Agent": "power-demand-live"}), timeout=60
    ) as r:
        body = r.read()
    LIVE.mkdir(parents=True, exist_ok=True)
    (LIVE / "last_response.txt").write_bytes(body[:200_000])  # 형식이 바뀌면 이 파일로 확인 (키는 응답에 없음)
    hourly = to_hourly(parse_items(body), os.environ.get("KPX_FIELD"))
    if not hourly:
        raise SystemExit(
            "응답에서 시각·수요 항목을 찾지 못했습니다. data/live/last_response.txt 를 보고 KPX_FIELD 를 지정하세요."
        )
    return merge_actual(hourly)


# ---------- 예측 ----------


def history() -> dict[datetime, float]:
    """2025 공식 시간별 수요 + 매일 모은 확정 시간"""
    s = dict(data.load_demand(ROOT / "data" / "kpx_hourly_demand_2025.csv"))
    s.update({h: v for h, (v, n) in load_actual().items() if n >= MIN_SAMPLES})
    return s


def predict_day(series: dict[datetime, float], day: date) -> dict[str, list[float]]:
    """day 의 0~23시. 학습은 day 이전의 모든 시간. 지연값이 모자라면 ValueError."""
    t0 = datetime(day.year, day.month, day.day)
    hours = [t0 + timedelta(hours=h) for h in range(24)]
    need = [h - timedelta(hours=k) for h in hours for k in (24, 168)]
    if any(t not in series for t in need):
        raise ValueError(f"{day}: 어제·지난주 같은 시각 수요가 모자람")
    tmp = dict(series)
    for h in hours:
        tmp.setdefault(h, 0.0)  # 특징 계산용 자리(목표값은 쓰지 않음)
    ts, X, y = model.build_features(tmp, None, use_temp=False)
    tr = np.array([t < t0 for t in ts])
    te = np.array([t in set(hours) for t in ts])
    if te.sum() != 24:
        raise ValueError(f"{day}: 특징을 만들 수 없음")
    preds = {name: mk().fit(X[tr], y[tr]).predict(X[te]) for name, mk in run.MODELS.items()}
    return {
        MODEL_NAME: [float(v) for v in (preds["linear"] + preds["gbm"]) / 2],
        "naive_week": [series[h - timedelta(hours=168)] for h in hours],
    }


def load_forecasts(path: Path | None = None) -> list[dict]:
    path = path or FORECASTS
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def forecast(day: date | None = None, made_at: datetime | None = None) -> int:
    made_at = made_at or now_kst()
    day = day or made_at.date()
    have = {(r["target_date"], r["model"]) for r in load_forecasts()}
    if all((day.isoformat(), m) in have for m in (MODEL_NAME, "naive_week")):
        return 0
    preds = predict_day(history(), day)
    new = not FORECASTS.exists()
    FORECASTS.parent.mkdir(parents=True, exist_ok=True)
    with FORECASTS.open("a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["made_at", "target_date", "hour", "model", "pred_mw"])
        for m, vals in preds.items():
            if (day.isoformat(), m) in have:
                continue
            for h, v in enumerate(vals):
                w.writerow([made_at.strftime("%Y-%m-%d %H:%M"), day.isoformat(), h, m, round(v, 1)])
    return 24


# ---------- 채점 ----------


def score() -> dict:
    act = {h: v for h, (v, n) in load_actual().items() if n >= MIN_SAMPLES}
    by_day: dict[str, dict[str, dict[int, float]]] = {}
    for r in load_forecasts():
        by_day.setdefault(r["target_date"], {}).setdefault(r["model"], {})[int(r["hour"])] = float(r["pred_mw"])
    days = []
    for d, models in sorted(by_day.items()):
        t0 = datetime.fromisoformat(d)
        y = [act.get(t0 + timedelta(hours=h)) for h in range(24)]
        if any(v is None for v in y) or any(len(models.get(m, {})) < 24 for m in (MODEL_NAME, "naive_week")):
            continue
        ya = np.array(y)
        row = {"date": d, "peak_mw": int(max(y))}
        for m, key in ((MODEL_NAME, "model"), ("naive_week", "naive")):
            p = np.array([models[m][h] for h in range(24)])
            row[f"{key}_mape"] = round(model.mape(ya, p), 2)
            row[f"{key}_peak_err"] = round(abs(max(p) - max(y)) / max(y) * 100, 2)
        days.append(row)
    last7 = days[-7:]
    m7 = round(float(np.mean([d["model_mape"] for d in last7])), 2) if last7 else None
    n7 = round(float(np.mean([d["naive_mape"] for d in last7])), 2) if last7 else None
    out = {
        "updated": now_kst().strftime("%Y-%m-%d %H:%M"),
        "model": MODEL_NAME,
        "backtest_mape": BACKTEST_MAPE,
        "scored_days": len(days),
        "pending_days": sorted(d for d in by_day if d not in {x["date"] for x in days}),
        "mape_all": round(float(np.mean([d["model_mape"] for d in days])), 2) if days else None,
        "naive_all": round(float(np.mean([d["naive_mape"] for d in days])), 2) if days else None,
        "mape_7d": m7,
        "naive_7d": n7,
        "drift": bool(last7) and m7 > n7,
        "days": days,
    }
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    update_readme(out)
    return out


START, END = "<!-- live:start -->", "<!-- live:end -->"


def readme_block(s: dict) -> str:
    if not s["scored_days"]:
        return f"{s['updated']} 기준 · 아직 채점한 날이 없습니다 (예측 {len(s['pending_days'])}일 대기)."
    lines = [
        f"{s['updated']} 기준 · 채점 {s['scored_days']}일"
        + (" · **경고: 최근 7일이 기준선보다 나쁨**" if s["drift"] else ""),
        "",
        "| 구간 | 모델 MAPE | 지난주 같은 시각 | 백테스트(2025 시험) |",
        "|---|---|---|---|",
        f"| 최근 7일 | **{s['mape_7d']}%** | {s['naive_7d']}% | {s['backtest_mape']}% |",
        f"| 전체 | {s['mape_all']}% | {s['naive_all']}% | |",
    ]
    return "\n".join(lines)


def update_readme(s: dict, path: Path | None = None) -> bool:
    path = path or README
    text = path.read_text(encoding="utf-8")
    if START not in text or END not in text:
        return False
    head, rest = text.split(START, 1)
    new = f"{head}{START}\n{readme_block(s)}\n{END}{rest.split(END, 1)[1]}"
    if new != text:
        path.write_text(new, encoding="utf-8")
    return new != text


def main(argv: list[str] | None = None) -> int:
    cmd = (argv if argv is not None else sys.argv[1:]) or ["daily"]
    if cmd[0] in ("fetch", "daily"):
        print(f"받은 시간 {fetch()}개", file=sys.stderr)
    if cmd[0] in ("score", "daily"):
        s = score()
        print(f"채점 {s['scored_days']}일 · 최근 7일 MAPE {s['mape_7d']}%", file=sys.stderr)
    if cmd[0] in ("forecast", "daily"):
        try:
            print(f"예측 기록 {forecast()}행", file=sys.stderr)
        except ValueError as e:  # 처음 8일은 지연값이 모자라 예측하지 않음
            print(f"예측 건너뜀: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
