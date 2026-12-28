# power-live: 전력 수요 예측 실전 기록

코드가 아니라 매일 쌓이는 기록만 있는 브랜치입니다. 만드는 코드는 [main 의 power-demand](https://github.com/0Ju12/data-projects/tree/main/power-demand)에 있고, 결과는 [매일 채점 화면](https://0ju12.github.io/data-projects/power/live.html)에서 봅니다.

| 파일 | 내용 | 쓰는 곳 |
|---|---|---|
| `actual_hourly.csv` | 시간별 실제 수요(MW)와 5분 표본 수. 한국전력거래소 자료 | 한국 PC (23시대에 최대 4번) |
| `forecasts.csv` | 전날 밤에 만든 다음 날 24시간 예측. 끝에 덧붙이기만 하고 고치지 않음. `run` 은 예측한 Actions 실행 번호 | GitHub Actions |
| `live.json` | 날짜별 점수와 빠진 날 | GitHub Actions |
