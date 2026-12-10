/* Leaflet maps on OpenStreetMap tiles: the trip map and the destination map. */
"use strict";

window.YatraMap = (() => {
  const { escapeHtml } = window.Yatra;
  const DAY_COLOURS = ["#285B4B", "#D9A45B", "#183D35", "#8A5F22", "#5E8C78", "#85877F", "#242824"];
  let current = null;

  function baseMap(element, centre) {
    const map = L.map(element, { scrollWheelZoom: false }).setView(centre, 12);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }).addTo(map);
    // Scroll-zoom only after the map is clicked, so the page scrolls normally past it.
    map.on("click", () => map.scrollWheelZoom.enable());
    map.on("mouseout", () => map.scrollWheelZoom.disable());
    return map;
  }

  function pin(kind, label = "") {
    return L.divIcon({
      className: "",
      html: `<span class="map-pin map-pin--${kind}">${label}</span>`,
      iconSize: ["food", "activity"].includes(kind) ? [18, 18] : kind === "meal" ? [20, 20] : [28, 28],
      iconAnchor: ["food", "activity"].includes(kind) ? [9, 9] : kind === "meal" ? [10, 10] : [14, 14],
      popupAnchor: [0, -14],
    });
  }

  function popup(title, lines, stopId) {
    const link = stopId
      ? `<br><a href="#stop-${stopId.replace(":", "-")}" data-goto-stop="${escapeHtml(stopId)}">See it in the plan</a>`
      : "";
    return `<strong>${escapeHtml(title)}</strong>` + lines.filter(Boolean).map((l) => `<br>${escapeHtml(l)}`).join("") + link;
  }

  /** Scroll to an itinerary stop and highlight it for a moment. */
  function highlightStop(stopId) {
    const card = document.getElementById(`stop-${stopId.replace(":", "-")}`);
    if (!card) {
      return;
    }
    card.scrollIntoView({ behavior: "smooth", block: "center" });
    card.classList.add("is-highlighted");
    window.setTimeout(() => card.classList.remove("is-highlighted"), 2500);
  }

  document.addEventListener("click", (event) => {
    const link = event.target.closest("[data-goto-stop]");
    if (link) {
      event.preventDefault();
      highlightStop(link.dataset.gotoStop);
    }
  });

  /** The trip: numbered sights, meals, the stay, other places to stay and eat, and each
      day's route (along roads when the routing service answered, otherwise straight). */
  function renderTrip(plan, element) {
    if (!element || !window.L) {
      return null;
    }
    const centre = [plan.destination.lat, plan.destination.lon];
    const map = baseMap(element, centre);
    const layers = {
      sights: L.layerGroup().addTo(map),
      stays: L.layerGroup().addTo(map),
      food: L.layerGroup().addTo(map),
      routes: L.layerGroup().addTo(map),
    };
    const bounds = [];
    const onMap = new Set();
    let number = 0;

    plan.itinerary.forEach((day, index) => {
      const colour = DAY_COLOURS[index % DAY_COLOURS.length];
      const path = [];
      day.items.forEach((item) => {
        if (item.lat == null) {
          return;
        }
        const point = [item.lat, item.lon];
        if (item.kind === "visit") {
          number += 1;
          path.push(point);
          bounds.push(point);
          L.marker(point, { icon: pin("sight", number), title: item.title, keyboard: true })
            .bindPopup(popup(item.title, [`Day ${day.day}, ${item.time}`, item.address], item.placeId))
            .on("click", () => highlightStop(item.placeId))
            .addTo(layers.sights);
        } else if (item.venue && item.venue.id && !onMap.has(item.venue.id)) {
          onMap.add(item.venue.id);
          const isMeal = item.kind === "meal";
          const label = isMeal ? item.title.charAt(0) : "";
          L.marker(point, { icon: pin(isMeal ? "meal" : "stay", label), title: item.venue.name, keyboard: true })
            .bindPopup(popup(item.venue.name, [`Day ${day.day}, ${item.time}: ${item.title.split(" at ")[0]}`,
              (item.venue.cuisine || []).join(", "), item.address], item.venue.id))
            .on("click", () => highlightStop(item.venue.id))
            .addTo(isMeal ? layers.food : layers.stays);
        }
      });
      if (day.route && day.route.geometry && day.route.geometry.length > 1) {
        L.polyline(day.route.geometry, { color: colour, weight: 4, opacity: 0.85 })
          .bindTooltip(`Day ${day.day}: ${day.route.km} km by road`)
          .addTo(layers.routes);
      } else if (path.length > 1) {
        L.polyline(path, { color: colour, weight: 3, opacity: 0.8, dashArray: "6 6" })
          .bindTooltip(`Day ${day.day}: straight lines between stops (approximate)`)
          .addTo(layers.routes);
      }
    });

    if (plan.local) {
      plan.local.stays.forEach((stay) => {
        if (onMap.has(stay.id)) {
          return;
        }
        onMap.add(stay.id);
        L.marker([stay.lat, stay.lon], { icon: pin("stay"), title: stay.name, keyboard: true })
          .bindPopup(popup(stay.name, [stay.typeLabel, stay.fullAddress || stay.address, stay.reason]))
          .addTo(layers.stays);
      });
      Object.entries(plan.local.food).forEach(([day, places]) => {
        places.forEach((place) => {
          if (onMap.has(place.id) || place.lat == null) {
            return;
          }
          onMap.add(place.id);
          L.marker([place.lat, place.lon], { icon: pin("food"), title: place.name, keyboard: true })
            .bindPopup(popup(place.name, [place.reason, place.typeLabel, (place.cuisine || []).join(", ")]))
            .addTo(layers.food);
        });
      });
    }

    (plan.recommendations || []).forEach((r) => {
      if (r.type !== "activity" || r.lat == null) {
        return;
      }
      L.marker([r.lat, r.lon], { icon: pin("activity"), title: r.title, keyboard: true })
        .bindPopup(popup(r.title, [r.detail, r.reason]))
        .addTo(layers.sights);
    });

    if (bounds.length > 1) {
      map.fitBounds(bounds, { padding: [40, 40] });
    }
    current = { map, layers };
    return current;
  }

  /** The destination page: the place and its sights. */
  function renderPlaces(element, centre, places) {
    if (!element || !window.L) {
      return null;
    }
    const map = baseMap(element, centre);
    const bounds = [centre];
    places.forEach((place, index) => {
      if (place.lat == null) {
        return;
      }
      bounds.push([place.lat, place.lon]);
      L.marker([place.lat, place.lon], { icon: pin("sight", index + 1), title: place.name, keyboard: true })
        .bindPopup(popup(place.name, [place.description]))
        .addTo(map);
    });
    if (bounds.length > 1) {
      map.fitBounds(bounds, { padding: [30, 30] });
    }
    current = { map, layers: {} };
    return current;
  }

  function toggle(layer, visible) {
    if (!current || !current.layers[layer]) {
      return;
    }
    if (visible) {
      current.layers[layer].addTo(current.map);
    } else {
      current.layers[layer].remove();
    }
  }

  function focus(lat, lon) {
    if (!current) {
      return;
    }
    current.map.setView([lat, lon], 16);
    current.map.eachLayer((layer) => {
      if (layer.getLatLng && layer.getPopup && layer.getLatLng().equals([lat, lon])) {
        layer.openPopup();
      }
    });
  }

  return { renderTrip, renderPlaces, toggle, focus };
})();
