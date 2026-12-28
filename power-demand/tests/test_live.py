"""매일 실전 채점: 받기 → 내일 예측(미리, 한 번만) → 채점. 네트워크 없음, git 은 임시 저장소."""

import io
import json
import subprocess
from datetime import date, datetime, timedelta

import pytest

from powerfc import collect, data, live, nightly, replay

SERIES = dict(data.load_demand(live.ROOT / "data" / "kpx_hourly_demand_2025.csv"))
DAY = date(2025, 12, 10)
EVE = datetime(2025, 12, 9, 23, 12)
KEY = "abc+/SECRET=="

JSON_BODY = b"""{"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": [
 {"baseDatetime": "20261130000500", "currPwrTot": "60000"},
 {"baseDatetime": "20261130001000", "currPwrTot": "62000"},
 {"baseDatetime": "20261130010000", "currPwrTot": "64000"},
 {"baseDatetime": "20261130010500", "currPwrTot": "70000"}]}}}}"""

XML_BODY = b"""<response><header><resultCode>00</resultCode></header><body><items>
<item><baseDatetime>202611301205</baseDatetime><currPwrTot>71000</currPwrTot></item>
<item><baseDatetime>202611301300</baseDatetime><currPwrTot>73000</currPwrTot></item>
</items></body></response>"""


def actuals(day: date, n: int = 12) -> dict:
    return {h: (SERIES[h], n) for h in (live.midnight(day) + timedelta(hours=k) for k in range(24))}


def git(d, *a, **env):
    import os

    subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True, env=os.environ | env)


@pytest.fixture
def branch(tmp_path):
    """원격(bare)과, 그것을 받은 power-live 작업 폴더"""
    remote, work = tmp_path / "remote.git", tmp_path / "live"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "power-live", str(remote)], check=True)
    subprocess.run(["git", "clone", "-q", str(remote), str(work)], check=True, capture_output=True)
    for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
        git(work, "config", k, v)
    (work / "README.md").write_text("x\n")
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "init")
    git(work, "push", "-q", "-u", "origin", "HEAD:power-live")
    return work


# ---------- 받기 ----------


def test_parse_and_hour_rule():
    h = collect.to_hourly(collect.parse_items(JSON_BODY))
    # 00:05·00:10·01:00 은 0시 구간(전력거래소 '1시' 열과 같은 규칙), 01:05 는 1시 구간
    assert h[datetime(2026, 11, 30, 0)] == (62000.0, 3) and h[datetime(2026, 11, 30, 1)] == (70000.0, 1)
    assert collect.to_hourly(collect.parse_items(XML_BODY)) == {datetime(2026, 11, 30, 12): (72000.0, 2)}
    one = b'{"body": {"items": {"item": {"baseDatetime": "20261130000500", "currPwrTot": 60000}}}}'  # 한 행이면 목록이 아님
    assert len(collect.parse_items(one)) == 1


@pytest.mark.parametrize(
    "body",
    [
        "<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>30</returnReasonCode>"
        "<returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg></cmmMsgHeader></OpenAPI_ServiceResponse>",
        '{"response": {"header": {"resultCode": "22", "resultMsg": "LIMITED_NUMBER"}}}',
    ],
)
def test_portal_error_is_raised(body):
    with pytest.raises(collect.PortalError, match="30|22"):
        collect.parse_items(body.encode())


def test_fetch_follows_pages_and_hides_key():
    day = datetime(2026, 12, 28)
    rows = [
        {"baseDatetime": (day + timedelta(minutes=5 * i)).strftime("%Y%m%d%H%M%S"), "currPwrTot": 60000 + i}
        for i in range(1, 281)
    ]
    asked = []

    def opener(req, timeout):
        asked.append(req.full_url)
        page = len(asked)
        return io.BytesIO(json.dumps({"items": rows[(page - 1) * 100 : page * 100]}).encode())

    got = collect.fetch(KEY, opener)
    assert len(got) == 280 and len(asked) == 4  # 100행씩 주는 포털이어도 끝까지 받음
    assert "abc%2B%2FSECRET%3D%3D" in asked[0]

    def refuse(req, timeout):
        raise collect.urllib.error.HTTPError(req.full_url, 401, "no", {}, None)

    with pytest.raises(collect.PortalError) as e:
        collect.fetch(KEY, refuse)
    assert "SECRET" not in str(e.value) and "401" in str(e.value)

    def broken(req, timeout):
        raise ValueError(f"bad url {req.full_url}")

    with pytest.raises(collect.PortalError) as e:
        collect.fetch(KEY, broken)
    assert "SECRET" not in str(e.value)


@pytest.mark.parametrize("pasted", [KEY, f" {KEY[:5]}\n{KEY[5:]} \n", "abc%2B%2FSECRET%3D%3D"])
def test_pasted_key_is_cleaned_and_masked(pasted, monkeypatch, capsys):
    monkeypatch.setenv(collect.KEY_ENV, pasted)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert collect.read_key() == KEY and capsys.readouterr().out == ""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    collect.read_key()
    lines = capsys.readouterr().out.splitlines()
    assert {f"::add-mask::{KEY}", "::add-mask::abc%2B%2FSECRET%3D%3D"} == set(lines)


