select
    artist_id,
    name,
    location,
    latitude,
    longitude,
    year(active_year_begin) as active_year_begin,
    year(active_year_end) as active_year_end,
    members,
    associated_labels,
    website,
    wikipedia_page,
    bio,
    favorites,
    tags,
    date_created
from {{ source('silver_fma', 'artists') }}
