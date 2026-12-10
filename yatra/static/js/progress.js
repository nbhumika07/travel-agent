/* Live planning progress: every status shown here comes from a real event sent by the
   agents on the server (via Server-Sent Events, or polling if the stream drops). */
"use strict";

(() => {
  const { api, followJob, escapeHtml, startAndWatch, confirmAction, toast } = window.Yatra;
  const root = document.querySelector(".progress[data-job]");
  if (!root) {
    return;
  }
  const jobId = root.dataset.job;
  const LABELS = {
    waiting: "Waiting",
    working: "Working",
    completed: "Completed",
    needs_input: "Needs input",
    revising: "Revising",
    failed: "Failed",
    skipped: "Not needed",
  };
  const stops = new Map();
  root.querySelectorAll(".agent-stop").forEach((stop) => stops.set(stop.dataset.agent, stop));
  const completed = new Set();
  const activity = document.getElementById("activity-list");
  const connection = document.getElementById("connection-note");
  const fill = document.getElementById("progress-fill");

  function setState(agent, state, message) {
    const stop = stops.get(agent);
    if (!stop) {
      return;
    }
    stop.dataset.state = state;
    stop.querySelector("[data-status]").textContent = LABELS[state] || state;
    if (message) {
      stop.querySelector("[data-activity]").textContent = message;
    }
    if (state === "completed") {
      completed.add(agent);
    }
    fill.style.width = `${Math.round((completed.size / stops.size) * 100)}%`;
  }

  function addStep(step) {
    const item = document.createElement("li");
    item.className = `activity__item activity__item--${step.status}`;
    item.innerHTML =
      `<span class="activity__agent">${escapeHtml(step.agent)}</span>` +
      `<span>${escapeHtml(step.title)}</span>` +
      (step.detail ? `<span class="muted small">${escapeHtml(step.detail)}</span>` : "");
    activity.append(item);
    activity.scrollTop = activity.scrollHeight;
  }

  function markUntouched() {
    stops.forEach((stop, agent) => {
      if (stop.dataset.state === "waiting") {
        setState(agent, "skipped", "");
      }
    });
  }

  function showQuestion(result) {
    const box = document.getElementById("needs-input");
    document.getElementById("needs-question").textContent = result.needsInput.question;
    const options = document.getElementById("needs-options");
    options.innerHTML = "";
    result.needsInput.options.forEach((option, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = index === 0 ? "button" : "button button--ghost";
      // "Bilaspur — Himachal Pradesh, India": the place, then where it is, so namesakes are easy to tell apart.
      const [name, where] = option.label.split(" — ");
      const strong = document.createElement("span");
      strong.textContent = name;
      button.append(strong);
      if (where) {
        const small = document.createElement("span");
        small.className = "button__where";
        small.textContent = where;
        button.append(small);
        button.classList.add("button--place");
      }
      button.addEventListener("click", async () => {
        options.querySelectorAll("button").forEach((b) => (b.disabled = true));
        const request = { ...(result.request || {}) };
        Object.entries(option.patch || {}).forEach(([key, value]) => {
          if (value === null || value === undefined) {
            delete request[key];
          } else {
            request[key] = value;
          }
        });
        try {
          await startAndWatch("/api/trips", request);
        } catch (error) {
          window.Yatra.toast(error.message, { error: true });
          options.querySelectorAll("button").forEach((b) => (b.disabled = false));
        }
      });
      options.append(button);
    });
    box.hidden = false;
    box.querySelector("button")?.focus();
    document.getElementById("progress-lead").textContent = "The planner needs one answer before the other agents can start.";
  }

  function finish(result) {
    markUntouched();
    cancelButton.hidden = true;
    if (result.tripId) {
      fill.style.width = "100%";
      document.getElementById("progress-lead").textContent = "Done. Opening your trip…";
      const version = result.version ? `?version=${result.version}` : "";
      window.setTimeout(() => window.location.assign(`/trips/${result.tripId}${version}`), 700);
    } else if (result.needsInput) {
      showQuestion(result);
    }
  }

  const cancelButton = document.getElementById("cancel-job");
  const retryButton = document.getElementById("retry-job");
  cancelButton.addEventListener("click", async () => {
    const ok = await confirmAction("Stop the agents? Nothing from this run will be saved.",
      { title: "Cancel planning?", confirmLabel: "Stop" });
    if (!ok) {
      return;
    }
    cancelButton.disabled = true;
    try {
      await api(`/api/jobs/${jobId}/cancel`, { method: "POST" });
      connection.textContent = "Stopping at the next step…";
    } catch (error) {
      toast(error.message, { error: true });
      cancelButton.disabled = false;
    }
  });
  retryButton.addEventListener("click", async () => {
    retryButton.disabled = true;
    try {
      const started = await api(`/api/jobs/${jobId}/retry`, { method: "POST" });
      window.location.assign(`/plan/progress/${started.jobId}${window.location.search}`);
    } catch (error) {
      toast(error.message, { error: true });
      retryButton.disabled = false;
    }
  });

  function fail(event) {
    cancelButton.hidden = true;
    retryButton.hidden = !["CANCELLED", "INTERRUPTED", "SOURCE_UNAVAILABLE", "INTERNAL"].includes(event.code);
    stops.forEach((stop, agent) => {
      if (stop.dataset.state === "working" || stop.dataset.state === "revising") {
        setState(agent, "failed", "");
      }
    });
    document.getElementById("job-error-message").textContent = event.message;
    document.getElementById("job-error").hidden = false;
    document.getElementById("progress-lead").textContent = "The agents stopped before finishing.";
  }

  const connectionText = {
    live: "",
    reconnecting: "Connection dropped. Reconnecting and catching up on missed updates…",
    polling: "Live updates aren't available here, so this page checks for progress every couple of seconds.",
    offline: "Can't reach the server right now. Still trying…",
  };

  // A job waits in the queue while two others are running.
  api(`/api/jobs/${jobId}`).then((status) => {
    if (status.status === "queued") {
      document.getElementById("progress-lead").textContent =
        "Waiting for a free planner: two other plans are being made. This starts automatically.";
    }
  }).catch(() => {});

  followJob(jobId, {
    onConnection: (state) => {
      connection.textContent = connectionText[state] ?? "";
    },
    onEvent: (event) => {
      if (event.type === "status") {
        document.getElementById("progress-lead").textContent =
          "Your AI travel team is working. Each step below appears as it really happens.";
      } else if (event.type === "agent") {
        setState(event.agent, event.state, event.message);
      } else if (event.type === "step") {
        addStep(event.step);
      } else if (event.type === "result") {
        finish(event);
      } else if (event.type === "error") {
        fail(event);
      }
    },
  });
})();
