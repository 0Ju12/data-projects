# 한국 PC 에서 할 일

공공데이터포털(data.go.kr)은 해외 IP 를 막아, GitHub Actions·Codespace·이 저장소를 만든 실행 환경에서는 자료를 받지 못합니다.
아래 세 가지는 한국 PC 에서 한 번(전력은 매일 자동) 돌리고 결과 파일만 커밋하면, 나머지(계산·지도·Pages 배포)는 저장소가 이어서 합니다.

먼저 상태부터 봅니다. 아무것도 바꾸지 않고, 할 일과 다음 명령만 알려 줍니다.

```bat
git clone https://github.com/0Ju12/data-projects && cd data-projects
python scripts\korea_check.py
```

## 1. 응급실 접근성 + 가까운 응급실 (er-access, er-finder)

지금은 임시 응급실 18곳(권역센터 5곳 + OSM 등)으로 계산한 결과입니다. 공식 목록으로 바꾸면 '지역센터 이상 30분' 기준과 시군별 취약 판정이 완성됩니다.

1. 공공데이터포털에서 [국립중앙의료원_전국 응급의료기관 정보 조회 서비스](https://www.data.go.kr/data/15000563/openapi.do) 활용 신청 → 마이페이지의 **일반 인증키(Decoding)** 복사
2. 키 저장 후 새 명령 프롬프트를 엽니다: `setx ER_API_KEY 발급받은키`
3. 인구·도로 원본(해외에서도 받아지지만 커서 저장소에 없음)을 받고 실행합니다.
   ```bat
   cd er-access && python -m eraccess.cli fetch-pop && python -m eraccess.cli fetch-roads && cd ..
   scripts\korea_run.cmd er
   ```
   공식 목록 받기 → 실시간 병상 한 번 → 다시 계산 → 가까운 응급실 격자 다시 만들기 → 테스트 → 커밋·푸시까지 한 번에 합니다.
4. 다음 날 아침 매일 갱신 작업이 [응급실 접근성 지도](https://0ju12.github.io/data-projects/er/)와 [가까운 응급실](https://0ju12.github.io/data-projects/near/)을 새 결과로 배포합니다.
   README 의 '임시 응급실 목록으로 낸 첫 결과' 숫자는 `er-access/data/summary.json` 을 보고 고칩니다.

## 2. 교통사고 핫스팟 (crash-hotspots)

엔진·대조·3D 대시보드는 끝났고 자료만 없습니다. 이 자료는 로그인 후 파일로 내려받는 형식이라 자동으로 받지 않습니다.

1. 공공데이터포털에서 **"도로교통공단 사망 교통사고"** 를 검색해 연도별 파일(사고마다 일시·위경도 또는 UTM-K 좌표가 있는 것)을 받아 `crash-hotspots/data/crashes_<연도>.csv` 로 저장합니다. 5년치면 약 1만 건입니다.
2. (선택) [전국교통사고다발지역표준데이터](https://www.data.go.kr/data/15029185/fileData.do)를 `crash-hotspots/data/official_<연도>.csv` 로 저장하면 공식 다발 지역과 겹침도 셉니다.
3. `scripts\korea_run.cmd crash` — 핫스팟 계산 → 테스트 → 커밋·푸시. 좌표 열을 못 찾으면 멈추고 찾은 열 이름을 보여 주니, 그 이름을 `crash/load.py` 의 별칭에 더하면 됩니다.
4. `docs/data.json` 이 생기면 매일 갱신 작업이 `/crash/` 로 배포합니다. 공통 상단 막대(`geo-data-pipeline/docs/sitebar.js`) 메뉴에 한 줄 추가합니다.

## 3. 전력 수요 매일 실전 채점 (power-demand)

`power-demand/README.md` 의 '매일 실전 채점' 절을 따릅니다. 요약하면 전력거래소 5분 단위 전력수급 API 를 신청해 `setx KPX_URL "요청 주소"` 로 저장하고,
작업 스케줄러에 `power-demand\live_daily.cmd` 를 매일 0시 20분(API 가 현재 값만 주면 5분마다 `fetch` 도)으로 등록합니다. 8일 모이면 예측을 시작하고, 그다음 날부터 채점합니다.

## 지킬 것

- 인증키는 환경변수로만 둡니다. 스크립트는 키를 출력하거나 파일에 쓰지 않습니다(`power-demand/data/live/last_response.txt` 는 응답 원문이고 커밋하지 않음).
- 스크립트는 커밋 전에 `git pull --rebase` 로 매일 갱신 커밋을 먼저 받아, 다른 결과를 덮어쓰지 않습니다.
