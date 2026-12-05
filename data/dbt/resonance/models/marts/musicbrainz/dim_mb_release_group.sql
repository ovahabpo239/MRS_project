-- One row per release group (an album, single or EP across all its editions).
-- MusicBrainz dates can be partial, so the first release date stays split into year, month, day.
select
    release_group_id,
    release_group_mbid,
    name,
    artist_credit_id,
    artist_credit_name,
    primary_type,
    secondary_types,
    first_release_year,
    first_release_month,
    first_release_day,
    coalesce(release_count, 0) as release_count,
    rating,
    rating_count,
    comment as disambiguation,
    last_updated
from {{ source('silver_musicbrainz', 'release_groups') }}
