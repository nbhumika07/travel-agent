/* My trips: delete a trip after confirming. */
"use strict";

(() => {
  const { api, confirmAction, toast } = window.Yatra;
  const list = document.getElementById("trip-list");
  if (!list) {
    return;
  }
  list.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-delete-trip]");
    if (!button) {
      return;
    }
    const ok = await confirmAction(
      `Delete “${button.dataset.title}” and all its versions? This can't be undone.`,
      { title: "Delete this trip?", confirmLabel: "Delete trip" },
    );
    if (!ok) {
      return;
    }
    try {
      await api(`/api/trips/${button.dataset.deleteTrip}`, { method: "DELETE" });
      button.closest(".trip-row").remove();
      toast("Trip deleted.");
      if (!list.children.length) {
        list.remove();
        document.getElementById("trips-empty").hidden = false;
      }
    } catch (error) {
      toast(error.message, { error: true });
    }
  });
})();
