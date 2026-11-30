@echo off
chcp 65001 >nul
rem Korea-only steps (data.go.kr blocks foreign IPs). See KOREA.md.
rem   scripts\korea_run.cmd er      official ER list -> er-access rebuild -> er-finder grid -> commit, push
rem   scripts\korea_run.cmd crash   crash CSVs in crash-hotspots\data -> hotspots -> commit, push
cd /d %~dp0..
if /i "%1"=="er" goto er
if /i "%1"=="crash" goto crash
echo usage: scripts\korea_run.cmd er ^| crash
exit /b 1

:er
git pull --rebase -q || exit /b 1
pushd er-access
pip install -q -r requirements.lock || exit /b 1
python -m eraccess.cli korea-fetch || exit /b 1
python -m pytest -q || exit /b 1
popd
pushd er-finder
pip install -q -r requirements.lock || exit /b 1
python build.py || exit /b 1
python -m pytest -q || exit /b 1
popd
git add er-access/data er-access/docs er-finder/docs
git commit -q -m "er-access: rebuild with the official emergency room list"
goto push

:crash
git pull --rebase -q || exit /b 1
pushd crash-hotspots
pip install -q -r requirements.lock || exit /b 1
python -m crash.cli build || exit /b 1
python -m pytest -q || exit /b 1
popd
git add crash-hotspots/data crash-hotspots/docs
git commit -q -m "crash-hotspots: first result from fatal crash data"
goto push

:push
git pull --rebase -q && git push -q
python scripts\korea_check.py
