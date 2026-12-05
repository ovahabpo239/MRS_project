-- FMA track -> MusicBrainz recording: the link between the playable catalog (FMA audio and
-- features) and the listening history (ListenBrainz listens, keyed on MusicBrainz recordings).
-- Matched on the normalized artist and title (macro normalize_name); among several recordings
-- with the same key the one closest in duration wins, then the most rated one.
-- Only matched tracks have a row. Use match_score to choose how strict a consumer is.
with fma as (
    select
        t.track_id,
        t.duration_s,
        {{ normalize_name('a.name') }} as artist_key,
        {{ normalize_name('t.title') }} as title_key
    from {{ ref('dim_track') }} as t
    inner join {{ ref('dim_artist') }} as a on a.artist_id = t.artist_id
),

mb as (
    select
        recording_id,
        duration_s,
        rating_count,
        {{ normalize_name('artist_credit_name') }} as artist_key,
        {{ normalize_name('name') }} as title_key
    from {{ ref('dim_mb_recording') }}
    where not is_video
),

candidates as (
    select
        f.track_id,
        m.recording_id,
        abs(f.duration_s - m.duration_s) as duration_diff_s,
        m.rating_count
    from fma as f
    inner join mb as m
        on m.artist_key = f.artist_key and m.title_key = f.title_key
),

ranked as (
    select
        *,
        count(*) over (partition by track_id) as n_candidates,
        row_number() over (
            partition by track_id
            order by duration_diff_s asc nulls last, rating_count desc nulls last, recording_id
        ) as rn
    from candidates
)

select
    track_id,
    recording_id,
    duration_diff_s,
    n_candidates,
    case
        when duration_diff_s <= 5 then 'artist_title_duration'
        when duration_diff_s is null then 'artist_title'
        else 'artist_title_duration_mismatch'
    end as match_method,
    case
        when duration_diff_s <= 5 then 1.0
        when duration_diff_s is null then 0.7
        else 0.4
    end as match_score
from ranked
where rn = 1
