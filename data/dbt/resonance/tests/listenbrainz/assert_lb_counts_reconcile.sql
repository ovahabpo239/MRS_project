-- Both aggregates must account for every matched listen, and their counts must be consistent.
with matched as (
    select count(*) as n from {{ ref('fact_listen') }} where recording_id is not null
),
interactions as (
    select sum(listen_count) as n,
        sum(case when active_days > listen_count or active_days < 1 then 1 else 0 end) as bad
    from {{ ref('user_item_interactions') }}
),
popularity as (
    select sum(listen_count) as n,
        sum(case when listener_count > listen_count or listener_count < 1 then 1 else 0 end) as bad
    from {{ ref('item_popularity_daily') }}
)
select m.n as matched, i.n as interactions, p.n as popularity, i.bad as bad_interactions,
    p.bad as bad_popularity
from matched as m cross join interactions as i cross join popularity as p
where coalesce(i.n, 0) != m.n or coalesce(p.n, 0) != m.n or i.bad > 0 or p.bad > 0
