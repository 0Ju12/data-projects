"""매일 실전 채점: 받은 5분 자료 → 시간 평균, 예측 기록(고치지 않음), 채점·README 표 (네트워크 없음)."""

from datetime import date, datetime, timedelta

from powerfc import data, live

JSON_BODY = b"""{"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": [
 {"baseDatetime": "20261130000500", "currPwrTot": "60000"},
 {"baseDatetime": "20261130001000", "currPwrTot": "62000"},
 {"baseDatetime": "20261130010000", "currPwrTot": "64000"},
 {"baseDatetime": "20261130010500", "currPwrTot": "70000"}]}}}}"""

XML_BODY = b"""<response><header><resultCode>00</resultCode></header><body><items>
<item><baseDatetime>202611301205</baseDatetime><currPwrTot>71000</currPwrTot></item>
<item><baseDatetime>202611301300</baseDatetime><currPwrTot>73000</currPwrTot></item>
</items></body></response>"""


def test_parse_and_hour_rule():
    h = live.to_hourly(live.parse_items(JSON_BODY))
    # 00:05·00:10·01:00 은 0시 구간(전력거래소 '1시' 열과 같은 규칙), 01:05 는 1시 구간
    assert h[datetime(2026, 11, 30, 0)] == (62000.0, 3) and h[datetime(2026, 11, 30, 1)] == (70000.0, 1)
    assert live.to_hourly(live.parse_items(XML_BODY)) == {datetime(2026, 11, 30, 12): (72000.0, 2)}


def test_portal_error_is_raised():
    body = "<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>30</returnReasonCode><returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg></cmmMsgHeader></OpenAPI_ServiceResponse>"
    try:
        live.parse_items(body.encode())
    except RuntimeError as e:
        assert "30" in str(e)
    else:
        raise AssertionError


def test_merge_keeps_more_complete_hour(tmp_path):
    p = tmp_path / "a.csv"
    t = datetime(2026, 11, 30, 0)
    live.merge_actual({t: (61000.0, 12)}, p)
    assert live.merge_actual({t: (50000.0, 3)}, p) == 0  # 일부만 받은 값이 온전한 값을 덮지 않음
    assert live.load_actual(p)[t] == (61000.0, 12)


def test_forecast_once_then_score(tmp_path, monkeypatch):
    for name in ("ACTUAL", "FORECASTS", "REPORT", "README"):
        monkeypatch.setattr(live, name, tmp_path / {"README": "R.md", "REPORT": "live.json"}.get(name, f"{name}.csv"))
    (tmp_path / "R.md").write_text(f"앞\n{live.START}\n{live.END}\n뒤\n", encoding="utf-8")
    day = date(2025, 12, 10)  # 2025 공식 자료로 '그날까지 모은 것처럼' 다시 돌려 봄
    assert live.forecast(day, made_at=datetime(2025, 12, 10, 0, 20)) == 24
    assert live.forecast(day) == 0  # 같은 날은 다시 기록하지 않음
    s = dict(data.load_demand(live.ROOT / "data" / "kpx_hourly_demand_2025.csv"))
    t0 = datetime(2025, 12, 10)
    live.merge_actual({t0 + timedelta(hours=h): (s[t0 + timedelta(hours=h)], 12) for h in range(24)})
    out = live.score()
    assert out["scored_days"] == 1 and 0 < out["mape_all"] < 6 and out["days"][0]["naive_mape"] > 0
    assert "채점 1일" in (tmp_path / "R.md").read_text(encoding="utf-8")
