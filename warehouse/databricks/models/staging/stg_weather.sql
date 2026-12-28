-- 4개 도시 시간별 기온 (Open-Meteo). 한글 열 이름은 원본을 넣을 때 영문으로 바꿔 둠 (cloud/load_raw.py)
select
    cast(time as timestamp)      as observed_at_kst,
    cast(temp_seoul as double)   as temp_seoul,
    cast(temp_busan as double)   as temp_busan,
    cast(temp_daejeon as double) as temp_daejeon,
    cast(temp_gwangju as double) as temp_gwangju,
    cast(temp_mean as double)    as temp_mean
from {{ source('raw', 'weather') }}
