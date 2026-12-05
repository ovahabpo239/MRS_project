-- Composite keys of the ListenBrainz marts (no dbt_utils, so no multi-column unique test).
select 'fact_listen' as model,
    concat(cast(user_id as string), ':', cast(listened_at as string)) as k1,
    recording_msid as k2, count(*) as n
from {{ ref('fact_listen') }}
group by user_id, listened_at, recording_msid
having count(*) > 1
union all
select 'user_item_interactions', cast(user_id as string), cast(recording_id as string), count(*)
from {{ ref('user_item_interactions') }}
group by user_id, recording_id
having count(*) > 1
union all
select 'item_popularity_daily', cast(listen_date as string), cast(recording_id as string), count(*)
from {{ ref('item_popularity_daily') }}
group by listen_date, recording_id
having count(*) > 1
