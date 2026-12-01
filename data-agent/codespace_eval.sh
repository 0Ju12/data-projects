#!/usr/bin/env bash
# 네오(개인 비서) Codespace 에서 실제 LLM 평가를 돌리고 결과를 브랜치로 올립니다.
# 로그인은 네오가 이미 쓰는 claude·codex·gemini CLI 를 그대로 씁니다(API 키·새 로그인 불필요).
#
#   네오 Codespace 터미널에서 한 줄:
#   cd ~ && { [ -d data-projects ] || git clone https://github.com/0Ju12/data-projects; } && { git -C data-projects pull --ff-only || echo "(최신으로 받지 못해 지금 있는 그대로 진행)"; } && bash data-projects/data-agent/codespace_eval.sh
#
#   모델을 고르려면 뒤에 이름을 붙입니다 (기본: claude gemini — codex 는 2026-11-30 에 이미 잼):
#   bash data-projects/data-agent/codespace_eval.sh claude codex gemini
#
# 하는 일: 데이터베이스 만들기 → 모델마다 2문항으로 로그인 확인 → 30문항 → 보고서 → llm-eval/<날짜> 브랜치로 push.
# 중간에 멈춰도 다시 실행하면 이미 한 질문은 건너뛰고 이어서 합니다. 평가는 표준 라이브러리만 써서 pip 설치가 없습니다.
set -uo pipefail
cd "$(dirname "$0")"

models=("$@")
[ ${#models[@]} -eq 0 ] && models=(claude gemini)
PY=$(command -v python3 || command -v python)

echo "== 데이터베이스 만들기"
"$PY" -m dataagent.build_db || exit 1

done_models=() problems=()
for m in "${models[@]}"; do
    echo
    echo "== $m"
    if ! command -v "$m" >/dev/null; then
        problems+=("$m: CLI 가 없습니다 (npm install -g 로 설치)")
        continue
    fi
    if ! "$PY" -m dataagent.evaluate --model "$m" --only p01,t01 >/dev/null; then
        problems+=("$m: 로그인 확인 실패 — 터미널에서 '$m' 을 한 번 실행해 로그인하세요")
        continue
    fi
    if "$PY" -m dataagent.evaluate --model "$m" >/dev/null; then
        done_models+=("$m")
    else
        problems+=("$m: 중간에 멈춤 — 같은 명령을 다시 실행하면 이어서 합니다")
    fi
done

echo
"$PY" -m dataagent.evaluate --report

if [ ${#done_models[@]} -gt 0 ]; then
    branch="llm-eval/$(date -u +%Y%m%d-%H%M)"
    # 네오 Codespace 는 git 사용자 정보가 비어 있을 수 있어 이 커밋에만 이름을 붙입니다.
    git add reports/llm_eval.md
    for m in "${done_models[@]}"; do git add "reports/llm_eval/$m.jsonl"; done
    if git -c user.name="${GITHUB_USER:-codespace}" -c user.email="${GITHUB_USER:-codespace}@users.noreply.github.com" \
        commit -q -m "data-agent: 실제 LLM 평가 결과 (${done_models[*]}, Codespace)"; then
        if git push -q origin "HEAD:refs/heads/$branch"; then
            echo "올림: https://github.com/0Ju12/data-projects/compare/main...$branch"
        else
            problems+=("결과를 올리지 못했습니다 — reports/ 는 이 Codespace 의 data-projects 폴더에 남아 있습니다")
        fi
        git reset -q HEAD~1  # main 은 되돌리되 결과 파일은 남겨, 다음 실행이 pull 에 막히지 않고 이어서 하게 함
    fi
fi

echo
[ ${#done_models[@]} -gt 0 ] && echo "끝난 모델: ${done_models[*]}"
for p in "${problems[@]}"; do echo "확인 필요: $p"; done
[ ${#problems[@]} -eq 0 ]
