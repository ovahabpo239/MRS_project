{#-
    VACUUM every silver and gold table: deletes the data files that no table version of the last
    retain_hours references. Every silver build and every dbt table build rewrites the whole table
    and leaves the previous files behind. 168 h is Delta's default and keeps a week of time
    travel; the daily Airflow run keeps 24 h, since each ListenBrainz build leaves 21 GB behind.
    Bronze is append-only and is not vacuumed. dry_run lists the files instead of deleting them.
    `make -f ops.mk data-vacuum` (RETAIN_HOURS=<n>, DRY_RUN=1).
-#}
{% macro vacuum_lake(retain_hours=168, dry_run=false) %}
    {% if retain_hours | int < 168 %}
        {#- Delta refuses a shorter window unless told to. Safe here: one job runs at a time, so
            no reader or writer still needs files more than retain_hours old. -#}
        {% do run_query('set spark.databricks.delta.retentionDurationCheck.enabled = false') %}
    {% endif %}
    {% set wanted = ['silver_fma', 'silver_musicbrainz', 'silver_listenbrainz', 'silver_events', target.schema] %}
    {% set ns = namespace(files=0) %}
    {% for db in run_query('show databases').columns[0].values() if db in wanted %}
        {% for table in run_query('show tables in ' ~ db).columns['tableName'].values() %}
            {% set sql = 'vacuum ' ~ db ~ '.' ~ table ~ ' retain ' ~ retain_hours ~ ' hours' %}
            {% if dry_run %}
                {% set n = run_query(sql ~ ' dry run') | length %}
                {% set ns.files = ns.files + n %}
                {% do log(db ~ '.' ~ table ~ ': ' ~ n ~ ' files would be deleted', info=true) %}
            {% else %}
                {% do log('vacuum ' ~ db ~ '.' ~ table, info=true) %}
                {% do run_query(sql) %}
            {% endif %}
        {% endfor %}
    {% endfor %}
    {% if dry_run %}
        {% do log('dry run: ' ~ ns.files ~ ' files in all', info=true) %}
    {% endif %}
{% endmacro %}
