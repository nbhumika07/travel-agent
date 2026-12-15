/* Planner page: a free-text request, optional details, then a background planning job. */
"use strict";

(() => {
  const { placeSuggest, startAndWatch } = window.Yatra;
  const form = document.getElementById("planner-form");
  if (!form) {
    return;
  }
  const errorBox = document.getElementById("planner-error");
  const submit = document.getElementById("planner-submit");
  const preferencesButton = document.getElementById("use-preferences");

  let preferences = {};
  try {
    preferences = JSON.parse(form.dataset.preferences || "{}");
  } catch (error) {
    preferences = {};
  }

  function showError(message) {
    errorBox.textContent = message;
    errorBox.hidden = !message;
  }

  /** Only the fields the traveller filled in: empty ones must not override the prompt. */
  function collect() {
    const data = new FormData(form);
    const request = {};
    const text = (name) => (data.get(name) || "").toString().trim();
    const number = (name) => {
      const value = text(name);
      return value === "" ? null : Number(value);
    };

    if (text("prompt")) request.prompt = text("prompt");
    if (text("destination")) request.destination = text("destination");
    if (text("origin")) request.origin = text("origin");
    // A place picked from the suggestions is sent as that exact place.
    ["destination", "origin"].forEach((name) => {
      const ref = form.elements[name].dataset.ref;
      if (request[name] && ref) request[`${name}Ref`] = ref;
    });
    if (text("startDate")) request.startDate = text("startDate");
    if (text("endDate")) request.endDate = text("endDate");
    if (number("days") !== null) request.days = number("days");
    if (number("travellers") !== null) request.travellers = number("travellers");
    if (number("budget") !== null) {
      request.budget = number("budget");
      request.currency = text("currency") || "INR";
    }
    if (text("localMode")) request.localMode = text("localMode");
    if (text("style")) request.style = text("style");
    if (text("pace")) request.pace = text("pace");
    if (text("notes")) request.notes = text("notes");
    const interests = data.getAll("interests").map(String);
    if (interests.length) request.interests = interests;
    return request;
  }

  function validate(request) {
    if (!request.prompt && !request.destination && !request.interests) {
      return "Tell us where you'd like to go, or pick a few interests so we can suggest a place.";
    }
    if (request.startDate && request.endDate && request.endDate < request.startDate) {
      return "The end date is before the start date.";
    }
    if (request.days !== undefined && (request.days < 1 || request.days > 14)) {
      return "Trips can be 1 to 14 days long.";
    }
    if (request.travellers !== undefined && (request.travellers < 1 || request.travellers > 12)) {
      return "Yatra plans for 1 to 12 travellers.";
    }
    if (request.budget !== undefined && !(request.budget > 0)) {
      return "The budget must be more than zero.";
    }
    return "";
  }

  async function start(request) {
    const problem = validate(request);
    showError(problem);
    if (problem) {
      return;
    }
    submit.disabled = true;
    submit.setAttribute("aria-busy", "true");
    submit.firstChild.textContent = "Starting the agents… ";
    try {
      await startAndWatch("/api/trips", request);
    } catch (error) {
      showError(error.message);
      submit.disabled = false;
      submit.removeAttribute("aria-busy");
      submit.firstChild.textContent = "Plan my trip ";
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    start(collect());
  });

  // Fill the form from the last trip's preferences, only when the person asks.
  if (Object.keys(preferences).length) {
    preferencesButton.hidden = false;
    preferencesButton.addEventListener("click", () => {
      ["origin", "travellers"].forEach((name) => {
        if (preferences[name] && form.elements[name]) form.elements[name].value = preferences[name];
      });
      if (preferences.style) form.elements.style.value = preferences.style;
      if (preferences.currency) form.elements.currency.value = preferences.currency;
      if (preferences.pace) {
        const radio = form.querySelector(`input[name="pace"][value="${preferences.pace}"]`);
        if (radio) radio.checked = true;
      }
      (preferences.interests || []).forEach((interest) => {
        const box = form.querySelector(`input[name="interests"][value="${interest}"]`);
        if (box) box.checked = true;
      });
      form.querySelector("details").open = true;
    });
  }

  placeSuggest(form.elements.destination);
  placeSuggest(form.elements.origin);

  // Coming from the landing page with a request: start straight away.
  const params = new URLSearchParams(window.location.search);
  if (params.get("prompt")) {
    window.history.replaceState(null, "", window.location.pathname);
    start(collect());
  }
})();
