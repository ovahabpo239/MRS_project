select
    album_id,
    title,
    type,
    n_tracks,
    listens,
    favorites,
    date_created,
    date_released,
    engineer,
    producer,
    information,
    tags
from {{ source('silver_fma', 'albums') }}
