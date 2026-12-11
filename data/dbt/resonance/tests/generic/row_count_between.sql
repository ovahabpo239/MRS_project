{#-
    Fails when a table's row count leaves [min_rows, max_rows] (max_rows optional): a load that
    silently lost most of its input, or a join that fanned out. The bounds are set from the real
    loads in data/README.md, wide enough for later exports and other ListenBrainz windows.
    Skipped with var `sample` (the Makefile sets it for SOURCE=sample), whose synthetic tables
    hold a handful of rows.
-#}
{% test row_count_between(model, min_rows, max_rows=none) %}
{% if var('sample', false) %}
select 0 as row_count where false
{% else %}
select row_count
from (select count(*) as row_count from {{ model }}) as counted
where row_count < {{ min_rows }}
    {%- if max_rows is not none %} or row_count > {{ max_rows }}{% endif %}
{% endif %}
{% endtest %}
