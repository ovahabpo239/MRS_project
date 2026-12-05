-- The global time cutoffs of the train / validation / test split (spec 7.2: time-based splits,
-- so no model trains on listens from after the moment it is evaluated on). One row.
--   train: listened_at <  train_end
--   valid: train_end <= listened_at < valid_end
--   test:  listened_at >= valid_end
-- The cutoffs are percentiles of the *live* listens only: those played in the window the loaded
-- dumps cover (from a day before the first submission, for clients that send in batches). The
-- dumps also carry listening history that users imported that week, back to 2005: 93% of
-- matched listens. Percentiles over all listens put the cutoffs a year back and every live
-- listen into test. Imported history is older than train_end, so it all lands in train.
-- By default the last 20% of live listens are held out, half for validation and half for test.
-- Pin the cutoffs for a reproducible training set with
--   dbt build --vars '{train_end: "2026-11-24 00:00:00", valid_end: "2026-11-26 00:00:00"}'
with live as (
    select min(submitted_at) - interval 1 day as live_start
    from {{ ref('fact_listen') }}
),

stats as (
    select
        min(f.listened_at) as data_start,
        max(f.listened_at) as data_end,
        percentile_approx(
            case when f.listened_at >= l.live_start then unix_timestamp(f.listened_at) end,
            array(0.8, 0.9),
            10000
        ) as cut
    from {{ ref('fact_listen') }} as f
    cross join live as l
    where f.recording_id is not null
)

select
    data_start,
    (select live_start from live) as live_start,
    {% if var('train_end', none) -%}
    cast('{{ var("train_end") }}' as timestamp) as train_end,
    {%- else -%}
    timestamp_seconds(cut[0]) as train_end,
    {%- endif %}
    {% if var('valid_end', none) -%}
    cast('{{ var("valid_end") }}' as timestamp) as valid_end,
    {%- else -%}
    timestamp_seconds(cut[1]) as valid_end,
    {%- endif %}
    data_end
from stats
