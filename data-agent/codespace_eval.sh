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
# 하는 일: 데이터베이스 만들기 → 모델마다 2문항으로 로그인 확인 → 30문항 → 보고서 → 결과 파일만 llm-eval/<날짜> 브랜치로 push
# (data-projects 에 쓸 권한이 없으면 이 Codespace 의 저장소, 예: personal-assistant 로).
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

# 결과 파일만 담은 커밋을 임시 폴더에서 만들어 올립니다(이 폴더의 main 은 건드리지 않음).
# data-projects 에 쓸 권한이 없으면(Codespace 토큰은 보통 자기 저장소만 씀) 이 Codespace 의 저장소로 올립니다.
upload() {
    local tmp branch target files=()
    for m in "${models[@]}"; do [ -f "reports/llm_eval/$m.jsonl" ] && files+=("reports/llm_eval/$m.jsonl"); done
    [ ${#files[@]} -eq 0 ] && return 0
    branch="llm-eval/$(date -u +%Y%m%d-%H%M)"
    tmp=$(mktemp -d)
    mkdir -p "$tmp/data-agent/reports/llm_eval"
    cp reports/llm_eval.md "$tmp/data-agent/reports/"
    cp "${files[@]}" "$tmp/data-agent/reports/llm_eval/"
    (
        cd "$tmp" && git init -q && git add -A &&
            git -c user.name="${GITHUB_USER:-codespace}" -c user.email="${GITHUB_USER:-codespace}@users.noreply.github.com" \
                commit -q -m "data-agent: 실제 LLM 평가 결과 (${models[*]}, Codespace)"
    ) || return 1
    for target in 0Ju12/data-projects ${GITHUB_REPOSITORY:-}; do
        if git -C "$tmp" push -q "https://github.com/$target" "HEAD:refs/heads/$branch" 2>/dev/null; then
            echo "올림: https://github.com/$target/tree/$branch"
            rm -rf "$tmp"
            return 0
        fi
    done
    rm -rf "$tmp"
    return 1
}

if ! upload; then
    problems+=("결과를 올리지 못했습니다 — 결과는 이 Codespace 의 $(pwd)/reports 에 남아 있습니다")
fi

echo
[ ${#done_models[@]} -gt 0 ] && echo "끝난 모델: ${done_models[*]}"
for p in "${problems[@]}"; do echo "확인 필요: $p"; done
[ ${#problems[@]} -eq 0 ]
