-- Positive implicit feedback per split: one row per (split, user_id, recording_id), counting the
-- matched listens of that user and recording inside that split's time window
-- (split_boundaries). Negatives are sampled by the training code, not stored here.
-- Slicing flags for evaluation (spec 7.2: by user activity and by new versus old tracks):
--   is_cold_user  the user has no listen in train
--   is_cold_item  the recording has no listen in train
--   seen_in_train the user already played this recording in train (a re-listen)
-- All three are false on train rows by construction.
-- live_listen_count: the listens played inside the dump window (split_boundaries.live_start on);
-- the rest of listen_count is imported history, which training may drop or down-weight.
with bounds as (
    select live_start, train_end, valid_end from {{ ref('split_boundaries') }}
),

listens as (
    select
        f.user_id,
        f.recording_id,
        f.listened_at,
        f.listen_date,
        f.listened_at >= b.live_start as is_live,
        case
            when f.listened_at < b.train_end then 'train'
            when f.listened_at < b.valid_end then 'valid'
            else 'test'
        end as split
    from {{ ref('fact_listen') }} as f
    cross join bounds as b
    where f.recording_id is not null
),

pairs as (
    select
        split,
        user_id,
        recording_id,
        count(*) as listen_count,
        count_if(is_live) as live_listen_count,
        count(distinct listen_date) as active_days,
        min(listened_at) as first_listened_at,
        max(listened_at) as last_listened_at
    from listens
    group by split, user_id, recording_id
),

train_pairs as (
    select user_id, recording_id from pairs where split = 'train'
),

train_users as (
    select distinct user_id from train_pairs
),

train_items as (
    select distinct recording_id from train_pairs
)

select
    p.split,
    p.user_id,
    p.recording_id,
    p.listen_count,
    p.live_listen_count,
    p.active_days,
    p.first_listened_at,
    p.last_listened_at,
    tu.user_id is null as is_cold_user,
    ti.recording_id is null as is_cold_item,
    p.split != 'train' and tp.user_id is not null as seen_in_train
from pairs as p
left join train_users as tu on tu.user_id = p.user_id
left join train_items as ti on ti.recording_id = p.recording_id
left join train_pairs as tp on tp.user_id = p.user_id and tp.recording_id = p.recording_id
