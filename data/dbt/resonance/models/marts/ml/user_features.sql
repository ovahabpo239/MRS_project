-- Per-user features, computed from the training window only (listens before
-- split_boundaries.train_end), so a feature never sees a validation or test listen.
-- Users with no listen in train have no row: they are the cold users of training_examples.
-- top_genre_id: the genre with the most of the user's listens, where a recording's genre is the
-- top-voted genre of its first credited artist (recording-level genre votes are too sparse, see
-- the README). top_genre_share is its share among the user's listens that have such a genre.
with bounds as (
    select train_end from {{ ref('split_boundaries') }}
),

listens as (
    select f.user_id, f.recording_id, f.listened_at, f.listen_date
    from {{ ref('fact_listen') }} as f
    cross join bounds as b
    where f.listened_at < b.train_end
),

activity as (
    select
        user_id,
        count(*) as n_listens,
        count(recording_id) as n_matched_listens,
        count(distinct recording_id) as n_distinct_recordings,
        count(distinct listen_date) as active_days,
        min(listened_at) as first_listened_at,
        max(listened_at) as last_listened_at
    from listens
    group by user_id
),

credit_listens as (
    select l.user_id, r.artist_credit_id, count(*) as n
    from listens as l
    inner join {{ ref('dim_mb_recording') }} as r on r.recording_id = l.recording_id
    group by l.user_id, r.artist_credit_id
),

credits as (
    select user_id, count(*) as n_distinct_artist_credits
    from credit_listens
    group by user_id
),

artist_top_genre as (
    select entity_id as artist_id, genre_id
    from (
        select
            entity_id,
            genre_id,
            row_number() over (partition by entity_id order by votes desc, genre_id) as rn
        from {{ ref('bridge_mb_genre') }}
        where entity_type = 'artist'
    ) as ranked
    where rn = 1
),

credit_genre as (
    select c.artist_credit_id, g.genre_id
    from {{ ref('bridge_mb_artist_credit') }} as c
    inner join artist_top_genre as g on g.artist_id = c.artist_id
    where c.position = 0
),

user_genre as (
    select
        cl.user_id,
        cg.genre_id,
        sum(cl.n) as n,
        sum(sum(cl.n)) over (partition by cl.user_id) as n_with_genre,
        row_number() over (partition by cl.user_id order by sum(cl.n) desc, cg.genre_id) as rn
    from credit_listens as cl
    inner join credit_genre as cg on cg.artist_credit_id = cl.artist_credit_id
    group by cl.user_id, cg.genre_id
)

select
    a.user_id,
    a.n_listens,
    a.n_matched_listens,
    a.n_distinct_recordings,
    coalesce(c.n_distinct_artist_credits, 0) as n_distinct_artist_credits,
    a.active_days,
    a.n_listens / a.active_days as listens_per_active_day,
    a.first_listened_at,
    a.last_listened_at,
    (unix_timestamp(b.train_end) - unix_timestamp(a.last_listened_at)) / 86400.0
        as days_since_last_listen,
    case
        when percent_rank() over (order by a.n_listens) < 0.5 then 'light'
        when percent_rank() over (order by a.n_listens) < 0.9 then 'medium'
        else 'heavy'
    end as activity_level,
    g.genre_id as top_genre_id,
    g.n / g.n_with_genre as top_genre_share
from activity as a
cross join bounds as b
left join credits as c on c.user_id = a.user_id
left join user_genre as g on g.user_id = a.user_id and g.rn = 1
