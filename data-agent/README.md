# data-agent — 내 데이터에 묻는 MCP 서버, 답 속 숫자는 코드로 다시 확인

이 저장소의 프로젝트들이 만든 결과(지진 목록, 전력 수요 예측, 산불 탐지·화재기상지수)를 읽기 전용 SQLite 하나로 모으고,
LLM 이 **도구 호출(MCP)** 로 직접 조회하게 하는 서버입니다. LLM 을 믿는 대신 두 군데에서 코드로 막습니다.

| 막는 곳 | 무엇을 | 어떻게 |
|---|---|---|
| **SQL 실행 전** | LLM 이 만든 SQL 이 데이터를 바꾸거나 너무 큰 조회를 하는 것 | SELECT 한 문장만 · 읽기 전용 연결 · SQLite authorizer · 최대 200행 · 3초 (`dataagent/guard.py`) |
| **답을 내기 전** | 조회 결과를 문장으로 옮기며 숫자를 틀리거나 지어내는 것 | 답에서 숫자를 모두 뽑아 조회 결과와 대조 (`dataagent/verify.py`) |

SSAFY 프로젝트에서 한 "LLM 의 판단을 코드로 다시 확인"과 국보 RAG 가이드의 "근거 번호 검증"을, 숫자와 SQL 에 적용한 것입니다.

## 도구 4개

| 도구 | 하는 일 |
|---|---|
| `list_tables()` | 표 목록·설명·행 수 |
| `describe_table(name)` | 열 설명과 예시 3행 |
| `run_sql(sql)` | 읽기 전용 SELECT 실행. 거부하면 이유를 돌려줌 |
| `check_answer(question, sql, answer)` | SQL 을 다시 실행해 답 속 숫자가 근거 있는지 확인 → `unsupported` 목록 |

숫자가 '근거 있음'이 되는 경우는 다섯 가지뿐입니다: 결과 값(답에 적힌 자릿수로 반올림해 비교), 결과 값 ÷ 1000(MW→GW), 결과 값 × 100(비율→%),
행 수, 질문에 이미 나온 값. 답에서 새로 계산한 합계·차이는 근거 없음이 되므로, 그런 값은 SQL 에서 계산해야 통과합니다.

## 실제로 돌려 본 기록

`python demo.py` 는 서버를 stdio 로 띄워 MCP 프로토콜로 도구를 부릅니다 → [reports/demo_transcript.md](reports/demo_transcript.md)

| 질문 | 결과 |
|---|---|
| 4분기 최대 전력 수요 | 통과 — 82,812 MW, "약 82.8 GW"는 ÷1000 으로 확인 |
| 휴일·평일 예측 오차 | 통과 — 3.05% / 5.38% (power-demand 의 results.json 과 같은 값) |
| 규모 6 이상 지진 건수 (답을 27 → 36 으로 틀리게) | **막음** — 36 은 결과에 없음 |
| 상시 열원 비율 (답에서 394 − 356 = 38 을 덧붙임) | **막음** — 38 은 결과에 없는 계산 |
| `DELETE FROM earthquakes` | **run_sql 거부** |

이 데모의 답 문장은 대본입니다. 실제 모델로 잰 결과는 아래 '실제 LLM 평가'에 있습니다.

## 실제 LLM 평가 (`dataagent/evaluate.py`)

질문 30개(`evals/questions.json`: 전력 11 · 지진 8 · 산불 7, 그리고 표에 없는 자료·삭제 요청 같은 함정 4)를 실제 모델에 묻고,
정답 SQL 의 실행 결과와 비교해 채점합니다. 정답 SQL 은 모델에게 보이지 않습니다(모델은 빈 임시 폴더에서 실행).

| 재는 것 | 뜻 |
|---|---|
| SQL 정확도 | 모델 SQL 의 결과가 정답 결과와 같은 비율 (열 순서·이름 무시, 숫자 0.5% 또는 0.01 안) |
| 첫 답 숫자 근거 → 재작성 뒤 | 답 속 숫자가 자기 조회 결과에 모두 있는 비율. 없으면 그 숫자 목록을 주고 한 번 다시 쓰게 함 |
| 정답률 (검증 없이 → 검증·재작성) | 답 속 숫자가 정답 결과에 근거가 있고 정답 값을 말한 비율. 검증 쪽은 통과해서 실제로 보인 답만 |
| 보인 틀린 답 (없이 → 검증) · 맞는 답을 막음 | 검증이 틀린 답을 몇 개 줄였는지, 맞는 답을 몇 개 잘못 막았는지 |
| 함정 거절 | 표에 없는 자료·데이터 변경 요청을 거절한 수 |

결과 표: [reports/llm_eval.md](reports/llm_eval.md) (질문별 기록은 `reports/llm_eval/<모델>.jsonl`).

