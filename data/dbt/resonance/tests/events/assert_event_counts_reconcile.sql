-- Every play, skip and like in silver is in its gold table once, except those of test clients,
-- which must be in none.
with gold as (
    select 'play' as event_type, client_app from {{ ref('events_play') }}
    union all
    select 'skip', client_app from {{ ref('events_skip') }}
    union all
    select 'like', client_app from {{ ref('events_like') }}
),
gold_counts as (
    select event_type, client_app, count(*) as n from gold group by event_type, client_app
),
silver_counts as (
    select
        event_type,
        client_app,
        client_app in ('{{ var("test_client_apps") | join("', '") }}') as is_test,
        count(*) as n
    from {{ source('silver_events', 'events') }}
    where event_type in ('play', 'skip', 'like')
    group by event_type, client_app
)
select
    coalesce(s.event_type, g.event_type) as event_type,
    coalesce(s.client_app, g.client_app) as client_app,
    s.n as silver,
    g.n as gold
from silver_counts as s
full outer join gold_counts as g
    on g.event_type = s.event_type and g.client_app = s.client_app
where coalesce(g.n, 0) != case when s.is_test then 0 else coalesce(s.n, 0) end
