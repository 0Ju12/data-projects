@echo off
rem 매일 실전 채점의 PC 쪽 — 전력거래소 5분 수요를 받아 power-live 브랜치에 올림 (README '매일 실전 채점')
rem 예측과 채점은 GitHub Actions 가 합니다. 인증키는 환경변수 DATA_GO_KR_KEY 에만 있습니다.
setlocal
set PYTHONUTF8=1
cd /d %~dp0
set "LIVE=%~dp0..\..\power-live"
if not exist "%LIVE%\.git" (
  git fetch -q origin power-live:refs/remotes/origin/power-live || exit /b 1
  git worktree add -q --track -B power-live "%LIVE%" origin/power-live || exit /b 1
)
python -m powerfc.collect --dir "%LIVE%" --push >> "%LIVE%\..\power-live.log" 2>&1
set RC=%errorlevel%
rem 코드 갱신은 맨 뒤에 — 실행 중인 이 파일이 바뀌지 않게, 다음 실행부터 반영
git pull --ff-only -q & exit /b %RC%
