select
    genre_id,
    title,
    nullif(parent_id, 0) as parent_id,
    top_level_id,
    genre_id = top_level_id as is_top_level,
    n_tracks
from {{ source('silver_fma', 'genres') }}
