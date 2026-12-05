-- Composite keys of the MusicBrainz bridges (no dbt_utils, so no multi-column unique test).
select 'bridge_mb_artist_credit' as model, cast(artist_credit_id as string) as k1,
    cast(position as string) as k2, count(*) as n
from {{ ref('bridge_mb_artist_credit') }}
group by artist_credit_id, position
having count(*) > 1
union all
select 'bridge_mb_genre', concat(entity_type, ':', entity_id), cast(genre_id as string), count(*)
from {{ ref('bridge_mb_genre') }}
group by entity_type, entity_id, genre_id
having count(*) > 1
