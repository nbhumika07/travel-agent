/* Yatra: shared helpers used by every page (no framework, no build step). */
"use strict";

window.Yatra = (() => {
  class ApiError extends Error {
    constructor(message, status, code) {
      super(message);
      this.status = status;
      this.code = code;
    }
  }

  /** fetch() a JSON API. Throws ApiError with the server's message when it fails. */
  async function api(path, { method = "GET", body } = {}) {
    let response;
    try {
      response = await fetch(path, {
        method,
        headers: body === undefined ? {} : { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch (error) {
      throw new ApiError("Couldn't reach the Yatra server. Check that it is still running.", 0, "NETWORK");
    }
    let data = null;
    try {
      data = await response.json();
    } catch (error) {
      data = null;
    }
    if (!response.ok) {
      const message = data && data.error ? data.error.message : `The server answered ${response.status}.`;
      throw new ApiError(message, response.status, data && data.error ? data.error.code : "HTTP");
    }
    return data;
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function money(amount, currency = "INR") {
    try {
      return new Intl.NumberFormat("en-IN", {
        style: "currency",
        currency,
        maximumFractionDigits: 0,
      }).format(amount || 0);
    } catch (error) {
      return `${currency} ${Math.round(amount || 0).toLocaleString("en-IN")}`;
    }
  }

  /** The same Wikimedia thumbnail at a standard width ("/960px-" -> "/330px-"). */
  function thumb(url, width) {
    if (!url || !url.includes("/thumb/")) {
      return url;
    }
    const sizes = [250, 330, 500, 960, 1280];
    const size = sizes.find((w) => w >= width) || 1280;
    return url.replace(/\/\d+px-/, `/${size}px-`);
  }

  function icon(name, extraClass = "") {
    return `<svg class="icon ${extraClass}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  }

  function toast(message, { error = false, timeout = 5000 } = {}) {
    const region = document.getElementById("toasts");
    if (!region) {
      return;
    }
    const item = document.createElement("div");
    item.className = error ? "toast toast--error" : "toast";
    item.textContent = message;
    region.append(item);
    window.setTimeout(() => item.remove(), timeout);
  }

  /** Ask before a destructive action. Resolves true when the person confirms. */
  function confirmAction(message, { title = "Are you sure?", confirmLabel = "Delete" } = {}) {
    const dialog = document.getElementById("confirm-dialog");
    if (!dialog || typeof dialog.showModal !== "function") {
      return Promise.resolve(window.confirm(message));
    }
    dialog.querySelector("#confirm-title").textContent = title;
    dialog.querySelector("#confirm-message").textContent = message;
    dialog.querySelector("#confirm-ok").textContent = confirmLabel;
    dialog.returnValue = "";
    dialog.showModal();
    return new Promise((resolve) => {
      dialog.addEventListener("close", () => resolve(dialog.returnValue === "confirm"), { once: true });
    });
  }

  /**
   * Follow a background job's events. Uses Server-Sent Events; after a dropped
   * connection it reconnects from the last event it saw, and after repeated failures
   * it switches to polling. Each event is delivered once, in order.
   */
  function followJob(jobId, { onEvent, onConnection = () => {} }) {
    let lastId = 0;
    let finished = false;
    let failures = 0;
    let source = null;

    const deliver = (event) => {
      if (finished || event.id <= lastId) {
        return;
      }
      lastId = event.id;
      onEvent(event);
      if (event.type === "result" || event.type === "error") {
        finished = true;
        if (source) {
          source.close();
        }
      }
    };

    const poll = async () => {
      if (finished) {
        return;
      }
      try {
        const status = await api(`/api/jobs/${jobId}?after=${lastId}`);
        status.events.forEach(deliver);
        onConnection("polling");
      } catch (error) {
        if (error.status === 404) {
          deliver({ id: lastId + 1, type: "error", code: "NOT_FOUND", message: error.message });
          return;
        }
        onConnection("offline");
      }
      if (!finished) {
        window.setTimeout(poll, 1500);
      }
    };

    const connect = () => {
      if (!("EventSource" in window)) {
        poll();
        return;
      }
      source = new EventSource(`/api/jobs/${jobId}/events?after=${lastId}`);
      ["status", "agent", "step", "result", "error"].forEach((type) => {
        source.addEventListener(type, (message) => {
          // A network error shares the event name with a job error, but has no JSON body.
          if (typeof message.data !== "string") return;
          let payload;
          try { payload = JSON.parse(message.data); }
          catch { source.close(); poll(); return; }
          deliver(payload);
        });
      });
      source.onopen = () => {
        failures = 0;
        onConnection("live");
      };
      source.onerror = () => {
        source.close();
        if (finished) {
          return;
        }
        failures += 1;
        onConnection("reconnecting");
        if (failures >= 3) {
          poll();
        } else {
          window.setTimeout(connect, 800 * failures);
        }
      };
    };

    connect();
    return {
      stop() {
        finished = true;
        if (source) {
          source.close();
        }
      },
    };
  }

  /** Start a job and go to the live progress page for it. */
  async function startAndWatch(url, body, { tripId = "" } = {}) {
    const started = await api(url, { method: "POST", body });
    const query = tripId ? `?trip=${encodeURIComponent(tripId)}` : "";
    window.location.assign(`/plan/progress/${started.jobId}${query}`);
  }

  function storage() {
    try {
      const probe = "__yatra";
      window.localStorage.setItem(probe, "1");
      window.localStorage.removeItem(probe);
      return window.localStorage;
    } catch (error) {
      const memory = new Map();
      return {
        getItem: (key) => (memory.has(key) ? memory.get(key) : null),
        setItem: (key, value) => memory.set(key, String(value)),
        removeItem: (key) => memory.delete(key),
      };
    }
  }

  function setupNav() {
    const toggle = document.querySelector("[data-nav-toggle]");
    const nav = document.getElementById("site-nav");
    if (!toggle || !nav) {
      return;
    }
    toggle.addEventListener("click", () => {
      const open = nav.classList.toggle("is-open");
      toggle.setAttribute("aria-expanded", String(open));
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && nav.classList.contains("is-open")) {
        nav.classList.remove("is-open");
        toggle.setAttribute("aria-expanded", "false");
        toggle.focus();
      }
    });
  }

  function setupExamplePrompts() {
    document.querySelectorAll("[data-example]").forEach((button) => {
      button.addEventListener("click", () => {
        const form = document.querySelector("[data-prompt-form]");
        const input = form ? form.querySelector("textarea") : document.getElementById("plan-prompt");
        if (input) {
          input.value = button.dataset.example;
          input.focus();
        }
      });
    });
    document.querySelectorAll("[data-prompt-form] textarea").forEach((input) => {
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
          event.preventDefault();
          input.form.requestSubmit();
        }
      });
    });
  }

  // A photo that fails to load is removed, so its card falls back to the text layout.
  document.addEventListener("error", (event) => {
    const img = event.target;
    if (img instanceof HTMLImageElement && img.closest(".place-card, .idea, .trip-row__media")) {
      img.remove();
    } else if (img instanceof HTMLImageElement && img.closest(".destination-card__media, .destination-hero")) {
      img.hidden = true;  // keep the card's colour block, without a broken-image icon
    }
  }, true);

  document.addEventListener("DOMContentLoaded", () => {
    setupNav();
    setupExamplePrompts();
  });

  /**
   * Place suggestions under a text input, with state and country ("Jaipur — Rajasthan, India").
   * Instant matches come from Yatra's verified names (aliases, nicknames, typos); after a short
   * pause, places beyond the catalogue come from the map search. Picking one stores its exact
   * reference in input.dataset.ref, so the planner gets that place and not a namesake.
   */
  function placeSuggest(input) {
    if (!input || input.dataset.suggest === "on") {
      return;
    }
    input.dataset.suggest = "on";
    input.removeAttribute("list");
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    const list = document.createElement("ul");
    list.className = "suggest";
    list.id = `${input.id}-suggestions`;
    list.setAttribute("role", "listbox");
    list.hidden = true;
    input.setAttribute("aria-controls", list.id);
    input.parentElement.classList.add("suggest-host");
    input.after(list);

    let items = [];
    let active = -1;
    let timer = 0;
    let liveTimer = 0;
    let lastQuery = "";

    function close() {
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
      active = -1;
    }

    function render(query) {
      if (!items.length || input.value.trim() !== query) {
        close();
        return;
      }
      list.innerHTML = items.map((item, index) => {
        const [name, where] = item.label.split(" — ");
        const hint = item.matched && item.matched !== "map search" ? `<span class="suggest__hint">${escapeHtml(item.matched)}</span>` : "";
        return `<li role="option" id="${list.id}-${index}" data-index="${index}" aria-selected="${index === active}">
          <span class="suggest__name">${escapeHtml(name)}</span>
          <span class="suggest__where">${escapeHtml(where || "")}</span>${hint}</li>`;
      }).join("");
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
    }

    function pick(index) {
      const item = items[index];
      if (!item) {
        return;
      }
      input.value = item.name;
      if (item.ref) {
        input.dataset.ref = item.ref;
        input.dataset.label = item.label;
      } else {
        delete input.dataset.ref;
      }
      close();
      input.dispatchEvent(new CustomEvent("place-picked", { detail: item }));
    }

    async function load(query, live) {
      try {
        const data = await api(`/api/destinations/suggest?q=${encodeURIComponent(query)}${live ? "&live=1" : ""}`);
        if (input.value.trim() !== query) {
          return;
        }
        items = data.suggestions;
        active = -1;
        render(query);
      } catch (error) {
        if (!live) close();
      }
    }

    input.addEventListener("input", () => {
      delete input.dataset.ref;
      delete input.dataset.label;
      const query = input.value.trim();
      window.clearTimeout(timer);
      window.clearTimeout(liveTimer);
      if (query.length < 2) {
        items = [];
        close();
        return;
      }
      lastQuery = query;
      timer = window.setTimeout(() => load(query, false), 120);
      if (query.length >= 3) {
        liveTimer = window.setTimeout(() => load(query, true), 900);
      }
    });
    input.addEventListener("keydown", (event) => {
      if (list.hidden) {
        return;
      }
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const step = event.key === "ArrowDown" ? 1 : -1;
        active = (active + step + items.length) % items.length;
        render(lastQuery);
        input.setAttribute("aria-activedescendant", `${list.id}-${active}`);
      } else if (event.key === "Enter" && active >= 0) {
        event.preventDefault();
        pick(active);
      } else if (event.key === "Escape") {
        close();
      }
    });
    list.addEventListener("mousedown", (event) => {
      const option = event.target.closest("[data-index]");
      if (option) {
        event.preventDefault();
        pick(Number(option.dataset.index));
      }
    });
    input.addEventListener("blur", () => window.setTimeout(close, 100));
  }

  return { api, ApiError, escapeHtml, money, icon, thumb, toast, confirmAction, followJob, startAndWatch, storage,
           placeSuggest };
})();
