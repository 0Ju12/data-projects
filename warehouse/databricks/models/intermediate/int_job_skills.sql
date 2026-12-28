-- 공고 × 기술 (다대다). 'Python|SQL|dbt' 같은 목록을 한 줄씩 풉니다
-- Spark 의 split 은 정규식을 받으므로 | 를 [|] 로 적습니다 (그냥 '|' 로 적으면 글자마다 쪼개짐)
select
    j.job_key,
    j.source,
    j.posted_date,
    trim(s.skill) as skill
from {{ ref('stg_jobs') }} j
lateral view explode(split(j.skills, '[|]')) s as skill
where j.skills <> '' and trim(s.skill) <> ''
