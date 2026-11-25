-- The artists behind an artist credit, in credit order. Joins recordings and release groups
-- (by artist_credit_id) to their artists, e.g. "Ana Singer feat. Quiet Machines" -> 2 artists.
select
    artist_credit_id,
    position,
    artist_id,
    credited_name,
    join_phrase
from {{ source('silver_musicbrainz', 'artist_credits') }}
