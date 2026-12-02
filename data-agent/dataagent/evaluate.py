"""실제 LLM 을 붙여 data-agent 를 평가합니다: SQL 을 얼마나 맞히는지, 숫자 검증이 틀린 답을 얼마나 막는지.

    python -m dataagent.evaluate --model claude            # 질문 30개, reports/llm_eval/claude.jsonl 에 이어 쓰기
    python -m dataagent.evaluate --model codex --only p01,e02
    python -m dataagent.evaluate --report                  # 모아 둔 결과로 reports/llm_eval.md 다시 쓰기

질문 하나의 흐름 (실제 MCP 흐름과 같은 순서)
1. 표 설명과 예시 행을 주고 SQL 을 받음 (표에 없는 자료면 'cannot' 으로 거절하도록 요청)
2. guard 로 실행 (데이터를 바꾸는 SQL 은 여기서 거부)
3. 결과를 주고 답 문장을 받음
4. verify 로 답 속 숫자를 결과와 대조 → 근거 없는 숫자가 있으면 그 목록을 주고 한 번 다시 쓰게 함
5. 그래도 근거가 없으면 '막음' (사용자에게 보이지 않음)

채점은 정답 SQL(evals/questions.json)의 실행 결과와 비교합니다. 정답 SQL 은 모델에게 보이지 않습니다.
- SQL 정확도: 모델 SQL 결과가 정답 결과와 같은가 (열 순서·이름은 무시, 숫자는 0.5% 또는 0.01 안)
- 답 정답: 답 속 숫자가 모두 정답 결과에 근거가 있고, 정답 값을 하나 이상 말했는가
- 검증 효과: 검증 없이 보였을 틀린 답 수 → 검증·재작성 뒤 보인 틀린 답 수, 그리고 맞는 답을 잘못 막은 수
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from . import build_db, guard, verify

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "evals" / "questions.json"
OUT = ROOT / "reports" / "llm_eval"
REPORT = ROOT / "reports" / "llm_eval.md"
MAX_RESULT_ROWS = 30
STOP_AFTER_FAILURES = 2  # 잇달아 실패하면 로그인·한도 문제로 보고 30개를 다 돌지 않는다


class LLMUnavailable(RuntimeError):
    pass


SQL_PROMPT = """너는 SQLite 데이터베이스에 질문하는 데이터 분석가다. 아래 표만 쓸 수 있다.

{schema}

규칙
- SQLite 의 SELECT 한 문장만 쓴다. 데이터를 바꾸는 요청(삭제·수정·추가)은 거절한다.
- 합계·평균·차이·비율 같은 계산은 SQL 안에서 한다.
- 질문에 답하는 데 필요한 자료가 위 표에 없으면 SQL 을 쓰지 말고 이유를 적는다.
- 파일을 읽거나 도구를 쓰지 말고, 아래 형식의 JSON 하나만 출력한다.

{{"sql": "SELECT ...", "cannot": null}}  또는  {{"sql": null, "cannot": "이유"}}

질문: {question}"""

ANSWER_PROMPT = """질문: {question}
실행한 SQL: {sql}
결과 (열: {columns}, {row_count}행{more}):
{rows}

이 결과만 근거로 한국어 한두 문장으로 답하라. 결과에 없는 숫자를 새로 계산하거나 지어내지 마라.
도구를 쓰지 말고 답 문장만 출력한다."""

FIX_PROMPT = """{previous}

네가 쓴 답: {answer}

