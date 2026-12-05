-- One row per MusicBrainz artist. `disambiguation` is MusicBrainz's comment, e.g. "UK band".
select
    artist_id,
    artist_mbid,
    name,
    sort_name,
    type,
    gender,
    begin_year,
    end_year,
    coalesce(ended, false) as ended,
    comment as disambiguation,
    rating,
    rating_count,
    last_updated
from {{ source('silver_musicbrainz', 'artists') }}
