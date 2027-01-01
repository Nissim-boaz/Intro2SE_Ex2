// The home page: grades are covered until the eye is pressed. The choice stays in this browser, so a phone can show them
// while a computer in class doesn't.
(function () {
  const KEY = "show-grades";
  const button = document.querySelector("[data-show-grades]");
  if (!button) return;

  function show(on) {
    document.querySelectorAll("[data-grade]").forEach((x) => { x.hidden = !on; });
    document.querySelectorAll("[data-grade-cover]").forEach((x) => { x.hidden = on; });
    button.setAttribute("aria-pressed", on);
    button.title = on ? "הסתר ציונים" : "הצג ציונים";
    button.setAttribute("aria-label", button.title);
  }

  let on = false;
  try { on = localStorage.getItem(KEY) === "1"; } catch (_) {}
  show(on);
  button.addEventListener("click", () => {
    on = !on;
    show(on);
    try { on ? localStorage.setItem(KEY, "1") : localStorage.removeItem(KEY); } catch (_) {}
  });
})();
