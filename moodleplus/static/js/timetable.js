// The timetable. In something of my own, only the fields of what is chosen show: every week, once, or whole days.
(function () {
  function fit(select) {
    for (const part of select.form.querySelectorAll("[data-when]")) {
      const on = part.dataset.when.split(" ").includes(select.value);
      part.hidden = !on;
      for (const field of part.querySelectorAll("input, select")) field.disabled = !on;  // a hidden required field would stop the form
    }
  }
  document.addEventListener("change", (e) => { if (e.target.matches(".tt-repeat")) fit(e.target); });
  window.addEventListener("pageshow", () => document.querySelectorAll(".tt-repeat").forEach(fit));
})();

// The button of each event opens a window with two ways to take it, to Google or as a file for the phone.
(function () {
  const dialog = document.getElementById("to-calendar");
  if (!dialog) return;
  document.addEventListener("click", (e) => {
    const button = e.target.closest("[data-event]");
    if (!button) return;
    dialog.querySelector('[data-to="google"]').href = button.dataset.event + "?to=google";
    dialog.querySelector('[data-to="file"]').href = button.dataset.event;
    dialog.showModal();
  });
  dialog.addEventListener("click", (e) => { if (e.target.closest("[data-to]")) dialog.close(); });
})();
