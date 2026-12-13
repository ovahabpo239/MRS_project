-- Tracks skipped in the app: the negative signal, which ListenBrainz does not have. `position_ms`,
-- when the client sends it, is how far into the track the skip came.
{{ track_events('skip') }}
