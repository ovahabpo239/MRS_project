{#
  A matching key for artist names and track titles, the same on both sides of a crosswalk:
  lowercase, a trailing "feat. ..." / "ft. ..." / "featuring ..." clause dropped (with an
  opening bracket before it), then everything but letters and digits removed.
  "Song Title (feat. Someone)" and "song title" both become "songtitle". NULL when nothing is
  left, so such names never match each other. Accents are kept: Spark has no unaccent.
#}
{% macro normalize_name(expr) -%}
nullif(
    regexp_replace(
        regexp_replace(lower(trim({{ expr }})), '\\s*[\\(\\[]?\\b(feat|ft|featuring)\\b\\.?.*$', ''),
        '[^\\p{L}\\p{N}]+', ''
    ),
    ''
)
{%- endmacro %}
