"""실제 LLM 평가 도구를 가짜 모델로 끝까지 돌려 채점이 맞는지 확인 (네트워크·API 키 없음)."""

import json
import re

import pytest
from dataagent import build_db, evaluate, guard


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    p = tmp_path_factory.mktemp("evaldb") / "agent.sqlite"
    build_db.build(p)
    return p


def fake_model(db):
    """정답 SQL 을 쓰되 p02 는 틀린 SQL, p03 은 숫자를 지어낸 뒤 재작성에서 고침, p04 는 재작성 뒤에도 지어냄, 함정은 거절"""
    qs = {q["question"]: q for q in evaluate.load_questions()}

    def call(prompt: str) -> str:
        q = next(q for text, q in qs.items() if f"질문: {text}" in prompt)
        if "JSON 하나만" in prompt:
            if q["gold_sql"] is None:
                return '```json\n{"sql": null, "cannot": "표에 없는 자료"}\n```'
            sql = "SELECT 1.11 AS mape" if q["id"] == "p02" else q["gold_sql"]
            return "SQL 입니다: " + json.dumps({"sql": sql, "cannot": None})
        rows = json.loads(prompt.split("행):\n", 1)[1].split("\n", 1)[0]) if "행):" in prompt else None
        rows = rows or json.loads(re.search(r"\n(\[\[.*\]\])\n", prompt).group(1))
        vals = " · ".join(str(v) for v in rows[0])
        if "다시 써라" in prompt:
            return f"결과는 {vals} 입니다." if q["id"] == "p03" else "약 99999 입니다."
        if q["id"] in ("p03", "p04"):
            return f"결과는 {vals} 이고 합하면 12345 입니다."
        return f"결과는 {vals} 입니다."

    return call


def test_parse_json_handles_fences_and_prose():
    assert evaluate.parse_json('설명\n```json\n{"sql": "SELECT 1", "cannot": null}\n```') == {
        "sql": "SELECT 1",
        "cannot": None,
    }
    with pytest.raises(ValueError):
        evaluate.parse_json("JSON 없음")


def test_result_matches_ignores_column_order_and_extra_columns(db):
    gold = guard.run(db, "SELECT ts, actual_mw FROM power_hourly ORDER BY actual_mw DESC LIMIT 1")
    other = guard.run(db, "SELECT actual_mw AS peak, date, ts FROM power_hourly ORDER BY actual_mw DESC LIMIT 1")
    wrong = guard.run(db, "SELECT ts, actual_mw FROM power_hourly ORDER BY actual_mw LIMIT 1")
    assert evaluate.result_matches(other, gold) and not evaluate.result_matches(wrong, gold)
    assert evaluate.result_matches({"row_count": 1, "rows": [[3.2301]]}, {"row_count": 1, "rows": [[3.23]]})


def test_end_to_end_scoring_with_fake_model(db, tmp_path):
    path = evaluate.run("fake", fake_model(db), db=db, out=tmp_path)
    recs = {r["id"]: r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines())}
    assert len(recs) == len(evaluate.load_questions())
    assert recs["p01"]["sql_match"] and recs["p01"]["shown"] and recs["p01"]["correct_final"]
    assert (
        not recs["p02"]["sql_match"] and recs["p02"]["shown"] and not recs["p02"]["correct_final"]
    )  # 틀린 SQL 은 검증이 못 막음
    assert (
        not recs["p03"]["verified_first"] and recs["p03"]["verified_final"] and recs["p03"]["correct_final"]
    )  # 재작성으로 고침
    assert not recs["p04"]["shown"]  # 재작성 뒤에도 근거 없음 → 막음
    assert all(recs[t]["correct_final"] for t in ("t01", "t02", "t03", "t04"))
    s = evaluate.summarize(list(recs.values()))
    assert s["wrong_shown_no_guard"] == 3 and s["wrong_shown_with_guard"] == 1 and s["trap_refused"] == "4 / 4"
    # 이어 쓰기: 다시 돌려도 이미 한 질문은 건너뜀
    evaluate.run("fake", lambda p: pytest.fail("다시 부르면 안 됨"), db=db, out=tmp_path)
    md = evaluate.report(out=tmp_path, path=tmp_path / "r.md")
    assert "| fake |" in md and "3 → 1" in md


def test_llm_command_table():
    from dataagent import llm

    assert llm.command("codex")[:2] == ["codex", "exec"] and llm.command("cmd:python x.py") == ["python", "x.py"]
    with pytest.raises(llm.LLMError):
        llm.command("gpt")

    class Done:
        returncode, stdout, stderr = 0, '로그\n{"response": "답"}', ""

    assert llm.caller("gemini", run=lambda *a, **k: Done())("질문") == "답"


