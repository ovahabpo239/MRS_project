-- Every genre of a track, including the ancestors of the genres it was tagged with.
select
    track_id,
    genre_id,
    is_direct
from {{ source('silver_fma', 'track_genres') }}
