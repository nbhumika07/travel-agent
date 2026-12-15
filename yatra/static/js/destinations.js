/* Destinations: landing-page cards and hero photo, the explorer, and the detail page. */
"use strict";

(() => {
  const { api, escapeHtml, icon, thumb, toast } = window.Yatra;

  /** Wikipedia photos for named destinations: { name: card or null }. */
  async function cards(names) {
    if (!names.length) {
      return {};
    }
    try {
      const data = await api(`/api/destinations/cards?names=${encodeURIComponent(names.join(","))}`);
      return data.cards;
    } catch (error) {
      return {};
    }
  }

  function showImage(img, card, width = 330) {
    if (card && card.image) {
      img.src = card.imageSmall && width <= 330 ? card.imageSmall : thumb(card.image, width);
      img.referrerPolicy = "no-referrer";
      img.hidden = false;
    }
  }

  // ---- Landing page ----------------------------------------------------------------

  async function landing() {
    // Photos already cached on the server are in the HTML; only the missing ones are asked for.
    const links = [...document.querySelectorAll("[data-destination-cards] [data-card]")]
      .filter((link) => !link.querySelector("img[data-loaded]"));
    const hero = document.querySelector("[data-hero-image]:not([data-loaded])");
    const credit = document.querySelector("[data-hero-credit]");
    const heroName = credit ? credit.dataset.heroName : null;
    const names = links.map((link) => link.dataset.card).concat(hero && heroName ? [heroName] : []);
    if (!names.length) {
      return;
    }
    const found = await cards([...new Set(names)]);
    links.forEach((link) => showImage(link.querySelector("img"), found[link.dataset.card]));
    const card = heroName ? found[heroName] : null;
    if (hero && card && card.image) {
      hero.src = card.imageLarge || card.image;
      hero.hidden = false;
      credit.innerHTML = `${escapeHtml(heroName)} · photo from <a href="${card.url}" target="_blank" rel="noopener">Wikipedia</a>`;
      credit.hidden = false;
    }
  }

  // ---- Explorer --------------------------------------------------------------------

  async function explorer() {
    const grid = document.getElementById("explorer-grid");
    if (!grid) {
      return;
    }
    const form = document.getElementById("explorer-filters");
    const count = document.getElementById("explorer-count");
    const empty = document.getElementById("explorer-empty");
    let favorites = new Set(JSON.parse(form.parentElement.dataset.favorites || "[]"));
    const images = {};
    let timer = null;

    function card(d) {
      const isFavorite = favorites.has(d.name);
      return `<li>
        <a class="destination-card" href="/destinations/${encodeURIComponent(d.name)}">
          <span class="destination-card__media"><img alt="" loading="lazy" decoding="async" width="330" height="412"
            referrerpolicy="no-referrer" data-image-for="${escapeHtml(d.name)}" ${d.image ? `src="${d.image}"` : "hidden"}></span>
          <span class="destination-card__body">
            <span class="destination-card__name">${escapeHtml(d.name)}</span>
            <span class="destination-card__meta">${escapeHtml(d.region ? d.region + ", " : "")}${escapeHtml(d.country)} ${d.nearbyKm != null ? "· "+d.nearbyKm+" km straight line" : ""} · ${escapeHtml(d.tags.slice(0, 2).join(", "))}</span>
          </span>
        </a>
        <button class="fav-button" type="button" data-fav="${escapeHtml(d.name)}" aria-pressed="${isFavorite}"
                aria-label="${isFavorite ? "Remove" : "Save"} ${escapeHtml(d.name)} ${isFavorite ? "from" : "to"} favourites">${icon("heart")}</button>
      </li>`;
    }

    let generation = 0;
    async function load() {
      const requestId = ++generation;
      const data = new FormData(form);
      const params = new URLSearchParams();
      const query = (data.get("q") || "").toString().trim();
      const interests = data.getAll("interests");
      if (query) params.set("q", query);
      if (interests.length) params.set("interests", interests.join(","));
      grid.setAttribute("aria-busy", "true");
      try {
        const result = await api(`/api/destinations?${params}`);
        if (requestId !== generation) return;
        let items = result.destinations;
        if (data.get("favorites")) {
          items = items.filter((d) => favorites.has(d.name));
        }
        grid.innerHTML = items.map(card).join("");
        count.textContent = `${items.length} destination${items.length === 1 ? "" : "s"}`;
        empty.hidden = items.length > 0;
        if (!items.length && query) {
          document.getElementById("explorer-plan-anyway").href = `/plan?destination=${encodeURIComponent(query)}`;
        }
        const missing = items.filter((d) => !d.imageKnown && !(d.name in images)).map((d) => d.name);
        Object.assign(images, await cards(missing));
        grid.querySelectorAll("[data-image-for][hidden]").forEach((img) => showImage(img, images[img.dataset.imageFor]));
      } catch (error) {
        if (requestId !== generation) return;
        grid.innerHTML = "";
        count.textContent = "";
        toast(error.message, { error: true });
      } finally {
        if (requestId === generation) grid.setAttribute("aria-busy", "false");
      }
    }

    form.addEventListener("input", () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(load, 250);
    });
    form.addEventListener("submit", (event) => event.preventDefault());
    grid.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-fav]");
      if (!button) {
        return;
      }
      const name = button.dataset.fav;
      const on = button.getAttribute("aria-pressed") !== "true";
      try {
        const result = await api(`/api/favorites/${encodeURIComponent(name)}`, { method: on ? "PUT" : "DELETE" });
        favorites = new Set(result.favorites);
        button.setAttribute("aria-pressed", String(on));
        button.setAttribute("aria-label", `${on ? "Remove" : "Save"} ${name} ${on ? "from" : "to"} favourites`);
        toast(on ? `${name} saved to your favourites.` : `${name} removed from your favourites.`);
      } catch (error) {
        toast(error.message, { error: true });
      }
    });
    load();
  }

  // ---- Destination detail ------------------------------------------------------------

  function weatherList(weather) {
    if (!weather.available) {
      return `<p class="muted">${escapeHtml(weather.reason || "No forecast is available.")}</p>`;
    }
    return `<ul class="weather-week">${weather.days.map((d) => `
      <li><span>${new Date(d.date + "T00:00").toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" })}</span>
        <span>${icon(d.wet ? "cloud-rain" : "cloud-sun")} ${escapeHtml(d.summary)}</span>
        <span class="num">${Math.round(d.tempMin)}–${Math.round(d.tempMax)}°C</span></li>`).join("")}</ul>
      <p class="small muted">${escapeHtml(weather.source || "Open-Meteo")}</p>`;
  }

  async function detail() {
    const hero = document.querySelector("[data-destination]");
    if (!hero) {
      return;
    }
    const name = hero.dataset.destination;
    const body = document.getElementById("destination-body");
    const favButton = hero.querySelector("[data-favorite]");
    try {
      const data = await api(`/api/destinations/${encodeURIComponent(name)}`);
      const info = data.info || {};
      if (info.image) {
        const img = hero.querySelector(".destination-hero__image");
        img.fetchPriority = "high";
        img.src = thumb(info.image, 1280);
        img.hidden = false;
      }
      if (info.description || info.extract) {
        hero.querySelector("[data-description]").textContent = info.description || "";
      }
      if (data.region) {
        body.innerHTML = `<div class="notice notice--info">${icon("info")}<div><p>${escapeHtml(data.place.name)} is a whole region. Pick a place in it:</p>
          <div class="chip-row">${data.similar.map((s) => `<a class="chip" href="/destinations/${encodeURIComponent(s.name)}">${escapeHtml(s.name)}</a>`).join("")}</div></div></div>`;
        body.setAttribute("aria-busy", "false");
        return;
      }
      favButton.hidden = false;
      setFavorite(favButton, data.favorite);
      const attractions = data.attractions.map((a, i) => `
        <li class="idea">${a.image ? `<img src="${thumb(a.image, 250)}" alt="${escapeHtml(a.name)}" width="96" height="96" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : ""}
          <div class="idea__body"><p class="idea__title">${i + 1}. ${escapeHtml(a.name)}</p>
          <p class="muted small">${escapeHtml(a.description)} · ${a.distanceKm} km from the centre</p>
          <a class="text-link small" href="${a.url}" target="_blank" rel="noopener">Wikipedia</a></div></li>`).join("");
      body.innerHTML = `
        ${data.errors.map((e) => `<div class="notice notice--warn">${icon("circle-alert")}<p>${escapeHtml(e)}</p></div>`).join("")}
        <div class="destination-detail">
          <div>
            ${info.extract ? `<p class="lead">${escapeHtml(info.extract)}</p>` : ""}
            <h2 class="display-3" style="margin-block: 2rem 1rem">Things to see</h2>
            ${attractions ? `<ul class="idea-grid">${attractions}</ul>` : `<p class="muted">No sights were found nearby.</p>`}
            <h2 class="display-3" style="margin-block: 2rem 1rem">Map</h2>
            <div class="map" id="destination-map" role="region" aria-label="Map of ${escapeHtml(data.place.name)}"></div>
          </div>
          <aside>
            <h2 class="display-3" style="margin-bottom: 1rem">This week's weather</h2>
            ${weatherList(data.weather)}
            <h2 class="display-3" style="margin-block: 2rem 1rem">Similar places</h2>
            <div class="chip-row">${data.similar.map((s) => `<a class="chip" href="/destinations/${encodeURIComponent(s.name)}">${escapeHtml(s.name)}</a>`).join("")}</div>
            ${info.url ? `<p class="small muted" style="margin-top: 2rem">Description and photos from <a href="${info.url}" target="_blank" rel="noopener">Wikipedia</a>.</p>` : ""}
          </aside>
        </div>`;
      window.YatraMap.renderPlaces(document.getElementById("destination-map"), [data.place.lat, data.place.lon], data.attractions, data.place.name);
    } catch (error) {
      body.innerHTML = `<div class="empty-state"><p>${escapeHtml(error.message)}</p>
        <a class="button" href="/plan?destination=${encodeURIComponent(name)}">Plan a trip to ${escapeHtml(name)} anyway</a></div>`;
    } finally {
      body.setAttribute("aria-busy", "false");
    }

    favButton.addEventListener("click", async () => {
      const on = favButton.getAttribute("aria-pressed") !== "true";
      try {
        await api(`/api/favorites/${encodeURIComponent(name)}`, { method: on ? "PUT" : "DELETE" });
        setFavorite(favButton, on);
      } catch (error) {
        toast(error.message, { error: true });
      }
    });
  }

  function setFavorite(button, on) {
    button.setAttribute("aria-pressed", String(on));
    button.querySelector("span").textContent = on ? "Saved" : "Save";
  }

  document.addEventListener("DOMContentLoaded", () => {
    landing();
    explorer();
    detail();
  });
})();
