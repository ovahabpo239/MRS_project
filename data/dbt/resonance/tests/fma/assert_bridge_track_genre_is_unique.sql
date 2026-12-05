-- One row per (track, genre); dbt has no built-in multi-column unique test without dbt_utils.
select track_id, genre_id, count(*) as n
from {{ ref('bridge_track_genre') }}
group by track_id, genre_id
having count(*) > 1
