-- Yatra schema, version 2.
-- Background jobs and their progress events are stored, so progress survives a dropped
-- connection or a server restart. Trips can be shared read-only with a secret link.
-- Image details from Wikipedia are cached so pages don't ask for them again and again.

CREATE TABLE IF NOT EXISTS jobs (
  id               TEXT PRIMARY KEY,
  kind             TEXT NOT NULL,
  status           TEXT NOT NULL,          -- queued | running | revising | waiting_input | completed | failed | cancelled
  trip_id          TEXT,
  payload          TEXT NOT NULL DEFAULT '{}',   -- what was asked, so a failed job can be retried
  result           TEXT,
  error            TEXT,
  cancel_requested INTEGER NOT NULL DEFAULT 0,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs (status);

CREATE TABLE IF NOT EXISTS job_events (
  job_id TEXT NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
  seq    INTEGER NOT NULL,
  type   TEXT NOT NULL,
  body   TEXT NOT NULL,
  PRIMARY KEY (job_id, seq)
);

ALTER TABLE trips ADD COLUMN share_token TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS ix_trips_share_token ON trips (share_token);

CREATE TABLE IF NOT EXISTS image_cache (
  title      TEXT PRIMARY KEY,
  body       TEXT NOT NULL,
  fetched_at TEXT NOT NULL
);
