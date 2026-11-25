-- The official MusicBrainz genres, with the id of the tag that carries each genre's votes.
select
    g.genre_id,
    g.genre_mbid,
    g.name,
    g.comment as disambiguation,
    t.tag_id
from {{ source('silver_musicbrainz', 'genres') }} as g
left join {{ source('silver_musicbrainz', 'tags') }} as t on t.name = g.name
