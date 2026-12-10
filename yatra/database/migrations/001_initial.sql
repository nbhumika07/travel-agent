-- Yatra schema, version 1.
-- A trip has one row in `trips` and one row per version in `trip_versions`. A version is
-- never overwritten: every change to a plan adds a new version. The full plan of each
-- version is kept as JSON (what the app reads), and its days, stops, budget lines, stays
-- and restaurants are also stored in their own tables so they can be queried directly.

CREATE TABLE IF NOT EXISTS trips (
  id              TEXT PRIMARY KEY,
  title           TEXT NOT NULL,
  destination     TEXT NOT NULL,
  country         TEXT NOT NULL DEFAULT '',
  image           TEXT,
  start_date      TEXT,
  end_date        TEXT,
  days            INTEGER NOT NULL,
  travellers      INTEGER NOT NULL,
  status          TEXT NOT NULL,
  current_version INTEGER NOT NULL,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trip_versions (
  trip_id     TEXT NOT NULL REFERENCES trips (id) ON DELETE CASCADE,
  version     INTEGER NOT NULL,
  created_at  TEXT NOT NULL,
  instruction TEXT NOT NULL,
  total       INTEGER NOT NULL,
  currency    TEXT NOT NULL,
  plan_json   TEXT NOT NULL,
  PRIMARY KEY (trip_id, version)
);

CREATE TABLE IF NOT EXISTS itinerary_days (
  trip_id   TEXT NOT NULL,
  version   INTEGER NOT NULL,
  day       INTEGER NOT NULL,
  date      TEXT,
  title     TEXT NOT NULL,
  weather   TEXT,
  km        REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (trip_id, version, day),
  FOREIGN KEY (trip_id, version) REFERENCES trip_versions (trip_id, version) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS itinerary_items (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  trip_id      TEXT NOT NULL,
  version      INTEGER NOT NULL,
  day          INTEGER NOT NULL,
  position     INTEGER NOT NULL,
  kind         TEXT NOT NULL,
  start_time   TEXT NOT NULL,
  end_time     TEXT NOT NULL,
  title        TEXT NOT NULL,
  place_id     TEXT,
  category     TEXT,
  lat          REAL,
  lon          REAL,
  duration_min INTEGER NOT NULL,
  travel_min   INTEGER NOT NULL DEFAULT 0,
  travel_km    REAL NOT NULL DEFAULT 0,
  cost         INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY (trip_id, version) REFERENCES trip_versions (trip_id, version) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_items_version ON itinerary_items (trip_id, version, day, position);

CREATE TABLE IF NOT EXISTS budget_items (
  trip_id  TEXT NOT NULL,
  version  INTEGER NOT NULL,
  key      TEXT NOT NULL,
  label    TEXT NOT NULL,
  amount   INTEGER NOT NULL,
  source   TEXT NOT NULL,
  basis    TEXT NOT NULL,
  PRIMARY KEY (trip_id, version, key),
  FOREIGN KEY (trip_id, version) REFERENCES trip_versions (trip_id, version) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS accommodations (
  trip_id     TEXT NOT NULL,
  version     INTEGER NOT NULL,
  osm_id      TEXT NOT NULL,
  name        TEXT NOT NULL,
  type_label  TEXT NOT NULL,
  stars       INTEGER,
  distance_km REAL,
  website     TEXT,
  lat         REAL NOT NULL,
  lon         REAL NOT NULL,
  PRIMARY KEY (trip_id, version, osm_id),
  FOREIGN KEY (trip_id, version) REFERENCES trip_versions (trip_id, version) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS restaurants (
  trip_id     TEXT NOT NULL,
  version     INTEGER NOT NULL,
  day         INTEGER NOT NULL,
  osm_id      TEXT NOT NULL,
  name        TEXT NOT NULL,
  type_label  TEXT NOT NULL,
  cuisine     TEXT,
  vegetarian  TEXT,
  distance_km REAL,
  lat         REAL NOT NULL,
  lon         REAL NOT NULL,
  PRIMARY KEY (trip_id, version, day, osm_id),
  FOREIGN KEY (trip_id, version) REFERENCES trip_versions (trip_id, version) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS favorites (
  name       TEXT PRIMARY KEY,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS preferences (
  id   INTEGER PRIMARY KEY CHECK (id = 1),
  body TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id TEXT NOT NULL,
  role            TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
  content         TEXT NOT NULL,
  extra           TEXT NOT NULL DEFAULT '{}',
  created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_chat_conversation ON chat_messages (conversation_id, id);

CREATE TABLE IF NOT EXISTS app_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
