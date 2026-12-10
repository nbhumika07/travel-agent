Source: responses captured 2026-12-08 from the live APIs via the browser on the user's computer; long image URLs kept, irrelevant fields kept as returned.

wiki_search.json: Wikipedia search results captured 2026-12-09 (titles, descriptions, coordinates).
overpass_jaipur.json: OpenStreetMap hotels and places to eat around Jaipur's old city, captured 2026-12-09.
nominatim_jaipur.json: Nominatim search answers (hotel, hostel, restaurant, cafe) around central Jaipur, captured 2026-12-09.

Added 2026-12-10 (recorded live through a browser, trimmed to the fields Yatra reads):
- nominatim_jaipur_attractions.json: Nominatim q=attraction, bounded box around Jaipur centre.
- osrm_jaipur_3stops.json: OSRM demo server, driving route Hawa Mahal -> Jantar Mantar -> Nahargarh Fort
  (geometry thinned to about 40 points).
- wiki_intros_jaipur.json: Wikipedia prop=description|extracts (intro, 3 sentences) for the 17 Jaipur
  attractions the geographic search finds.
- nominatim_jaipur_search.json: Nominatim free-text searches around Jaipur ("viewpoint", "park", "museum",
  "market", "chocolate", "Laxmi Mishthan Bhandar"), recorded 2026-12-10, trimmed to the fields Yatra reads.
- nominatim_places.json: OpenStreetMap Nominatim place searches (layer=address) used by the destination
  resolver: Bilaspur, Aurangabad, Hamirpur, Kasol, Coorg, Himachal Pradesh, Mussoorie, Manali and
  Aurangabad with a state, and one name with no match. Recorded 2026-12-10.
