-- 가로로 긴 표(날짜 × 24열)를 세로로 풉니다.
-- "24시" 는 그날 23:00~24:00 구간입니다. 다음 날 0시로 넘기지 않도록 "끝나는 시각"이 아니라 "시작 시각"을 키로 씁니다.
-- DuckDB 는 columns(* exclude …) 로 열을 고르지만 Spark 의 unpivot 은 이름을 적어야 해서, 24개 이름을 반복문으로 만듭니다.
with long as (
    select demand_date, hour_label, demand_mw
    from {{ ref('stg_demand_wide') }}
    unpivot (demand_mw for hour_label in ({% for h in range(1, 25) %}{{ 'h%02d' % h }}{{ ', ' if not loop.last }}{% endfor %}))
)
select
    demand_date,
    cast(substring(hour_label, 2) as integer)                          as hour_ending,
    timestampadd(HOUR, cast(substring(hour_label, 2) as integer) - 1, cast(demand_date as timestamp)) as hour_start_kst,
    demand_mw
from long
