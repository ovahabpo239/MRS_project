-- Plays and distinct listeners per recording and day (UTC, by when the listen happened).
-- Days before the first loaded dump only hold listens imported later, so they undercount.
select
    listen_date,
    recording_id,
    count(*) as listen_count,
    count(distinct user_id) as listener_count
from {{ ref('fact_listen') }}
where recording_id is not null
group by listen_date, recording_id
