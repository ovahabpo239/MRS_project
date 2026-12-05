-- One row per ListenBrainz listen, with the MusicBrainz recording it is matched to (if any).
-- `recording_id` is NULL when ListenBrainz found no match, or when the MBID is not in the loaded
-- MusicBrainz export (for example a recording merged away since).
select
    l.user_id,
    l.listened_at,
    cast(l.listened_at as date) as listen_date,
    l.recording_msid,
    l.recording_mbid,
    r.recording_id,
    l.recording_name,
    l.artist_name,
    l.release_name,
    l.release_mbid,
    l.submitted_at,
    l._batch_id
from {{ source('silver_listenbrainz', 'listens') }} as l
left join {{ ref('dim_mb_recording') }} as r
    on r.recording_mbid = l.recording_mbid