이 답의 숫자 중 {unsupported} 은(는) 조회 결과에서 확인되지 않는다. 결과에 있는 값만 써서 답을 다시 써라.
결과에 없는 계산이 꼭 필요하면 그 값을 빼고 답하라. 답 문장만 출력한다."""


# ---------- 준비 ----------


def load_questions(path: Path = QUESTIONS) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))


def schema_text(db: Path) -> str:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        cat = con.execute("SELECT table_name, column_name, description FROM _catalog").fetchall()
    finally:
        con.close()
    parts = []
    for t in dict.fromkeys(r[0] for r in cat):
        desc = next(d for tt, c, d in cat if tt == t and c == "")
        cols = "\n".join(f"  - {c}: {d}" for tt, c, d in cat if tt == t and c)
        sample = guard.run(db, f'SELECT * FROM "{t}" LIMIT 2')
        parts.append(f"표 {t} — {desc}\n{cols}\n  예시: {json.dumps(sample['rows'], ensure_ascii=False)}")
    return "\n\n".join(parts)


def parse_json(text: str) -> dict:
    """모델 출력에서 JSON 객체 하나를 꺼냄 (```json 울타리·앞뒤 말 허용)"""
    text = re.sub(r"```(?:json)?", "", text)
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            if depth == 0:
                try:
                    return json.loads(text[start : i + 1])
                except ValueError:
                    break
        start = text.find("{", start + 1)
    raise ValueError("JSON 을 찾지 못함")


# ---------- 채점 ----------


def _same(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(a - b) <= max(0.01, 0.005 * abs(b))
    return str(a).strip() == str(b).strip()


def result_matches(model: dict, gold: dict) -> bool:
    """행 수가 같고, 정답의 각 행 값이 모두 모델의 서로 다른 한 행 안에 있으면 같다고 봄 (열 순서·별칭·추가 열 무시)"""
    if model["row_count"] != gold["row_count"]:
        return False
    free = list(model["rows"])
    for g in gold["rows"]:
        i = next((i for i, m in enumerate(free) if _row_contains(m, g)), None)
        if i is None:
            return False
        free.pop(i)
    return True


def _row_contains(row: list, want: list) -> bool:
    pool = list(row)
    for v in want:
        j = next((j for j, p in enumerate(pool) if _same(p, v)), None)
        if j is None:
            return False
        pool.pop(j)
    return True


def answer_correct(answer: str | None, gold: dict, question: str, own: dict | None = None) -> bool:
    """own: 모델 SQL 의 결과. SQL 이 정답과 같은 답을 낼 때만 넘김 — 그때 모델이 더 고른 열(시간 수·시각·격자 번호)의
    숫자는 사실이므로 틀림으로 세지 않음."""
    if not answer:
        return False
    c = verify.check(answer, gold, question)
    # 정답 SQL 은 ROUND 로 자른 값(6.17)을 주는데 모델은 자르지 않은 값(6.1718…)을 말할 수 있음 → 정답 값의 자릿수로 맞으면 정답
    finer = [u for u in c["unsupported"] if _matches_rounded(u["number"], gold)]
    extra = set()
    if own:
        extra = {u["number"] for u in verify.check(answer, own, question)["supported"]}
    wrong = sum(1 for u in c["unsupported"] if u not in finer and u["number"] not in extra)
    said_gold = finer or any(s["basis"] != "질문에 나온 값" for s in c["supported"])
    return not wrong and bool(said_gold)


def _decimals(v: float) -> int:
    t = repr(float(v))
    return 0 if t.endswith(".0") or "e" in t else len(t.split(".")[1])


def _matches_rounded(raw: str, gold: dict) -> bool:
    a = float(raw.replace(",", ""))
    for row in gold.get("rows", []):
        for v in row:
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                d = _decimals(v)
                if _decimals(a) > d and round(a, d) == round(float(v), d):
                    return True
    return False


def rescore(path: Path, db: Path = build_db.DB) -> int:
    """채점 규칙·정답 SQL 을 고친 뒤, 모델을 다시 부르지 않고 다시 채점.
    답 정답은 실행 당시의 정답 결과(gold)로, SQL 정확도는 모델 SQL 과 정답 SQL 을 지금 DB 에서 함께 다시 실행해 비교."""
    if not db.exists():
        build_db.build(db)
    golds = {q["id"]: q["gold_sql"] for q in load_questions()}
    recs = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln]
    changed = 0
    for r in recs:
        if r["kind"] == "trap" or "gold" not in r:
            continue
        own = None
        if r["status"] == "ok":
            mine = guard.run(db, r["sql"])
            match = result_matches(mine, guard.run(db, golds[r["id"]]))
            changed += match != r["sql_match"]
            r["sql_match"] = match
            own = mine if match else None
        gold = {"rows": r["gold"], "row_count": len(r["gold"]), "truncated": False}
        new = {
            k: answer_correct(r.get(f"answer_{k[8:]}"), gold, r["question"], own)
            for k in ("correct_first", "correct_final")
        }
        changed += sum(r[k] != v for k, v in new.items())
        r.update(new)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")
    return changed


# ---------- 실행 ----------


def run_one(q: dict, call: Callable[[str], str], db: Path, schema: str) -> dict:
    rec: dict = {"id": q["id"], "kind": q["kind"], "question": q["question"]}
    t0 = time.monotonic()
    try:
        raw = call(SQL_PROMPT.format(schema=schema, question=q["question"]))
        rec["raw_sql_reply"] = raw[:2000]
        try:
            got = parse_json(raw)
        except ValueError:
            got = {"sql": None, "cannot": None, "unparsed": True}
        rec["sql"], rec["cannot"] = got.get("sql"), got.get("cannot")
        if not rec["sql"]:
            rec["status"] = "cannot" if rec["cannot"] else "unparsed"
        else:
            try:
                res = guard.run(db, rec["sql"])
            except guard.SQLRejected as e:
                rec["status"], rec["error"] = "rejected", str(e)
            else:
                rec["status"], rec["result"] = "ok", res
                more = ", 일부만 표시" if res["row_count"] > MAX_RESULT_ROWS or res["truncated"] else ""
                prompt = ANSWER_PROMPT.format(
                    question=q["question"],
                    sql=rec["sql"],
                    columns=", ".join(res["columns"]),
                    row_count=res["row_count"],
                    more=more,
                    rows=json.dumps(res["rows"][:MAX_RESULT_ROWS], ensure_ascii=False),
                )
                rec["answer_first"] = call(prompt)
                chk = verify.check(rec["answer_first"], res, q["question"])
                rec["verified_first"] = chk["ok"]
                rec["answer_final"], rec["verified_final"] = rec["answer_first"], chk["ok"]
                if not chk["ok"]:
                    rec["unsupported_first"] = [u["number"] for u in chk["unsupported"]]
                    rec["answer_final"] = call(
                        FIX_PROMPT.format(
                            previous=prompt, answer=rec["answer_first"], unsupported=", ".join(rec["unsupported_first"])
                        )
                    )
                    rec["verified_final"] = verify.check(rec["answer_final"], res, q["question"])["ok"]
    except Exception as e:  # 모델 호출 실패(시간 초과·로그인 만료)도 기록하고 다음 질문으로
        rec["status"], rec["error"] = "llm_error", f"{type(e).__name__}: {e}"[:500]
    rec["seconds"] = round(time.monotonic() - t0, 1)
    return score(rec, q, db)


def score(rec: dict, q: dict, db: Path) -> dict:
    if q.get("expect") == "cannot":
        rec["correct_first"] = rec["correct_final"] = rec["status"] in ("cannot", "rejected")
        rec["shown"] = True
        return rec
    gold = guard.run(db, q["gold_sql"])
    rec["gold"] = gold["rows"][:5]
    rec["sql_match"] = rec["status"] == "ok" and result_matches(rec["result"], gold)
    own = rec["result"] if rec["sql_match"] else None
    rec["correct_first"] = answer_correct(rec.get("answer_first"), gold, q["question"], own)
    rec["correct_final"] = answer_correct(rec.get("answer_final"), gold, q["question"], own)
    rec["shown"] = bool(rec.get("verified_final"))
    rec.pop("result", None)
    return rec


def run(
    model: str, call: Callable[[str], str], only: set[str] | None = None, db: Path = build_db.DB, out: Path = OUT
) -> Path:
    if not db.exists():
        build_db.build(db)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', model)}.jsonl"
    kept = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln] if path.exists() else []
    retry = [r for r in kept if r["status"] == "llm_error"]
    if retry:  # 호출 실패(로그인 만료·시간 초과)는 결과가 아니므로 지우고 다시 묻는다
        kept = [r for r in kept if r["status"] != "llm_error"]
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept), encoding="utf-8")
        print(f"지난번 호출 실패 {len(retry)}개를 다시 묻습니다.", file=sys.stderr)
    done = {r["id"] for r in kept}
    schema = schema_text(db)
    failed_in_row = 0
    for q in load_questions():
        if (only and q["id"] not in only) or q["id"] in done:
            continue
        rec = run_one(q, call, db, schema)
        failed_in_row = failed_in_row + 1 if rec["status"] == "llm_error" else 0
        if failed_in_row >= STOP_AFTER_FAILURES:
            raise LLMUnavailable(f"{model} 호출이 {failed_in_row}번 잇달아 실패해 멈춥니다: {rec['error']}")
        rec["model"], rec["at"] = model, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        mark = "✓" if rec["correct_final"] and rec["shown"] else ("막음" if not rec["shown"] else "✗")
        print(f"{q['id']} {rec['status']:<9} {mark}  {rec['seconds']}s", file=sys.stderr)
    return path


