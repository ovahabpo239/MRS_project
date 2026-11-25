select
    t.track_id,
    t.title,
    t.album_id,
    t.artist_id,
    t.number,
    t.duration_s,
    t.bit_rate,
    t.genre_top,
    t.tags,
    t.language_code,
    t.license,
    l.license_url,
    l.track_url,
    t.listens,
    t.favorites,
    t.interest,
    t.date_created,
    t.date_recorded,
    t.subset,
    t.split,
    t._batch_id
from {{ source('silver_fma', 'tracks') }} as t
left join {{ source('silver_fma', 'track_links') }} as l on l.track_id = t.track_id