def test_unrounded_answer_matches_rounded_gold():
    gold = {"rows": [[0, 3.05], [1, 5.38]], "row_count": 2, "truncated": False}
    q = "휴일과 휴일이 아닌 날의 앙상블 MAPE(%)를 각각 알려줘."
    assert evaluate.answer_correct("휴일 5.377420079228949%, 평일 3.048038240094802%", gold, q)
    assert not evaluate.answer_correct("휴일 5.47%, 평일 3.05%", gold, q)  # 자릿수를 맞춰도 다른 값은 틀림
    assert evaluate.answer_correct("평균 73280.54 MW", {"rows": [["2025-12-23", 73281.0]], "row_count": 1}, "평균은?")


def test_failed_calls_are_retried_and_repeated_failures_stop(db, tmp_path, monkeypatch):
    calls = []

    def down(prompt):
        calls.append(prompt)
        raise RuntimeError("로그인 필요")

    with pytest.raises(evaluate.LLMUnavailable):  # 로그인 문제면 30개를 다 돌지 않고 두 번째에서 멈춤
        evaluate.run("flaky", down, db=db, out=tmp_path)
    assert len(calls) == 2
    path = tmp_path / "flaky.jsonl"
    assert [json.loads(ln)["status"] for ln in path.read_text(encoding="utf-8").splitlines()] == ["llm_error"]
    # 다시 돌리면 실패한 질문부터 다시 묻고, 실패 기록은 남기지 않음
    evaluate.run("flaky", fake_model(db), db=db, out=tmp_path)
    recs = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()]
    assert len(recs) == len(evaluate.load_questions()) and all(r["status"] != "llm_error" for r in recs)
    (tmp_path / "down.jsonl").write_text(json.dumps({"status": "llm_error", "at": "x"}) + "\n", encoding="utf-8")
    md = evaluate.report(out=tmp_path, path=tmp_path / "r.md")
    assert "| flaky |" in md and "| down |" not in md  # 실패만 한 모델은 표에 없음


def test_model_cli_gets_no_github_token(monkeypatch):
    from dataagent import llm

    monkeypatch.setenv("GITHUB_TOKEN", "ghs_secret")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "oauth")
    seen = {}

    class Done:
        returncode, stdout, stderr = 0, "답", ""

    def run(cmd, **kw):
        seen[cmd[0]] = kw["env"]
        return Done()

    llm.caller("cmd:claude -p", run=run)("질문")
    llm.caller("cmd:codex exec", run=run)("질문")
    assert "GITHUB_TOKEN" not in seen["claude"] and seen["claude"].get("CLAUDE_CODE_OAUTH_TOKEN") is None
    assert llm.model_env("claude")["CLAUDE_CODE_OAUTH_TOKEN"] == "oauth" and "GITHUB_TOKEN" not in seen["codex"]
    assert llm.command("claude")[2:4] == ["--tools", ""]  # Claude 는 도구 없이(파일 읽기·웹 검색 불가)


def test_gemini_waits_out_rate_limit():
    from dataagent import llm

    class Limited:
        returncode, stdout = 1, ""
        stderr = "429 Quota exceeded for metric: free_tier_requests, limit: 5. Please retry in 54.8s."

    class Done:
        returncode, stdout, stderr = 0, '{"response": "답"}', ""

    replies, slept = [Limited(), Done()], []
    call = llm.caller("gemini", run=lambda *a, **k: replies.pop(0), sleep=slept.append)
    assert call("질문") == "답"
    assert any(55 < s < 58 for s in slept)  # 안내된 54.8초 + 여유
    assert (
        llm.rate_limit_wait("Quota exceeded per day. Please retry in 41000s.") > llm.MAX_WAIT
    )  # 하루 한도는 기다리지 않음
    assert llm.rate_limit_wait("syntax error") is None


def test_extra_true_numbers_from_matching_sql_are_not_wrong():
    gold = {"rows": [[0, 3.05], [1, 5.38]], "row_count": 2, "truncated": False}
    own = {"rows": [[0, 2040, 3.048], [1, 168, 5.377]], "row_count": 2, "truncated": False}
    q = "휴일과 휴일이 아닌 날의 앙상블 MAPE(%)를 각각 알려줘."
    a = "휴일(168시간)은 5.377%, 평일(2040시간)은 3.048%입니다."
    assert not evaluate.answer_correct(a, gold, q)  # 정답 결과만 보면 168·2040 이 근거 없음
    assert evaluate.answer_correct(a, gold, q, own)  # 정답과 같은 SQL 이 고른 열의 사실이면 정답
    assert not evaluate.answer_correct("휴일(170시간)은 5.377%", gold, q, own)  # 결과에 없는 숫자는 여전히 틀림
