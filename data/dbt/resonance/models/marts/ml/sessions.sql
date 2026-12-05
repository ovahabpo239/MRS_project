-- Listening sessions: a user's consecutive listens with no gap longer than
-- var('session_gap_minutes') (default 30) between the starts of two listens. One row per
-- session. Built from every listen, matched to a recording or not, because unmatched listens
-- still show that the user was listening. session_seq numbers a user's sessions from 1.
with gaps as (
    select
        user_id,
        listened_at,
        recording_id,
        case
            when lag(listened_at) over w is null then 1
            when unix_timestamp(listened_at) - unix_timestamp(lag(listened_at) over w)
                > {{ var('session_gap_minutes', 30) }} * 60 then 1
            else 0
        end as starts_session
    from {{ ref('fact_listen') }}
    window w as (partition by user_id order by listened_at)
),

numbered as (
    select
        *,
        sum(starts_session) over (
            partition by user_id order by listened_at
            rows between unbounded preceding and current row
        ) as session_seq
    from gaps
)

select
    concat(cast(user_id as string), '-', cast(session_seq as string)) as session_id,
    user_id,
    session_seq,
    min(listened_at) as session_start,
    max(listened_at) as session_end,
    unix_timestamp(max(listened_at)) - unix_timestamp(min(listened_at)) as span_s,
    count(*) as n_listens,
    count(recording_id) as n_matched_listens,
    count(distinct recording_id) as n_distinct_recordings
from numbered
group by user_id, session_seq
