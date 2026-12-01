"""평가에서 부를 LLM. API 키 대신 Codespace 에 로그인해 둔 CLI 를 그대로 씁니다.

    claude   Claude Code CLI   (claude -p)
    codex    OpenAI Codex CLI  (codex exec, 읽기 전용 샌드박스)
    gemini   Gemini CLI        (gemini -p, plan 모드)
    cmd:...  표준 입력으로 프롬프트를 받아 답을 찍는 아무 명령 (예: "cmd:python my_model.py")

각 호출은 빈 임시 폴더에서 돌아, 모델이 저장소 파일(정답 SQL 이 든 evals/)을 읽을 수 없게 합니다.
Claude 는 도구를 모두 끄고(--tools ""), 모델에게는 GitHub 토큰을 넘기지 않습니다(Codespace 의 GITHUB_TOKEN 은 쓰기 권한이 있음).
Gemini 무료 등급은 분당 5회라 호출 사이를 띄우고, 한도에 걸리면 안내된 시간만큼 기다렸다 다시 묻습니다.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable

TIMEOUT = 300
MIN_GAP = {"gemini": 13.0}  # 호출 사이 최소 간격(초). Gemini 무료 등급 분당 5회 → 13초
RETRY_IN = re.compile(r"retry in ([\d.]+)\s*s", re.I)
MAX_WAIT = 150  # 이보다 오래 기다리라면(하루 한도 등) 기다리지 않고 실패로 둠
RETRIES = 3

COMMANDS = {
    "claude": ["claude", "-p", "--tools", "", "--output-format", "text"],
    "codex": ["codex", "exec", "--skip-git-repo-check", "--sandbox", "read-only", "-c", 'web_search="disabled"', "-"],
    "gemini": ["gemini", "-p", " ", "--output-format", "json", "--approval-mode", "plan", "--skip-trust"],
}


HIDDEN = ("GITHUB_TOKEN", "GH_TOKEN", "GITHUB_CODESPACE_TOKEN")


def model_env(name: str) -> dict[str, str]:
    """모델 CLI 에 넘길 환경 변수: GitHub 토큰은 빼고, Claude 로그인 토큰은 claude 에만."""
    env = {k: v for k, v in os.environ.items() if k not in HIDDEN}
    if name != "claude":
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    return env


class LLMError(RuntimeError):
    pass


def command(name: str) -> list[str]:
    if name.startswith("cmd:"):
        return shlex.split(name[4:])
    if name not in COMMANDS:
        raise LLMError(f"모델은 {', '.join(COMMANDS)} 또는 cmd:<명령> 중 하나: {name}")
    return COMMANDS[name]


def rate_limit_wait(text: str) -> float | None:
    """'한도 초과, N초 뒤 다시' 오류면 기다릴 초, 아니면 None."""
    low = text.lower()
    if not ("quota" in low or "rate limit" in low or "429" in low or "resource_exhausted" in low):
        return None
    m = RETRY_IN.search(text)
    return float(m.group(1)) + 2 if m else 60.0


def caller(name: str, run=subprocess.run, sleep=time.sleep) -> Callable[[str], str]:
    cmd = command(name)
    if run is subprocess.run:
        found = shutil.which(cmd[0])  # Windows 의 claude.cmd·gemini.cmd 같은 npm 실행 파일도 찾도록 전체 경로로 바꿈
        if not found:
            raise LLMError(f"{cmd[0]} CLI 가 없습니다. 설치·로그인한 뒤 다시 실행하세요.")
        cmd = [found, *cmd[1:]]

    env = model_env(name)
    gap = MIN_GAP.get(name, 0.0)
    last = [-gap]

    def once(prompt: str):
        wait = gap - (time.monotonic() - last[0])
        if wait > 0:
            sleep(wait)
        last[0] = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="eval-") as empty:
            return run(cmd, input=prompt, capture_output=True, text=True, cwd=empty, timeout=TIMEOUT, env=env)

    def call(prompt: str) -> str:
        for attempt in range(RETRIES + 1):
            done = once(prompt)
            wait = rate_limit_wait((done.stdout or "") + (done.stderr or ""))
            if wait is None or attempt == RETRIES or wait > MAX_WAIT:
                break
            print(f"  {name} 사용 한도 — {wait:.0f}초 기다렸다 다시 묻습니다", file=sys.stderr)
            sleep(wait)
        out = done.stdout
        if name == "gemini":
            try:
                data = json.loads(out[out.find("{") :])
            except ValueError:
                raise LLMError("Gemini 응답을 읽지 못함: " + done.stderr[-500:]) from None
            if data.get("error"):
                raise LLMError("Gemini 오류: " + json.dumps(data["error"], ensure_ascii=False)[:300])
            out = data.get("response") or ""
        if done.returncode or not out.strip():
            raise LLMError(f"{name} 실패 (종료 코드 {done.returncode}): {done.stderr[-500:]}")
        return out.strip()

    return call