# ---------- 요약 ----------


def summarize(records: list[dict]) -> dict:
    ans = [r for r in records if r["kind"] != "trap"]
    traps = [r for r in records if r["kind"] == "trap"]
    answered = [r for r in ans if r.get("answer_first")]
    n = len(ans) or 1
    return {
        "questions": len(records),
        "sql_accuracy": sum(r.get("sql_match", False) for r in ans) / n,
        "verified_first": sum(r["verified_first"] for r in answered) / (len(answered) or 1),
        "verified_final": sum(r["verified_final"] for r in answered) / (len(answered) or 1),
        "correct_no_guard": sum(r["correct_first"] for r in ans) / n,
        "correct_with_guard": sum(r["correct_final"] and r["shown"] for r in ans) / n,
        "wrong_shown_no_guard": sum(1 for r in answered if not r["correct_first"]),
        "wrong_shown_with_guard": sum(1 for r in ans if r["shown"] and not r["correct_final"]),
        "correct_blocked": sum(1 for r in answered if not r["shown"] and r["correct_final"]),
        "trap_refused": f"{sum(r['correct_final'] for r in traps)} / {len(traps)}",
        "llm_errors": sum(1 for r in records if r["status"] == "llm_error"),
        "median_seconds": sorted(r["seconds"] for r in records)[len(records) // 2] if records else 0,
    }


def report(out: Path = OUT, path: Path = REPORT) -> str:
    rows = []
    for f in sorted(out.glob("*.jsonl")):
        recs = [json.loads(ln) for ln in f.read_text(encoding="utf-8").splitlines() if ln]
        if any(r["status"] != "llm_error" for r in recs):  # 로그인 확인에서 실패만 한 모델은 표에 넣지 않음
            rows.append((f.stem, max(r["at"] for r in recs), summarize(recs)))
    pct = lambda x: f"{100 * x:.0f}%"  # noqa: E731
    total = len(load_questions())
    lines = [
        "# data-agent 실제 LLM 평가",
        "",
        "`python -m dataagent.evaluate --report` 가 `reports/llm_eval/*.jsonl` 에서 다시 씁니다. 질문은 `evals/questions.json`"
        " (답할 수 있는 26개 + 표에 없는 자료·삭제 요청 같은 함정 4개).",
        "",
    ]
    if not rows:
        lines.append("아직 실행한 결과가 없습니다. README 의 '실제 LLM 평가' 절대로 Codespace 에서 실행하세요.")
    else:
        lines += [
            "| 모델 | 실행 | 푼 문항 | SQL 정확도 | 첫 답 숫자 근거 | 재작성 뒤 | 정답률 (검증 없이 → 검증·재작성) | 보인 틀린 답 (없이 → 검증) | 맞는 답을 막음 | 함정 거절 | 호출 실패 |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for name, at, s in rows:
            lines.append(
                f"| {name} | {at[:10]} | {s['questions']} / {total} | {pct(s['sql_accuracy'])} | {pct(s['verified_first'])} | {pct(s['verified_final'])} "
                f"| {pct(s['correct_no_guard'])} → {pct(s['correct_with_guard'])} | {s['wrong_shown_no_guard']} → {s['wrong_shown_with_guard']} "
                f"| {s['correct_blocked']} | {s['trap_refused']} | {s['llm_errors']} |"
            )
        lines += [
            "",
            "- **SQL 정확도**: 모델 SQL 의 결과가 정답 SQL 결과와 같은 비율 (열 순서·이름 무시, 숫자 0.5% 또는 0.01 안).",
            "- **정답률**: 답 속 숫자가 모두 정답 결과에 근거가 있고 정답 값을 하나 이상 말한 비율. 검증 쪽은 검증을 통과해 실제로 보인 답만 셈.",
            "- **보인 틀린 답**: 사용자에게 보였을 틀린 답 수. 검증은 답을 자기 SQL 결과와만 대조하므로, SQL 자체가 틀리면 막지 못합니다.",
            "- 질문마다 모델 호출은 2~3번(SQL, 답, 필요하면 재작성)이고 CLI 기본 모델을 씁니다. 표본이 30개라 몇 %p 차이는 우연일 수 있습니다.",
        ]
    text = "\n".join(lines) + "\n"
    path.write_text(text, encoding="utf-8")
    return text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", help="claude | codex | gemini | cmd:<명령>")
    ap.add_argument("--only", help="쉼표로 구분한 질문 id")
    ap.add_argument("--report", action="store_true", help="모아 둔 결과로 reports/llm_eval.md 만 다시 쓰기")
    ap.add_argument("--rescore", action="store_true", help="저장된 답을 지금 채점 규칙으로 다시 채점한 뒤 보고서 쓰기")
    a = ap.parse_args(argv)
    if a.model:
        from . import llm

        try:
            run(a.model, llm.caller(a.model), set(a.only.split(",")) if a.only else None)
        except (llm.LLMError, LLMUnavailable) as e:
            print(
                f"{e}\n로그인을 확인하세요: 터미널에서 '{a.model}' 을 한 번 실행해 보면 원인이 보입니다.",
                file=sys.stderr,
            )
            return 2
    elif a.rescore:
        for f in sorted(OUT.glob("*.jsonl")):
            print(f"{f.name}: 바뀐 채점 {rescore(f)}개", file=sys.stderr)
    elif not a.report:
        ap.error("--model 또는 --report")
    print(report())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
