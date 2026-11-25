-- Every bridge_mb_genre row must point to an existing artist, recording or release group
-- (entity_id is polymorphic, so the generic relationships test cannot check it).
select b.entity_type, b.entity_id
from {{ ref('bridge_mb_genre') }} as b
left join {{ ref('dim_mb_artist') }} as a
    on b.entity_type = 'artist' and a.artist_id = b.entity_id
left join {{ ref('dim_mb_recording') }} as r
    on b.entity_type = 'recording' and r.recording_id = b.entity_id
left join {{ ref('dim_mb_release_group') }} as rg
    on b.entity_type = 'release_group' and rg.release_group_id = b.entity_id
where a.artist_id is null and r.recording_id is null and rg.release_group_id is null
