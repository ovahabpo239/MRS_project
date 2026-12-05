-- The spec's automated leakage check (7.2). Returns a row for every violation:
--   the cutoffs are out of order;
--   a training_examples row has a listen outside its split's window;
--   a (split, user, recording) pair appears twice;
--   user_features saw a listen from on or after train_end.
with b as (
    select data_start, live_start, train_end, valid_end, data_end
    from {{ ref('split_boundaries') }}
)

select 'cutoffs out of order' as problem, cast(null as string) as k
from b
where not (
    b.data_start < b.train_end and b.live_start < b.train_end and b.train_end <= b.valid_end
    and b.valid_end <= b.data_end
)

union all

select concat('listen outside the ', t.split, ' window'), concat(t.user_id, ':', t.recording_id)
from {{ ref('training_examples') }} as t
cross join b
where (t.split = 'train' and t.last_listened_at >= b.train_end)
    or (t.split = 'valid' and (t.first_listened_at < b.train_end or t.last_listened_at >= b.valid_end))
    or (t.split = 'test' and t.first_listened_at < b.valid_end)

union all

select concat('duplicate ', split, ' pair'), concat(user_id, ':', recording_id)
from {{ ref('training_examples') }}
group by split, user_id, recording_id
having count(*) > 1

union all

select 'user_features saw a listen after train_end', cast(u.user_id as string)
from {{ ref('user_features') }} as u
cross join b
where u.last_listened_at >= b.train_end
