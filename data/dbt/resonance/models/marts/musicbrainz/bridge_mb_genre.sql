-- Genre votes per entity: one row per (entity_type, entity_id, genre_id) with net votes > 0.
-- Free-form tags that are not official genres ("seen live") are left out.
with votes as (
    select 'artist' as entity_type, artist_id as entity_id, tag_id, count as votes
    from {{ source('silver_musicbrainz', 'artist_tags') }}
    union all
    select 'recording', recording_id, tag_id, count
    from {{ source('silver_musicbrainz', 'recording_tags') }}
    union all
    select 'release_group', release_group_id, tag_id, count
    from {{ source('silver_musicbrainz', 'release_group_tags') }}
)

select
    v.entity_type,
    v.entity_id,
    g.genre_id,
    v.votes
from votes as v
inner join {{ ref('dim_mb_genre') }} as g on g.tag_id = v.tag_id
where v.votes > 0
