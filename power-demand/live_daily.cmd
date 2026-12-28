@echo off
rem PC side of the daily live scoring. See "power-demand/README.md".
rem Gets today's 5-minute demand from the public data portal and pushes it to the power-live branch.
rem Forecasting and scoring run on GitHub Actions. The key stays in the user variable DATA_GO_KR_KEY.
setlocal
set PYTHONUTF8=1
cd /d %~dp0
set "LIVE=%~dp0..\..\power-live"
if not exist "%LIVE%\.git" (
  git fetch -q origin power-live:refs/remotes/origin/power-live || exit /b 1
  git worktree add -q --track -B power-live "%LIVE%" origin/power-live || exit /b 1
)
echo [%date% %time%] >> "%LIVE%\..\power-live.log"
python -m powerfc.collect --dir "%LIVE%" --push >> "%LIVE%\..\power-live.log" 2>&1
set RC=%errorlevel%
rem Update the code last, on one line, so this file never changes while it runs.
git pull --ff-only -q & exit /b %RC%
