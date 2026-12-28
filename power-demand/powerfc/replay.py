"""다시 돌려 보기: 실전과 같은 절차를 2025년 자료에 적용한 연습 결과. 실전 점수가 아닙니다.

    python -m powerfc.replay     # → explorer/replay.json

10~12월(모델을 고를 때 보지 않은 구간)의 하루마다 전날 23시 12분에 서 있다고 치고, 그때 알 수 있던 수요(전날 22시까지)만
주고 예측한 뒤 실제와 견줍니다. 예측·채점 함수는 실전(powerfc.live)과 같은 것을 씁니다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from . import data, live

START, END = date(2025, 10, 1), date(2025, 12, 31)


def replay(series: dict[datetime, float], start: date, end: date) -> list[dict]:
    rows = []
    for i in range((end - start).days + 1):
        day = start + timedelta(days=i)
        now = live.midnight(day) - timedelta(minutes=48)  # 전날 23:12
        known = {t: v for t, v in series.items() if t + live.HOUR <= now}  # 끝난 시간만
        rows += live.forecast_rows(known, day, now)
    return live.score_days(rows, series, live.midnight(end))


def main() -> int:
    series = dict(data.load_demand(live.ROOT / "data" / "kpx_hourly_demand_2025.csv"))
    days = replay(series, START, END)
    out = live.write_report(
        live.ROOT / "explorer" / "replay.json", "replay", days, start=START.isoformat(), end=END.isoformat()
    )
    print({k: v for k, v in out.items() if k != "days"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
