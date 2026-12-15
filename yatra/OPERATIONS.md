# Running Yatra locally

From the repository's inner yatra directory, use the existing Python 3.12 virtual environment.

```powershell
.\.venv\Scripts\python.exe app.py
```

Open http://127.0.0.1:5000. For a fresh virtual environment, install requirements.txt. Keep .env private. The default server runs jobs in a local executor with SQLite status and event storage. Use the separate worker below for restartable queuing.

## Dedicated worker

Set YATRA_EXTERNAL_WORKER=1 in .env before starting the server. From the same folder run the following in a second terminal.

```powershell
.\.venv\Scripts\python.exe worker.py
```

Use one consumer per persistent SQLite file. Both processes must use the same DATABASE_PATH and mode. Start the worker before sending plans. The API writes jobs, input and events to SQLite. The worker takes the oldest queued job under a short transaction. Polling and SSE read progress. On worker restart, unclaimed jobs survive. Interrupted work is marked failed for explicit retry because replaying a partially completed save could create another version. Check My Trips before retrying. Stop both processes before changing modes. The embedded mode also marks unclaimed jobs interrupted on restart.

## Data and secrets

- GROQ_API_KEY and GROQ_MODEL enable model-based interpretation and tool calling. LLM_MODEL is accepted as a fallback. DISABLE_LLM=1 selects rules. HTTP_TIMEOUT_SECONDS and LLM_TIMEOUT_SECONDS control timeouts.
- The optional GOOGLE_MAPS_BROWSER_KEY is a public, browser-only identifier. Restrict it to the intended HTTP referrers and APIs in Google Cloud. Never use a private or unrestricted key. Enable Maps JavaScript API, Places API (New) and Routes API. Set billing limits and quotas. Search results and Google route previews live in the browser. Google results are separate from saved OpenStreetMap suggestions. Do not rely on live booking or price data.
- Without a Maps key the trip map uses bundled Leaflet and OpenStreetMap tiles. Road geometry uses OSRM. Dashed fallback lines are straight-line estimates. The destination detail map uses Leaflet. Wikipedia, OpenStreetMap, Open-Meteo and OSRM require network access. Configure an identifying HTTP_USER_AGENT for deployment.
- This is a local, single-user application. Keep it on loopback. Sharing is link-based and opening the local URL requires access to the server. There is no per-user account isolation. The process-local POST limiter allows 30 requests per address per minute. It is not a production gateway.

## Data flow and audit

Flask blueprints validate inputs and dispatch work via routes/common.py. The LangGraph in agents/orchestrator.py runs Travel Planner, Destination Researcher, Budget Analyst, Itinerary Architect and Recommendation Agent, with up to two budget revisions. The application stores a JSON snapshot and searchable day, item and cost rows in one transaction. Existing PDF, sharing, version comparison, progress and destination favourites remain in place.

The audit found that generic chat did not consistently distinguish saved versions, historical plans lacked a restore action, day-specific edits could rebuild the full trip, mapping lacked day controls, and the original job runner could not resume queued work. services/edits.py implements a version-checked edit endpoint and cost preview. agents/conversation.py handles proposal state in chat message metadata. A confirmed change must still match the current version. Explicit full replans can replace manual arrangements. A day edit rebuilds that day's meal suggestions and times. Accommodation changes refresh all days. Hotel changes are suggestions and do not change the assumed trip tier automatically.

Use Edit plan to select a visit, a target day and position. Use Explore more to select a researched activity. Choose Save or unsave optional sight to change the shortlist. To restore an old version, use Versions and Restore. The older snapshots remain. Use Budget to try a different party size and travel tier without saving a change.

## Controlled reset on 13 December 2026

The user approved all 34 local trips, including two revised trips. cleanup_dev.py is a manual one-shot script for these 34 IDs only. It never runs at application startup. With the server stopped, running without arguments reports eligible IDs by count. The --apply option requires the original 34 IDs and 36 total versions and refuses an existing backup. It uses SQLite's backup API and verifies integrity and trip versions before deleting those trips with foreign key cascades. It does not clear preferences, chats, favourites or job history. Rerunning after cleanup selects zero records. Do not expand the ID list to implement automatic cleanup.

