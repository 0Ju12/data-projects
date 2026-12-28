"""Airflow 가 부르는 날짜별 수집·받아들이기·여닫기 판단 (네트워크·Airflow 없이)"""

import csv
import subprocess
from datetime import date, datetime, timedelta, timezone

import pytest
from ops import open_airflow as O

from wh import airflow_runs as R
from wh import alert, daily
from wh.sources import market


def fake_market(url, down=(), upto="2026-12-31"):
    if any(d in url for d in down):
        raise OSError("down")
    if "upbit" in url:
        end = min(date.fromisoformat(url.split("&to=")[1][:10]) - timedelta(1), date.fromisoformat(upto))
        return [
            {
                "candle_date_time_utc": f"{end - timedelta(i)}T00:00:00",
                **{
                    k: 10
                    for k in ("opening_price", "high_price", "low_price", "trade_price", "candle_acc_trade_volume")
                },
            }
            for i in range(200)
        ]
    if "coinbase" in url:
        a, b = (date.fromisoformat(url.split(k)[1][:10]) for k in ("start=", "end="))
        t = lambda d: int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())
        return [[t(a + timedelta(i)), 1, 2, 1, 2, 3] for i in range((b - a).days + 1)]
    return {"rates": {"2026-12-24": {"KRW": 1400}}}


def test_market_fetches_the_window_of_the_logical_date(tmp_path):
    """뒤늦게 돌려도 오늘이 아니라 그날 구간을 받는다"""
    c, f = tmp_path / "c.csv", tmp_path / "f.csv"
    daily.collect_market("2026-12-26", c, f, get=fake_market, pause=0)
    days = {r["day_utc"] for r in csv.DictReader(c.open())}
    assert (min(days), max(days)) == ("2026-12-19", "2026-12-25")
    before = c.read_bytes()
    st = daily.collect_market("2026-12-26", c, f, get=fake_market, pause=0)
    assert (st["new"], st["changed"], c.read_bytes() == before) == (0, 0, True)


def test_market_saves_what_it_got_then_raises(tmp_path):
    c, f = tmp_path / "c.csv", tmp_path / "f.csv"
    with pytest.raises(daily.Incomplete, match="upbit:BTC:OSError"):
        daily.collect_market("2026-12-26", c, f, get=lambda u: fake_market(u, down=["upbit"]), pause=0)
    assert {r["exchange"] for r in csv.DictReader(c.open())} == {"coinbase"}
    with pytest.raises(daily.Incomplete, match="그날 값이 아직 없음"):  # 응답은 왔지만 그날 봉이 없음
        daily.collect_market("2026-12-26", c, f, get=lambda u: fake_market(u, upto="2026-12-24"), pause=0)
    daily.collect_market("2026-12-26", c, f, get=fake_market, pause=0)
    assert len(list(csv.DictReader(c.open()))) == 2 * len(market.ASSETS) * daily.WINDOW


def test_record_day_replaces_the_same_date(tmp_path):
    p = tmp_path / "d.csv"
    for sha in ("a", "b"):
        daily.record_day({"logical_date": "2026-12-26", "sha": sha}, p)
    daily.record_day({"logical_date": "2026-12-25", "sha": "c"}, p)
    assert [(r["logical_date"], r["sha"]) for r in csv.DictReader(p.open())] == [
        ("2026-12-25", "c"),
        ("2026-12-26", "b"),
    ]


@pytest.fixture
def repo(tmp_path):
    g = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True, text=True).stdout
    root = tmp_path / "warehouse"
    for d in ("data", "state", "docs", "runs"):
        (root / d).mkdir(parents=True)
        (root / d / "x").write_text("어제")
    g("init", "-q"), g("config", "user.name", "t"), g("config", "user.email", "t@t")
    g("add", "-A"), g("commit", "-qm", "0")
    return root, g


