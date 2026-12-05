-- One row per MusicBrainz recording: the catalog item that ListenBrainz listens point to.
select
    recording_id,
    recording_mbid,
    name,
    artist_credit_id,
    artist_credit_name,
    length_ms / 1000.0 as duration_s,
    coalesce(video, false) as is_video,
    comment as disambiguation,
    rating,
    rating_count,
    last_updated
from {{ source('silver_musicbrainz', 'recordings') }}