The backup is instance/before-reset-20261213.sqlite and contains private data. Keep it out of source control. To inspect it without overwriting current trips, copy it to a separate path and launch a separate stopped-server session using DATABASE_PATH pointing at that copy, with LEGACY_DATABASE_PATH empty. Never replace a database with new trips with the old backup.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

For the optional browser suite install Playwright in the test environment and configure CHROME_PATH to an installed Chrome executable. Run with YATRA_EXTERNAL_WORKER=0 and the Google browser key unset to exercise Leaflet. The tests use recorded travel responses and temporary databases. The live service checks are separate. The Google rendering and ranking path requires separate validation with a restricted browser key.

## Booking dashboard

Restart Flask to apply 003_bookings.sql. The latest private trip view loads GET /api/trips/<id>/bookings. POST to the same endpoint saves a choice or removes it with remove=true. The rows belong to the trip across revisions and cascade on deletion. Recorded totals include only manually booked group costs. Check saved alternatives after replanning. References are plain text in local SQLite. Keep this server local and avoid entering payment details.

YATRA_PROVIDER_LINKS optionally maps exact OSM IDs (osm:n followed by node number, osm:w for ways, osm:r for relations) to public HTTPS reservation URLs in a JSON object. Supply only links checked against the property or authorized partner. Restart and regenerate local suggestions after changes. Explicit OSM reservation links are the fallback. The listed website, map, Booking.com and Google searches are separate actions. Search results may differ and guests are treated as adults. IRCTC and redBus open provider portals for India. Agency lookup uses a bounded Nominatim query on demand. Empty data does not imply no agencies exist.

No partner contract, payment, inventory, live quote or confirmed reservation API is included. For a contracted provider, resolve its property IDs to exact public links on the server before populating the mapping. Never include a secret or signed customer URL. The existing optional Google browser integration is separate and does not supply inventory.

## Interactive maps and provider quotes

Restart Flask after changing .env. GOOGLE_MAPS_BROWSER_KEY enables Google Maps on trip and destination pages. Restrict that public key by referrer and enable Maps JavaScript API, Places API (New), Geocoding API and Routes API. GOOGLE_MAPS_API_KEY is optional and server-only. Restrict it to Routes API and the deployment IP. Set daily quotas separately for routes, matrix elements, Places, geocoding, and map loads. Set billing alerts before enabling the keys. No cloud settings are changed by Yatra. Keep the app local unless authenticated access and per-user limits are added.

The server uses the route matrix during planning for at most six sight legs per day (up to 36 billable elements per attempt). Day maps include located meals, the proposed stay and visits. The last day assumes no hotel return. Map mode changes preview travel only. Select Getting around in the planner for schedule allowances. Public transport legs are independent estimates without a coordinated timetable. No live traffic claim is made. Google Place details stay in the current browser view. The app does not save Google search results. Leaflet uses OSRM for driving. Dashed lines show visit order only. Both tile providers require internet.

YATRA_OFFERS_FILE can point to a private JSON array exported from an authorized inventory source. Each record follows services/stay_offers.py Offer. Use the exact property page, partner property ID, matching OSM ID, name and location, total including taxes for the complete stay and party, terms, and UTC timestamps. The importer checks dates, currency, party size, availability, expiration, name and proximity within 100 metres. It relies on the supplied mapping and quote accuracy. It does not authenticate agencies, scrape websites or check out. Refresh the page for new quotes. Search results are not quotes. Ask the assistant for hotel offers on saved trips.

Run node tests/map_logic.cjs for deterministic controller tests. Run .\.venv\Scripts\python.exe -m pytest tests/test_maps.py -q for API and quote tests. Set YATRA_CHROME_TESTS=1 for the optional headless desktop and narrow-width smoke tests on a Chrome-capable host.
