/* Trip page: map and budget set-up, editing (each edit makes a new version),
   version comparison, section navigation and deleting the trip. */
"use strict";

(() => {
  const { api, startAndWatch, confirmAction, toast, escapeHtml, money } = window.Yatra;
  const dataNode = document.getElementById("plan-data");
  if (!dataNode) {
    return;
  }
  const plan = JSON.parse(dataNode.textContent);

  // Map and budget
  window.YatraMap.renderTrip(plan, document.getElementById("trip-map"));
  document.querySelectorAll("[data-layer]").forEach((box) => {
    box.addEventListener("change", () => window.YatraMap.toggle(box.dataset.layer, box.checked));
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-show-on-map]");
    if (!button) {
      return;
    }
    const [lat, lon] = button.dataset.showOnMap.split(",").map(Number);
    document.getElementById("map-section").scrollIntoView();
    window.YatraMap.focus(lat, lon,button.dataset.placeKey);
  });
  window.YatraBudget.colourise();
  window.YatraBudget.donut(document.getElementById("budget-donut"), plan.budget);

  // Changes: every one runs the agents and is saved as a new version.
  async function change(url, body, busyElement) {
    if (busyElement) {
      busyElement.disabled = true;
      busyElement.setAttribute("aria-busy", "true");
    }
    try {
      await startAndWatch(url, body, { tripId: plan.id });
    } catch (error) {
      toast(error.message, { error: true });
      if (busyElement) {
        busyElement.disabled = false;
        busyElement.removeAttribute("aria-busy");
      }
    }
  }

  const changeForm = document.getElementById("change-form");
  if (changeForm) {
    changeForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const instruction = changeForm.elements.instruction.value.trim();
      if (instruction) {
        change(`/api/trips/${plan.id}/versions`, { instruction }, changeForm.querySelector("button"));
      }
    });
  }

  document.addEventListener("click", async (event) => {
    const quick = event.target.closest("[data-change]");
    if (quick) {
      change(`/api/trips/${plan.id}/versions`, { instruction: quick.dataset.change }, quick);
      return;
    }
    const remove = event.target.closest("[data-remove-stop]");
    if (remove) {
      const title = remove.dataset.removeStop;
      const ok = await confirmAction(
        `Remove ${title} from the plan? The agents will update this day and save the result as a new version. The current version stays in the history.`,
        { title: "Remove this stop?", confirmLabel: "Remove" },
      );
      if (ok) {
        change(`/api/trips/${plan.id}/edit`, { action:"remove", key:remove.closest("[data-stop]").dataset.stop,version:plan.version }, remove);
      }
      return;
    }
    const add = event.target.closest("[data-add-stop]");
    if (add) {
      change(`/api/trips/${plan.id}/stops/add`, { title: add.dataset.addStop }, add);
      return;
    }
    if (event.target.closest("[data-accept-plan]")) {
      change(`/api/trips/${plan.id}/accept`, {}, event.target.closest("button"));
    }
  });

  const retryLocal = document.getElementById("retry-local");
  if (retryLocal) {
    retryLocal.addEventListener("click", () => change(`/api/trips/${plan.id}/local`, {}, retryLocal));
  }

  // Compare two versions
  const compareForm = document.getElementById("compare-form");
  if (compareForm) {
    compareForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const from = compareForm.elements.from.value;
      const to = compareForm.elements.to.value;
      const target = document.getElementById("compare-result");
      if (from === to) {
        target.innerHTML = `<p class="muted">Pick two different versions.</p>`;
        return;
      }
      target.innerHTML = `<p class="loading-line">Comparing…</p>`;
      try {
        const diff = await api(`/api/trips/${plan.id}/compare?from=${from}&to=${to}`);
        target.innerHTML = renderComparison(diff);
      } catch (error) {
        target.innerHTML = `<p class="form-error">${escapeHtml(error.message)}</p>`;
      }
    });
  }

  function signed(amount, currency) {
    if (amount === 0) {
      return "no change";
    }
    const cls = amount > 0 ? "change-up" : "change-down";
    return `<span class="${cls}">${amount > 0 ? "+" : "−"}${money(Math.abs(amount), currency)}</span>`;
  }

  function list(items, render, empty) {
    if (!items.length) {
      return `<p class="muted small">${empty}</p>`;
    }
    return `<ul class="plain-list">${items.map((i) => `<li>${render(i)}</li>`).join("")}</ul>`;
  }

  function renderComparison(diff) {
    const cur = diff.currency;
    const budgetRows = diff.budget
      .filter((row) => row.change !== 0)
      .map((row) => `<tr><th scope="row">${escapeHtml(row.label)}</th><td class="num">${money(row.before, cur)}</td>` +
        `<td class="num">${money(row.after, cur)}</td><td class="num">${signed(row.change, cur)}</td></tr>`)
      .join("");
    return `<div class="compare card">
      <p><strong>Version ${diff.from.version} → version ${diff.to.version}</strong>
        <span class="muted">(${escapeHtml(diff.to.instruction)})</span></p>
      <p>Total: ${money(diff.from.total, cur)} → ${money(diff.to.total, cur)} (${signed(diff.totalChange, cur)})</p>
      ${diff.fields.length ? `<h3>Trip details</h3>` + list(diff.fields, (f) => `${escapeHtml(f.field)}: ${escapeHtml(f.before ?? "—")} → ${escapeHtml(f.after ?? "—")}`, "") : ""}
      <h3>Added</h3>${list(diff.added, (p) => `${escapeHtml(p.title)} <span class="muted small">day ${p.day}</span>`, "No new places.")}
      <h3>Removed</h3>${list(diff.removed, (p) => `${escapeHtml(p.title)} <span class="muted small">was on day ${p.day}</span>`, "Nothing removed.")}
      ${diff.moved.length ? `<h3>Moved</h3>` + list(diff.moved, (p) => `${escapeHtml(p.title)}: day ${p.from} → day ${p.to}`, "") : ""}
      <h3>Budget lines that changed</h3>
      ${budgetRows ? `<table class="budget-table"><thead><tr><th>Cost</th><th class="num">Before</th><th class="num">After</th><th class="num">Change</th></tr></thead><tbody>${budgetRows}</tbody></table>` : `<p class="muted small">No budget changes.</p>`}
    </div>`;
  }

  // Share: a read-only link that can be turned off again
  const sharePanel = document.getElementById("share-panel");
  const shareToggle = document.getElementById("share-toggle");
  if (sharePanel && shareToggle) {
    const text = document.getElementById("share-text");
    const urlBox = document.getElementById("share-url");
    const copy = document.getElementById("share-copy");
    const on = document.getElementById("share-on");
    const off = document.getElementById("share-off");
    const show = (url) => {
      const shared = Boolean(url);
      text.textContent = shared
        ? "Anyone with this link can see the latest version of this trip, read-only. They can't edit it or see its history."
        : "Create a read-only link to send to the people you travel with. You can turn it off at any time.";
      urlBox.value = url || "";
      urlBox.hidden = copy.hidden = off.hidden = !shared;
      on.hidden = shared;
    };
    show(sharePanel.dataset.url);
    shareToggle.addEventListener("click", () => {
      sharePanel.hidden = !sharePanel.hidden;
      shareToggle.setAttribute("aria-expanded", String(!sharePanel.hidden));
    });
    on.addEventListener("click", async () => {
      try {
        show((await api(`/api/trips/${plan.id}/share`, { method: "POST" })).url);
      } catch (error) {
        toast(error.message, { error: true });
      }
    });
    off.addEventListener("click", async () => {
      const ok = await confirmAction("Turn off sharing? The current link will stop working.",
        { title: "Turn off sharing?", confirmLabel: "Turn off" });
      if (!ok) {
        return;
      }
      try {
        await api(`/api/trips/${plan.id}/share`, { method: "DELETE" });
        show("");
        toast("Sharing turned off. The old link no longer works.");
      } catch (error) {
        toast(error.message, { error: true });
      }
    });
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(urlBox.value);
        toast("Link copied.");
      } catch (error) {
        urlBox.select();
        toast("Press Ctrl+C to copy the selected link.");
      }
    });
  }

  // Delete
  const deleteButton = document.getElementById("delete-trip");
  if (deleteButton) {
    deleteButton.addEventListener("click", async () => {
      const ok = await confirmAction(
        `Delete “${deleteButton.dataset.title}” and all its versions? This can't be undone.`,
        { title: "Delete this trip?", confirmLabel: "Delete trip" },
      );
      if (!ok) {
        return;
      }
      try {
        await api(`/api/trips/${plan.id}`, { method: "DELETE" });
        window.location.assign("/trips");
      } catch (error) {
        toast(error.message, { error: true });
      }
    });
  }

  // Highlight the section in view
  const tabs = [...document.querySelectorAll(".trip-tabs a")];
  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          tabs.forEach((tab) => tab.classList.toggle("is-active", tab.getAttribute("href") === `#${entry.target.id}`));
        }
      });
    }, { rootMargin: "-30% 0px -60% 0px" });
    tabs.forEach((tab) => {
      const section = document.querySelector(tab.getAttribute("href"));
      if (section) {
        observer.observe(section);
      }
    });
  }

  // Copy the itinerary as plain text (for a message or a notes app).
  const copyButton = document.getElementById("copy-itinerary");
  if (copyButton) {
    copyButton.addEventListener("click", async () => {
      const clean = (node) => (node ? node.textContent.replace(/\s+/g, " ").trim() : "");
      const lines = [clean(document.querySelector("h1.display-1"))];
      document.querySelectorAll(".trip-facts li").forEach((li) => lines.push(clean(li)));
      document.querySelectorAll("article.day").forEach((day) => {
        lines.push("", `${clean(day.querySelector(".day__number"))}: ${clean(day.querySelector(".day__title"))}`);
        day.querySelectorAll(".stop").forEach((stop) => {
          const time = clean(stop.querySelector(".stop__time time"));
          const title = clean(stop.querySelector(".place-card__title, .stop__title"));
          if (title) lines.push(`${time}  ${title}`);
        });
      });
      lines.push("", `Planned with Yatra: ${window.location.href}`);
      try {
        await navigator.clipboard.writeText(lines.join("\n"));
        window.Yatra.toast("Itinerary copied. Paste it into a message or your notes.");
      } catch (error) {
        window.Yatra.toast("Your browser didn't allow copying. Use Download PDF instead.", { error: true });
      }
    });
  }
})();
