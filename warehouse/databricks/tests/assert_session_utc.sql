-- Spark 의 timestamp 는 세션 시간대로 읽힙니다. UTC 가 아니면 '2025-01-01T00:00' 이 다른 시각이 되므로 먼저 확인합니다
select current_timezone() as tz where current_timezone() not in ('UTC', 'Etc/UTC')