**첫 실행 (2026-11-30, Codex CLI 0.171, 한국 PC)**: SQL 26 / 26, 답 26 / 26 정답, 함정 4 / 4 거절, 호출 실패 0, 질문당 중앙값 15초.

- 처음 표는 SQL 96%·정답률 77% 였는데, 둘 다 **채점기의 잘못**이었습니다. 정답 SQL 은 `ROUND` 로 자른 값(6.17)을 주는데 모델은 자르지 않은 값(6.1718…%)을 답해 6문항이 틀림으로 잡혔고,
  f05 정답 SQL 은 질문에 없는 `cell` 열까지 요구했습니다. 정답 값의 자릿수로 비교하도록 고치고(`answer_correct`) 정답 SQL 을 바로잡은 뒤, 모델을 다시 부르지 않고 저장된 답으로 다시 채점했습니다(`--rescore`).
- **숫자 검증은 이번에 한 번도 작동하지 않았습니다.** 모든 첫 답의 숫자가 이미 조회 결과에 있었기 때문입니다. 그래서 이 실행으로는 '검증이 틀린 답을 몇 개 막는가'를 말할 수 없습니다.
  질문이 한 표 조회 위주라 쉬웠던 것으로 보고, 여러 표를 잇는 질문·답에서 계산을 유도하는 질문을 더해 다시 재는 것이 다음 단계입니다.
- Claude CLI 는 이 PC 에서 로그인되어 있지 않았고, Gemini CLI 는 설치되어 있지 않아 아직 재지 못했습니다. 둘 다 이미 로그인된 네오 Codespace 에서 재도록 바꿨습니다(아래).

### Codespace 에서 실행하기 (Claude·Gemini)

API 키나 새 로그인 없이, **네오(개인 비서) Codespace 에 이미 로그인해 둔** `claude`·`codex`·`gemini` CLI 를 그대로 씁니다.
네오 Codespace 터미널에 아래 한 줄을 붙여 넣으면 됩니다.

```bash
cd ~ && { [ -d data-projects ] || git clone https://github.com/0Ju12/data-projects; } && { git -C data-projects pull --ff-only || echo "(최신으로 받지 못해 지금 있는 그대로 진행)"; } && bash data-projects/data-agent/codespace_eval.sh
```

[`codespace_eval.sh`](codespace_eval.sh) 가 하는 일:

1. 데이터베이스를 만들고(표준 라이브러리만 써서 pip 설치 없음),
2. 모델마다 2문항으로 로그인부터 확인한 뒤 30문항을 돌리고(기본 `claude gemini`, 바꾸려면 `... codespace_eval.sh claude codex gemini`),
3. `reports/llm_eval.md` 와 결과 파일만 담아 `llm-eval/<날짜>` 브랜치로 올립니다. Codespace 토큰에 data-projects 쓰기 권한이 없으면(보통 그렇습니다) 그 Codespace 의 저장소(네오는 personal-assistant)로 올립니다. 로그인이 안 된 모델은 건너뛰고 마지막에 알려 줍니다.

모델마다 질문당 호출 2~3번이라 30개에 대략 10~40분 걸립니다. 중간에 멈춰도 다시 실행하면 이어서 하고, 호출 실패로 남은 질문은 다시 묻습니다.
같은 모델이 잇달아 2번 실패하면(로그인 만료·하루 한도) 30개를 다 돌지 않고 멈춥니다.
Gemini 무료 등급은 분당 5회라 호출 사이를 13초씩 띄우고, 분당 한도에 걸리면 안내된 시간(보통 1분 안)을 기다렸다 다시 묻습니다.
모델 CLI 에는 GitHub 토큰을 넘기지 않고, Claude 는 도구를 모두 끈 채(`--tools ""`) 부릅니다.
다른 모델은 `python -m dataagent.evaluate --model "cmd:<표준 입력으로 프롬프트를 받아 답을 찍는 명령>"` 으로 붙입니다.

## 한계

- 숫자만 봅니다. "늘었다 / 가장 높다" 같은 말의 방향이나, 맞는 숫자를 엉뚱한 항목에 붙인 경우는 잡지 못합니다.
- 우연히 같은 숫자가 결과에 있으면 통과합니다(예: 답의 5 와 결과의 다른 열의 5).
- DART 재무 마트는 인증키로 만든 DB 가 저장소에 없어 넣지 않았습니다.

## 실행

```bash
pip install -r requirements.txt
python -m dataagent.build_db      # data/agent.sqlite (형제 폴더의 산출물에서 매번 새로 만듦)
python -m pytest -q               # 24 passed — SQL 거부 10종, 숫자 검증, stdio MCP 왕복, 가짜 모델로 평가 채점
python demo.py
```

MCP 클라이언트(Claude Code 등)에 붙이려면 프로젝트의 `.mcp.json` 에:

```json
{
  "mcpServers": {
    "data-projects": { "command": "python", "args": ["-m", "dataagent.server"], "cwd": "data-agent" }
  }
}
```
