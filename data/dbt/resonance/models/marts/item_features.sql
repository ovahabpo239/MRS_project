-- One row per track: the item side of the recommender's training data (spec 7.1, item_features).
-- Audio features exist for a subset of the tracks only; `has_audio_features` says which.
select
    t.track_id,
    t.artist_id,
    t.album_id,
    g.genre_id as genre_top_id,
    t.duration_s,
    t.listens,
    t.favorites,
    t.interest,
    percent_rank() over (order by t.listens) as listens_pct,
    coalesce(size(t.tags), 0) as n_tags,
    year(t.date_created) as year_created,
    t.language_code,
    t.license,
    a.track_id is not null as has_audio_features,
    a.acousticness,
    a.danceability,
    a.energy,
    a.instrumentalness,
    a.liveness,
    a.speechiness,
    a.tempo,
    a.valence,
    t.split
from {{ ref('dim_track') }} as t
left join {{ ref('dim_genre') }} as g on g.title = t.genre_top and g.is_top_level
left join {{ source('silver_fma', 'track_audio_features') }} as a on a.track_id = t.track_id
