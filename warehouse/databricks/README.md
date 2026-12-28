# warehouse/databricks — 같은 웨어하우스를 Databricks 에서 돌게 옮기기

[warehouse](../)는 DuckDB 파일 하나로 돕니다. 같은 모델 44개를 Databricks(Delta Lake)에서 도는 SQL 로 옮기고, **두 결과가 같은지 모든 표의 모든 칸을 대조**합니다.

## 지금까지 확인한 것과 아직 아닌 것

| | 상태 |
|---|---|
| 모델 44개 · 시드 3개 · 이력 2개가 Spark 4.3 + Delta Lake 4.5 에서 만들어짐 | 확인 (클라우드가 아닌 일반 리눅스 컴퓨터와 GitHub Actions, 2026-12-28 자료) |
| dbt 테스트: 원본 129개 전부 + 시간대 확인 1개 = 130개 통과 | 확인 |
| DuckDB 결과와 대조: 모델·이력 표 46개, 약 118만 칸 | 42개 완전히 같음, 4개는 반올림 끝자리만 다름(33칸), 틀린 값 0 |
| 지진 한 건을 고쳐 다시 돌리면 증분은 1행만 `MERGE`, 이력은 옛 판을 닫고 새 판 추가 | 확인 |
| **실제 Databricks 계정에 올려 실행** | **아직 안 함** — 코드와 GitHub Actions 작업만 준비됨 |

로컬 Spark 는 Databricks 가 아닙니다. 로그인, 볼륨 업로드, `read_files`, SQL 웨어하우스의 속도와 한도는 계정에서 돌려 봐야 압니다.

## 왜 Databricks Free Edition 인가 (공식 문서, 2026-12-28 확인)

| | 카드 | 무료 한도 | 끝나면 | 이 웨어하우스에 맞는가 |
|---|---|---|---|---|
| [Databricks Free Edition](https://docs.databricks.com/aws/en/getting-started/free-edition-limitations) | 필요 없음 | 2X-Small SQL 웨어하우스 1개, 하루 사용 한도 | 기간 제한 없음. 한도를 넘으면 그날(심하면 그달) 멈춤. 오래 안 쓰면 삭제될 수 있음. 비상업용 | `MERGE` 가 돼 증분·이력까지 그대로 |
| [BigQuery 샌드박스](https://docs.cloud.google.com/bigquery/docs/sandbox) | 필요 없음 | 저장 10 GiB, 쿼리 월 1 TiB | 표가 60일 뒤 지워짐 | DML 이 막혀 증분·이력 모델이 안 됨 |
| [Snowflake 체험](https://docs.snowflake.com/en/user-guide/admin-trial-account) | 필요 없음 | 체험 크레딧 | 30일 뒤 멈춤 | 되지만 30일 뒤에는 보여 줄 수 없음 |
| [MotherDuck Lite](https://motherduck.com/product/pricing/) | 필요 없음 | 10 GB, 월 10시간 | 기간 제한 표시 없음 | DuckDB 그대로라 옮긴 경험이 거의 안 됨 |
| [AWS 무료 플랜](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html) | 대부분 필요 없음 | 크레딧 100~200달러 | 6개월 또는 크레딧 소진 뒤 계정이 닫힘 | 기간이 끝나면 사라짐 |

[Free Edition 약관](https://www.databricks.com/legal/databricks-community-edition)은 개인·비영리 용도만 허용하고, 올린 자료를 서비스 개선과 AI 학습에 쓸 수 있다고 적습니다. 그래서 이미 공개된 원본 CSV 10개만 올리고, 개인 정보나 비공개 자료는 올리지 않습니다.

## 옮기면서 달라진 것

| DuckDB | Databricks / Spark | 왜 |
|---|---|---|
| CSV 를 그 자리에서 읽는 뷰 | 볼륨에 올려 `raw` 표로 넣고, 형 변환은 staging 에서 | 클라우드에는 저장소 폴더가 없음. 글자 그대로 넣으면 형 변환 실수를 dbt 에서 고칠 수 있음 |
| 한글 열 이름 (`날짜`, `1시`) | `demand_date`, `h01`~`h24` | 도구마다 한글 열 이름 지원이 달라, 넣기 전에 한 번만 바꿈 |
| `columns(* exclude …)` 로 unpivot | 열 24개를 Jinja 반복문으로 적음 | Spark 의 `unpivot` 은 열 이름이 필요 |
| `string_split(x, '\|')` | `split(x, '[\|]')` | Spark 의 `split` 은 정규식이라 `\|` 만 쓰면 글자마다 쪼개짐 |
| 증분 `delete+insert` | Delta `MERGE` | 바뀐 (월, 지역) 묶음만 한 번에 바꿔 넣음 |
| 시간대 없는 `timestamp` | 세션을 UTC 로 고정하고 테스트로 확인 | Spark 의 `timestamp` 는 세션 시간대로 읽힘 |
| `arg_max(시각, 수요)` | `max_by(시각, struct(수요, -시각))` | 하루 최대가 두 시각에 같은 날이 이틀 있어, 이른 시각으로 정해 둠 |

**반올림**: 4월 30일 평균 기온은 16.825℃인데 DuckDB 는 16.82, Spark 는 16.83 으로 적습니다. 딱 반에 걸린 값을 한쪽은 2진수 값으로, 다른 쪽은 10진수 표기로 반올림하기 때문입니다. 이런 칸이 33개였고, 허용 오차로 덮지 않고 따로 세어 보여 줍니다.

## 실행

```bash
cd warehouse/databricks
pip install -r requirements.lock                  # Java 17 이상 필요 (로컬 Spark)
python -m pytest -q pytests/check_cloud.py        # 대조 도구와 올리는 문장
python -m cloud.local --rerun                     # 계정 없이: Spark + Delta 로 만들고 대조, 한 번 더 돌려 증분·이력 확인
python -m cloud.remote                            # Databricks: DATABRICKS_HOST · DATABRICKS_HTTP_PATH · DATABRICKS_TOKEN 필요
```

GitHub Actions `warehouse on databricks` 가 모델을 고칠 때마다 로컬 대조를 돌립니다. 저장소 비밀값에 위 세 이름이 있고 직접 실행을 누를 때만 Databricks 에 올립니다(토큰은 코드·기록·대화 어디에도 적지 않음).
