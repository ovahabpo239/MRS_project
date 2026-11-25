-- A track's genre_top must name a top-level genre, otherwise item_features loses its genre.
select t.track_id, t.genre_top
from {{ ref('dim_track') }} as t
left join {{ ref('dim_genre') }} as g on g.title = t.genre_top and g.is_top_level
where t.genre_top is not null and g.genre_id is null
