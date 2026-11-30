@echo off
rem 매일 실전 채점 — 한국 PC에서 실행 (README '매일 실전 채점')
rem   live_daily.cmd          매일 0시 20분: 받기 → 채점 → 오늘 예측 → 커밋·푸시
rem   live_daily.cmd fetch    5분마다: 받기만 (API 가 현재 값 하나만 줄 때)
rem KPX_URL 은 setx 로 한 번 저장해 둡니다. 인증키는 저장소에 들어가지 않습니다.
cd /d %~dp0
if "%1"=="fetch" (
  python -m powerfc.live fetch
  exit /b %errorlevel%
)
git pull --rebase -q || exit /b 1
python -m powerfc.live daily || exit /b 1
git add data/live/actual_hourly.csv data/live/forecasts.csv reports/live.json README.md
git diff --cached --quiet && exit /b 0
git commit -q -m "power: live forecast %date%"
git pull --rebase -q && git push -q
