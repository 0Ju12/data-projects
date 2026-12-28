-- 전력거래소 시간별 수요 원본: 하루 한 줄, h01~h24 = 1시~24시 (그 시각에 "끝나는" 한 시간의 평균 MW)
select
    cast(demand_date as date) as demand_date
    {%- for h in range(1, 25) %},
    cast({{ 'h%02d' % h }} as integer) as {{ 'h%02d' % h }}
    {%- endfor %}
from {{ source('raw', 'demand') }}
