-- Implicit feedback for training: how often each user played each MusicBrainz recording.
-- Only listens matched to a recording count.
select
    user_id,
    recording_id,
    count(*) as listen_count,
    count(distinct listen_date) as active_days,
    min(listened_at) as first_listened_at,
    max(listened_at) as last_listened_at
from {{ ref('fact_listen') }}
where recording_id is not null
group by user_id, recording_id
