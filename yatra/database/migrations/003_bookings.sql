CREATE TABLE trip_bookings (
 trip_id TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
 item_key TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('Not booked','Considering','Booked','Not required')),
 details TEXT NOT NULL,
 updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(trip_id,item_key)
);