def test_merge_keeps_more_complete_hour(tmp_path):
    p = tmp_path / "a.csv"
    t = datetime(2026, 11, 30, 0)
    collect.merge_actual({t: (61000.0, 12)}, p)
    assert collect.merge_actual({t: (50000.0, 3)}, p) == 0  # 일부만 받은 값이 온전한 값을 덮지 않음
    assert collect.load_actual(p)[t] == (61000.0, 12)


def test_read_downloaded_file(tmp_path):
    p = tmp_path / "past.csv"
    p.write_bytes(
        '전력수급현황\n기준일시,공급능력(MW),현재수요(MW)\n2026-11-30 00:05:00,90000,"61,000"\n'.encode("cp949")
    )
    assert collect.to_hourly(collect.read_file(p)) == {datetime(2026, 11, 30, 0): (61000.0, 1)}


def test_commit_push_on_top_of_remote_change(branch, tmp_path):
    other = tmp_path / "other"  # Actions 가 그 사이 예측을 올린 상황
    git(tmp_path, "clone", "-q", str(tmp_path / "remote.git"), str(other))
    (other / live.FORECASTS).write_text("x\n")
    git(other, "add", ".")
    git(other, "-c", "user.name=a", "-c", "user.email=a@example.com", "commit", "-q", "-m", "forecast")
    git(other, "push", "-q")
    collect.merge_actual(actuals(DAY), branch / collect.ACTUAL)
    assert collect.commit_push(branch, "actual") is True
    assert (branch / live.FORECASTS).exists()
    assert collect.commit_push(branch, "actual") is False  # 바뀐 게 없으면 올리지 않음


# ---------- 예측 ----------


def test_forecast_uses_only_what_was_known():
    known = {t: v for t, v in SERIES.items() if t < datetime(2025, 12, 9, 23)}
    a = live.predict_day(known, DAY)
    assert len(a[live.MODEL_NAME]) == 24
    # 그날의 실제 값이 파일에 이미 있어도 예측이 달라지지 않음
    spoiled = known | {live.midnight(DAY) + timedelta(hours=h): 1.0 for h in range(24)}
    assert live.predict_day(spoiled, DAY) == a
    del known[datetime(2025, 12, 9, 22)]
    with pytest.raises(ValueError):  # 전날 22시가 없으면 지어내지 않음
        live.predict_day(known, DAY)


def test_forecast_only_before_the_day_and_only_once(tmp_path):
    assert live.forecast(tmp_path, EVE, "7") == 48  # 모델 24 + 기준선 24
    before = (tmp_path / live.FORECASTS).read_bytes()
    assert live.forecast(tmp_path, EVE + timedelta(minutes=30)) == 0
    assert (tmp_path / live.FORECASTS).read_bytes() == before
    with pytest.raises(ValueError):
        live.forecast_rows(SERIES, DAY, live.midnight(DAY))
    with pytest.raises(ValueError):  # 자정 직전에는 올리는 사이 날이 바뀔 수 있어 쓰지 않음
        live.forecast(tmp_path, datetime(2025, 12, 10, 23, 55))


def commit_forecasts(d, at: datetime, message="forecast"):
    git(d, "add", live.FORECASTS)
    stamp = at.strftime("%Y-%m-%dT%H:%M:%S+09:00")
    git(d, "commit", "-q", "-m", message, GIT_COMMITTER_DATE=stamp, GIT_AUTHOR_DATE=stamp)


def test_verify_finds_changed_and_late_forecasts(branch):
    live.forecast(branch, EVE)
    assert "커밋하지 않은" in live.verify(branch)[0]
    commit_forecasts(branch, EVE)
    live.forecast(branch, EVE + timedelta(days=1))
    commit_forecasts(branch, EVE + timedelta(days=1))
    assert live.verify(branch) == []

    f = branch / live.FORECASTS
    text = f.read_text(encoding="utf-8")
    rows = text.splitlines(keepends=True)
    f.write_text(
        "".join(rows[:1] + [rows[1].replace(",0,", ",0,", 1).replace(rows[1].split(",")[4], "1.0")] + rows[2:])
    )
    commit_forecasts(branch, EVE + timedelta(days=1))
    assert any("바뀜" in e for e in live.verify(branch))
    git(branch, "reset", "-q", "--hard", "HEAD~1")

    # 만든 시각을 앞당겨 적어도, 커밋 시각이 그날보다 늦으면 걸림
    live.forecast(branch, EVE + timedelta(days=2))
    commit_forecasts(branch, EVE + timedelta(days=3))
    assert any("시작된 뒤에 올라옴" in e for e in live.verify(branch))


# ---------- 채점 ----------