def test_only_a_good_day_reaches_the_repository(repo):
    root, g = repo
    for d in ("data", "state", "docs", "runs"):
        (root / d / "x").write_text("나쁨")
    (root / "data" / "new").write_text("나쁨")
    daily.accept("2026-12-26", ok=False, root=root)
    assert (root / "data" / "x").read_text() == "어제" and not (root / "data" / "new").exists()
    assert (root / "runs" / "x").read_text() == "나쁨" and "실패 기록" in g("log", "-1", "--format=%s")
    (root / "data" / "x").write_text("오늘")
    daily.accept("2026-12-27", ok=True, root=root)
    assert g("log", "-1", "--format=%s").strip() == "airflow: warehouse 2026-12-27" and not g("status", "--short")
    (root / "runs" / "x").write_text("훈련")
    daily.accept("2026-12-27", ok=False, root=root, keep_runs=False)
    assert (root / "runs" / "x").read_text() == "나쁨" and not g("status", "--short")


def run(ds, state="success", rtype="scheduled", start=None, **tasks):
    ts = {k: {"state": v[-1], "tries": [{"n": i + 1, "state": s} for i, s in enumerate(v)]} for k, v in tasks.items()}
    return {"run_id": f"{rtype}__{ds}", "type": rtype, "ds": ds, "state": state, "start": start or ds, "tasks": ts}


NOW = datetime(2026, 12, 29, 2, tzinfo=timezone.utc)


def test_plan_opens_only_when_there_is_work():
    act = lambda runs, opens=(): O.plan(runs, list(opens), NOW)["action"]
    assert act([]) == "run"
    assert act([run("2026-12-28")]) == "run"
    good = run("2026-12-29", dbt_build=["success"])
    assert act([good]) == "none"
    assert act([good | {"type": "manual"}]) == "run"  # 훈련은 그날 실행으로 치지 않음
    weak = run("2026-12-29", collect_market=["failed", "failed"])
    heal = {"action": "heal", "due": "2026-12-29"}
    assert act([weak]) == "heal" and act([weak], [heal] * 2) == "heal" and act([weak], [heal] * 3) == "none"
    assert act([run("2026-12-29", state="failed")]) == "heal"


def test_first_day_never_reruns_everything():
    runs = [run("2026-12-20"), run("2026-12-26")]
    today = date(2026, 12, 29)
    assert O.first_day([], False, today) == "2026-12-29"
    assert O.first_day(runs, True, today) == "2026-12-20"  # DB 가 있으면 어디까지 했는지 DB 가 앎
    assert O.first_day(runs, False, today) == "2026-12-27"  # DB 를 잃으면 기록의 다음 날부터


def test_summary_counts_recovered_partial_and_late_without_drills():
    s = R.summary(
        [
            run("2026-12-25", a=["success"], b=["failed", "failed"]),
            run("2026-12-26", a=["failed", "success"], start="2026-12-28T01:00:00Z"),
            run("2026-12-27", state="failed", a=["failed"]),
            run("2026-12-27", rtype="manual", a=["failed"]) | {"drill": True},
        ]
    )
    assert (s["runs"], s["ok"], s["recovered"], s["partial"], s["late"], s["drills"]) == (3, 2, 1, 1, 1, 1)


def test_alert_uses_one_issue_and_closes_it(monkeypatch, tmp_path):
    issues = []

    def api(method, path, body=None):
        if method == "GET":
            return [i for i in issues if i["state"] == "open"]
        if path == "/issues":
            issues.append({**body, "number": 1, "state": "open", "comments": []})
        elif path.endswith("/comments"):
            issues[0]["comments"].append(body["body"])
        else:
            issues[0].update(body)

    monkeypatch.setattr(alert, "_api", api)
    monkeypatch.setenv("AIRFLOW_EVENTS", str(tmp_path / "e.jsonl"))
    ti = type("TI", (), {"run_id": "r", "task_id": "collect_market", "try_number": 4})()
    ctx = {"ti": ti, "exception": OSError("막힘"), "dag_run": type("D", (), {"conf": {}})()}
    alert.on_failure(ctx)
    assert not issues  # 저장소를 정하지 않으면 기록만
    monkeypatch.setenv("AIRFLOW_ALERT_REPO", "me/r")
    alert.on_failure(ctx), alert.on_failure(ctx)
    assert len(issues) == 1 and len(issues[0]["comments"]) == 1 and "막힘" in issues[0]["body"]
    assert alert.resolve("훈련 끝", drill=True) == "열린 알림 없음"  # 훈련이 진짜 알림을 닫지 않음
    alert.resolve("성공")
    assert issues[0]["state"] == "closed" and len((tmp_path / "e.jsonl").read_text().splitlines()) == 3
