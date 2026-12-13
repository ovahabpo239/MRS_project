{#
  One row per event of one type, the body of events_play, events_skip and events_like. Clients that
  only test the pipeline (var test_client_apps in dbt_project.yml) are left out: their events would
  count as listening. Simulated users are not among them; `client_app` tells them apart.

  `fma_track_id` joins dim_track (and, through bridge_fma_mb_recording, MusicBrainz). It is NULL
  when the track is not in the loaded catalog: ingest takes any track id.
#}
{% macro track_events(event_type) -%}
with events as (
    select
        *,
        try_cast(regexp_extract(track_id, '^fma:([0-9]+)$', 1) as int) as fma_id
    from {{ source('silver_events', 'events') }}
    where event_type = '{{ event_type }}'
        and client_app not in ('{{ var("test_client_apps") | join("', '") }}')
)

select
    e.event_id,
    e.user_id,
    e.track_id,
    t.track_id as fma_track_id,
    e.position_ms,
    e.event_at,
    e.event_date,
    e.ingested_at,
    e.client_app,
    e.client_version
from events as e
left join {{ ref('dim_track') }} as t on t.track_id = e.fma_id
{%- endmacro %}