def test_missing_days_stay_missing(tmp_path):
    live.forecast(tmp_path, EVE)  # 12-10 예측
    live.forecast(tmp_path, EVE + timedelta(days=2))  # 12-12 예측 — 12-11 은 예측 없음
    live.forecast(tmp_path, EVE + timedelta(days=3))  # 12-13 예측
    act = actuals(DAY) | actuals(DAY + timedelta(days=1)) | actuals(DAY + timedelta(days=2))
    act[datetime(2025, 12, 12, 5)] = (60000.0, 4)  # 표본이 모자란 시간
    collect.merge_actual(act, tmp_path / collect.ACTUAL)
    out = live.score(tmp_path, datetime(2025, 12, 13, 1))
    assert [(d["date"][-2:], d["status"]) for d in out["days"]] == [
        ("10", "scored"),
        ("11", "no_forecast"),
        ("12", "no_actual"),
        ("13", "waiting"),
    ]
    assert out["days"][2]["missing_hours"] == 1 and out["days"][2]["actual"][5] is None
    assert out["kind"] == "live" and out["scored_days"] == 1 and out["missing_days"] == 2
    assert 0 < out["model_mape"] < 8 and out["naive_mape"] > 0


def test_nothing_yet(tmp_path):
    out = live.tick(tmp_path, datetime(2026, 12, 28, 23, 12))
    assert out["days"] == [] and out["model_mape"] is None and not (tmp_path / live.FORECASTS).exists()


def test_replay_is_labelled_and_hides_the_future():
    days = replay.replay(SERIES, DAY, DAY)
    assert days[0]["status"] == "scored" and days[0]["made_at"] == "2025-12-09 23:12"
    saved = json.loads((live.ROOT / "explorer" / "replay.json").read_text(encoding="utf-8"))
    assert saved["kind"] == "replay" and saved["scored_days"] == len(saved["days"]) == 92


# ---------- 매일 밤 순서 ----------


def test_chain_reaches_every_night():
    """어느 시각에 시작해도 다음 23:12 를 지키고, 그 뒤로 매일 이어짐. 넘겨받을 때마다 1~4분 늦어도 됨."""
    for start in range(0, 24 * 60, 37):
        now = datetime(2027, 1, 1) + timedelta(minutes=start)
        chained, waited, scored = False, 0.0, []
        for i in range(40):
            action, wait = nightly.plan(now, chained, waited, False)
            assert action != "stop" and wait <= nightly.MAX_SLEEP * 60
            now += timedelta(seconds=wait)
            if action == "score":
                scored.append(now)
                now = max(now, now.replace(hour=23, minute=58))
            late = 1 + i % 4
            now += timedelta(minutes=nightly.TIMER + late)
            chained, waited = True, nightly.TIMER + late
        days = [t.date() for t in scored]
        assert days == [days[0] + timedelta(days=i) for i in range(len(days))] and len(days) >= 8
        assert all((t.hour, t.minute) == (23, 12) for t in scored[1:])


def test_chain_never_spins():
    noon = datetime(2027, 1, 1, 12)
    assert nightly.plan(noon, True, 0.5, False)[0] == "stop"  # 환경에 대기 시간을 넣지 않은 경우
    assert nightly.plan(noon, False, 0, True)[0] == "stop"  # 이미 이어지는 사슬이 있음
    assert nightly.plan(datetime(2027, 1, 1, 23, 55), False, 0, False)[0] == "hop"  # 늦었으면 다음 날로


def test_one_night(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "tick", lambda folder, now, run_id: ticks.append(now))
    clock, ticks, pushed, calls = [datetime(2027, 1, 1, 23, 12)], [], [], []

    def fetch(key):
        calls.append(clock[0])
        if len(calls) == 1:
            raise collect.PortalError("연결 실패")
        n = int((clock[0] - datetime(2027, 1, 1)).total_seconds() // 300)
        times = (datetime(2027, 1, 1) + timedelta(minutes=5 * i) for i in range(n + 1))
        return [{"baseDatetime": f"{t:%Y%m%d%H%M%S}", "currPwrTot": 60000} for t in times]

    def sleep(s):
        clock[0] += timedelta(seconds=s)

    assert nightly.run_night(tmp_path, KEY, lambda: clock[0], sleep, fetch, lambda d, m, f: pushed.append(m))
    assert [f"{t:%H:%M}" for t in ticks] == ["23:15", "23:57"] and len(pushed) == 2
    got = collect.load_actual(tmp_path / collect.ACTUAL)
    assert got[datetime(2027, 1, 1, 22)][1] == 12 and got[datetime(2027, 1, 1, 23)][1] >= collect.MIN_SAMPLES


def test_night_without_portal_reports_failure(tmp_path):
    clock = [datetime(2027, 1, 1, 23, 12)]

    def fetch(key):
        raise collect.PortalError("연결 실패")

    def sleep(s):
        clock[0] += timedelta(seconds=s)

    assert nightly.run_night(tmp_path, KEY, lambda: clock[0], sleep, fetch, lambda *a: 1 / 0) is False
    assert clock[0] < datetime(2027, 1, 2)
