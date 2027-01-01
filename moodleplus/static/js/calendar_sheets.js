// The windows of the calendar: the details of an event, the form of a new one or of a change, and the list of the calendars.
// On a phone they come up from the bottom, and pulling them down closes them, like on the iPhone.
(function () {
  const { Calendar } = window;
  if (!Calendar) return;
  const cal = Calendar.el;
  const details = document.getElementById("event-details");
  const editor = document.getElementById("event-editor");
  const calendars = document.getElementById("calendars-sheet");
  const phone = window.matchMedia("(max-width: 719.98px)");
  const still = window.matchMedia("(prefers-reduced-motion: reduce)");
  const template = (id) => Calendar.page().querySelector(`#${id}`).content.cloneNode(true);
  const why = (err) => (err.status ? err.message : Calendar.NO_ANSWER);  // without a status there was no answer at all

  // ---------- closing ----------
  function close(sheet) {
    if (!sheet.open) return;
    if (!phone.matches || still.matches) { sheet.close(); return; }
    sheet.classList.add("is-closing");
    sheet.style.transform = "";
    setTimeout(() => { sheet.close(); sheet.classList.remove("is-closing"); }, 230);
  }
  for (const sheet of [details, editor, calendars]) {
    sheet.addEventListener("click", (e) => {
      const r = sheet.getBoundingClientRect();
      const outside = e.target === sheet && (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom);
      if (!e.target.closest("[data-close-dialog]") && !(outside && sheet.hasAttribute("data-light-dismiss"))) return;
      e.stopPropagation();  // ui.js would close it at once, without the move
      close(sheet);
    });
    const top = sheet.querySelector(".sheet-top");
    let pull = null;
    top.addEventListener("pointerdown", (e) => {
      if (!phone.matches || e.target.closest("button")) return;
      pull = { from: e.clientY, at: e.timeStamp, by: 0 };
      top.setPointerCapture?.(e.pointerId);
    });
    top.addEventListener("pointermove", (e) => {
      if (!pull) return;
      pull.by = Math.max(0, e.clientY - pull.from);
      sheet.style.transform = `translateY(${pull.by}px)`;
    });
    const drop = (e) => {
      if (!pull) return;
      const { by, at } = pull, typed = sheet.querySelector("form.is-touched");  // what was typed is lost only by the ✕
      pull = null;
      if (!typed && (by > 110 || (by > 24 && by / Math.max(1, e.timeStamp - at) > .5))) { close(sheet); return; }
      sheet.style.transition = "transform .2s";
      sheet.style.transform = "";
      setTimeout(() => { sheet.style.transition = ""; }, 200);
    };
    top.addEventListener("pointerup", drop);
    top.addEventListener("pointercancel", drop);
  }

  // ---------- the details of something in the calendar ----------
  cal.addEventListener("click", (e) => {
    const item = e.target.closest("[data-item]");
    if (!item) return;
    const day = item.closest("[data-label]").dataset;  // the same lecture is on many days, and the window says which one was pressed
    const body = details.querySelector(".sheet-body");
    body.replaceChildren(template(`item-${item.dataset.item}`));
    const line = body.querySelector("[data-day-line]"), change = body.querySelector("[data-edit]");
    if (line) line.textContent = day.label;
    if (change) change.dataset.day = day.date;
    details.showModal();
    body.scrollTop = 0;
  });
  details.addEventListener("click", (e) => {
    const change = e.target.closest("[data-edit]");
    if (!change) return;
    const values = JSON.parse(change.dataset.edit);
    details.close();
    open({ ...values, on: values.on || change.dataset.day }, change.dataset.title);
  });

  // Hiding, showing and deleting are small forms. They are sent without leaving the page, after the question if there is one.
  document.addEventListener("submit", async (e) => {
    const sent = e.target;
    if (!sent.hasAttribute("data-quiet") || e.defaultPrevented) return;  // ui.js stopped it, to ask first
    e.preventDefault();
    try {
      const answer = await Model.api(sent.action, { json: Object.fromEntries(new FormData(sent)) });
      Model.toast(answer.message);
      close(details);
      await Calendar.changed();
      if (calendars.open) fill();
    } catch (err) { Model.toast(why(err), "error"); }
  });

  // ---------- the form ----------
  const form = editor.querySelector("form"), fields = form.elements;
  const ending = form.querySelector("[data-ending]"), problem = form.querySelector(".sheet-error"), save = form.querySelector(".is-main");
  let id = 0, length = 60;  // which event is changed (0 is a new one), and how long it is, in minutes
  const minutes = (time) => Number(time.slice(0, 2)) * 60 + Number(time.slice(3, 5));
  const clock = (n) => {
    const m = Math.min(n, 23 * 60 + 59);
    return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
  };

  // Show only the rows that fit what was chosen. What is hidden is also disabled, so it isn't required and isn't sent.
  function fit() {
    const course = fields.calendar.value !== "mine", whole = fields.all_day.checked && !course;
    const repeats = !course && fields.repeat.value !== "none";
    const on = { mine: !course, course, hours: !whole, whole: whole && !repeats, repeats, ending: repeats && ending.value === "on" };
    for (const part of form.querySelectorAll("[data-for]")) {
      const shown = part.dataset.for.split(" ").some((name) => on[name]);
      part.hidden = !shown;
      for (const field of [part, ...part.querySelectorAll("input, select, textarea")]) if (field.name) field.disabled = !shown;
    }
  }
  form.addEventListener("input", () => form.classList.add("is-touched"));
  function open(values, title) {
    form.reset();
    form.classList.remove("is-touched");
    problem.hidden = true;
    id = values.id || 0;
    for (const [name, value] of Object.entries(values)) {
      const field = fields[name];
      if (!field) continue;
      if (field.type === "checkbox") field.checked = value;
      else field.value = value;
    }
    fields.starts.value ||= "10:00";
    fields.ends.value ||= "11:00";
    fields.until.value ||= fields.on.value;
    ending.value = values.repeat_until ? "on" : "";
    length = Math.max(15, minutes(fields.ends.value) - minutes(fields.starts.value));
    fields.calendar.disabled = !!id;  // an event stays in its calendar
    document.getElementById("editor-title").textContent = title;
    fit();
    editor.showModal();
    form.querySelector(".sheet-body").scrollTop = 0;
    if (!id) fields.title.focus();
  }
  // A new event. Without an hour it begins at the next whole one, on the day that is chosen in the calendar.
  function add(on = Calendar.page().dataset.day, from = Math.min(new Date().getHours() + 1, 22) * 60, to = from + 60) {
    open({ on, until: on, starts: clock(from), ends: clock(to) }, "אירוע חדש");
  }
  cal.addEventListener("click", (e) => { if (e.target.closest("[data-new]")) add(); });

  form.addEventListener("change", (e) => {
    const { name, value } = e.target;
    if (name === "starts" && value) fields.ends.value = clock(minutes(value) + length);  // the end moves with the beginning
    if (name === "ends" && value && minutes(value) > minutes(fields.starts.value)) length = minutes(value) - minutes(fields.starts.value);
    if (name === "on" && fields.until.value < value) fields.until.value = value;
    if (e.target === ending && value && !fields.repeat_until.value) {
      const day = new Date(`${fields.on.value}T12:00`);
      day.setMonth(day.getMonth() + 3);
      fields.repeat_until.value = day.toISOString().slice(0, 10);
    }
    fit();
  });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const { add: fresh } = fields.calendar.selectedOptions[0].dataset;
    save.disabled = true;
    problem.hidden = true;
    try {
      const answer = await Model.api(id ? fields.calendar.dataset.save.replace("/0", `/${id}`) : fresh,
        { json: { ...Object.fromEntries(new FormData(form)), view: Calendar.page().dataset.view } });
      close(editor);
      Model.toast(answer.message);
      await Calendar.changed(answer.url);
    } catch (err) {  // the window stays open, with everything that was written in it
      problem.textContent = why(err);
      problem.hidden = false;
      problem.scrollIntoView?.({ block: "nearest" });
    } finally { save.disabled = false; }
  });

  // ---------- which calendars show, and in what colour ----------
  const fill = () => calendars.querySelector(".sheet-body").replaceChildren(template("calendars-body"));
  cal.addEventListener("click", (e) => {
    if (!e.target.closest("[data-calendars]")) return;
    fill();
    calendars.showModal();
  });
  calendars.addEventListener("click", async (e) => {
    const choice = e.target.closest(".cal-choice"), name = e.target.closest("[data-calendar]");
    const palette = e.target.closest("[data-tones]"), tone = e.target.closest("[data-tone]");
    if (palette) {
      const row = choice.querySelector(".cal-tones");
      row.hidden = !row.hidden;
      palette.setAttribute("aria-expanded", String(!row.hidden));
    }
    if (!name && !tone) return;
    const change = { calendar: choice.querySelector("[data-calendar]").dataset.calendar };
    if (name) {
      change.shown = name.getAttribute("aria-checked") !== "true";
      name.setAttribute("aria-checked", String(change.shown));
    } else {
      change.color = tone.dataset.tone;
      choice.className = `cal-choice${change.color ? ` is-${change.color}` : ""}`;
      choice.querySelectorAll("[data-tone]").forEach((x) => x.setAttribute("aria-checked", String(x === tone)));
    }
    try {
      await Model.api(calendars.dataset.save, { json: change });
      await Calendar.changed();
    } catch (err) {
      Model.toast(why(err), "error");
      fill();  // as it is on the server
    }
  });

  Object.assign(Calendar, { add, editor });
})();
