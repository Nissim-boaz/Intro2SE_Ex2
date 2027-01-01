// Holding a finger on the hours of the calendar, like on the iPhone. On an empty place a new event begins there. An event of my own is
// lifted, and can be dragged to another hour or day, and the small circles at its ends make it longer or shorter.
// With a mouse nobody has to hold: a click on an empty place begins an event, dragging moves one, and its lower edge changes its length.
(function () {
  const { Calendar } = window;
  if (!Calendar) return;
  const cal = Calendar.el;
  const HOLD = 420;   // how long to hold, in milliseconds
  const STEP = 15;    // an event moves in steps of a quarter of an hour
  const DAY = 24 * 60;
  let press = null;   // a finger that may become a hold: { id, x, y, event, column, mouse, timer }
  let held = null;    // what is lifted: { ghost, source, column, was, from, to }. source is the event itself, or null in a new one
  let drag = null;    // the move itself: { id, part, offset, last }. part is "all", "start" or "end"
  let swallow = false, mouse = false, scrolling = 0;

  const clock = (n) => (n >= DAY ? "23:59" : `${String(Math.floor(n / 60)).padStart(2, "0")}:${String(n % 60).padStart(2, "0")}`);
  const snap = (n) => Math.round(n / STEP) * STEP;
  const between = (n, low, high) => Math.min(high, Math.max(low, n));
  const minuteAt = (column, y) => (y - column.getBoundingClientRect().top) / Calendar.hour() * 60;
  function columnAt(x) {
    const columns = [...Calendar.page().querySelectorAll(".cal-days:not(.is-beside) .cal-col")];
    return columns.find((c) => { const r = c.getBoundingClientRect(); return x >= r.left && x < r.right; }) || held.column;
  }

  // ---------- lifting and putting down ----------
  function raise(source, column, from, to) {
    drop();
    const ghost = source ? source.cloneNode(true) : document.createElement("button");
    if (!source) {
      ghost.type = "button";
      ghost.className = "cal-event";
      ghost.innerHTML = "<strong>אירוע חדש</strong><time></time>";
    }
    ghost.removeAttribute("data-item");
    ghost.removeAttribute("data-move");
    ghost.classList.add("is-held");
    ghost.style.setProperty("--lane", 0);
    ghost.style.setProperty("--lanes", 1);
    ghost.insertAdjacentHTML("beforeend", '<i class="cal-grab is-start"></i><i class="cal-grab is-end"></i>');
    column.append(ghost);
    source?.classList.add("is-away");
    held = { ghost, source, column, was: column.dataset.date, from, to, before: `${from}-${to}` };
    place();
  }
  function place() {
    held.ghost.style.setProperty("--top", held.from);
    held.ghost.style.setProperty("--len", held.to - held.from);
    held.ghost.querySelector("time").textContent = `${clock(held.from)}–${clock(held.to)}`;
  }
  function drop() {
    if (!held) return;
    held.ghost.remove();
    held.source?.classList.remove("is-away");
    held = null;
  }

  // ---------- dragging ----------
  function begin(id, part, y) {
    drag = { id, part, offset: minuteAt(held.column, y) - held.from, last: null };
    Calendar.holding = true;  // the page doesn't slide or scroll meanwhile
    scrolling = setInterval(nearEdge, 30);
    try { cal.setPointerCapture(id); } catch (_) {}
  }
  function stop() {
    clearInterval(scrolling);
    drag = null;
    Calendar.holding = false;
  }
  function follow(x, y) {
    drag.last = { x, y };
    const column = drag.part === "all" ? columnAt(x) : held.column, at = minuteAt(column, y);
    if (drag.part === "start") held.from = between(snap(at), 0, held.to - STEP);
    else if (drag.part === "end") held.to = between(snap(at), held.from + STEP, DAY);
    else {
      const length = held.to - held.from;
      held.from = between(snap(at - drag.offset), 0, DAY - length);
      held.to = held.from + length;
    }
    if (column !== held.column) {
      held.column = column;
      column.append(held.ghost);
    }
    place();
  }
  // Near the top or the bottom the hours scroll by themselves.
  function nearEdge() {
    if (!drag.last) return;
    const box = held.ghost.closest(".cal-scroll"), r = box.getBoundingClientRect(), { x, y } = drag.last;
    const by = y < r.top + 50 ? -9 : y > r.bottom - 110 ? 9 : 0;
    if (!by) return;
    box.scrollTop += by;
    follow(x, y);
  }

  function end(cancelled) {
    stop();
    noClick();
    if (cancelled) { drop(); return; }
    const { source, column, was, from, to, before } = held;
    if (!source) Calendar.add(column.dataset.date, from, to);  // it stays on the page until the window closes
    else if (was !== column.dataset.date || before !== `${from}-${to}`) save(source.dataset.move, { was, on: column.dataset.date, starts: clock(from), ends: clock(to) });
    else if (mouse) drop();  // a finger sees the circles now, and can change the length
  }
  async function save(url, json) {
    try {
      const answer = await Model.api(url, { json });
      Model.toast(answer.message);
      await Calendar.changed();
    } catch (err) {
      drop();
      Model.toast(err.status ? err.message : Calendar.NO_ANSWER, "error");
    }
  }

  // ---------- the finger, or the mouse ----------
  // The click that the browser adds after this isn't a click on what is under the finger.
  function noClick() {
    swallow = true;
    setTimeout(() => { swallow = false; }, 350);
  }
  const halfHour = (column, y) => between(Math.floor(minuteAt(column, y) / 30) * 30, 0, DAY - 60);
  // An event of my own, as it stands on the page
  function raiseOwn({ event, column }) {
    const from = Number(event.style.getPropertyValue("--top"));
    raise(event, column, from, from + Number(event.style.getPropertyValue("--len")));
  }
  function hold() {
    const { id, y, event, column } = press;
    press = null;
    if (event && !event.dataset.move) return;  // the hours of a course stay where they are
    navigator.vibrate?.(10);
    if (event) raiseOwn({ event, column });
    else raise(null, column, halfHour(column, y), halfHour(column, y) + 60);
    begin(id, "all", y);
  }

  cal.addEventListener("pointerdown", (e) => {
    mouse = e.pointerType === "mouse";
    if (!e.isPrimary) { forget(); return; }  // a second finger
    if (e.button || drag) return;
    const grab = e.target.closest(".cal-grab");
    if (e.target.closest(".is-held")) {
      begin(e.pointerId, !grab ? "all" : grab.classList.contains("is-start") ? "start" : "end", e.clientY);
      return;
    }
    if (held) {  // a touch in another place puts it down
      drop();
      noClick();
      return;
    }
    const column = e.target.closest(".cal-col");
    if (!column) return;
    press = { id: e.pointerId, x: e.clientX, y: e.clientY, event: e.target.closest(".cal-event"), column };
    if (!mouse) press.timer = setTimeout(hold, HOLD);
  });
  function forget() {
    clearTimeout(press?.timer);
    press = null;
  }
  cal.addEventListener("pointermove", (e) => {
    if (drag) {
      if (e.pointerId === drag.id) follow(e.clientX, e.clientY);
      return;
    }
    if (!press || e.pointerId !== press.id || Math.hypot(e.clientX - press.x, e.clientY - press.y) < (mouse ? 4 : 9)) return;
    const { id, y, event, column } = press;
    forget();  // a finger that moved is scrolling, or sliding to another page
    if (!mouse || !event?.dataset.move) return;
    const edge = event.getBoundingClientRect().bottom - y < 9;
    raiseOwn({ event, column });
    begin(id, edge ? "end" : "all", y);
    follow(e.clientX, e.clientY);
  });
  const lift = (e) => {
    forget();
    if (drag && e.pointerId === drag.id) end(e.type === "pointercancel");
  };
  cal.addEventListener("pointerup", lift);
  cal.addEventListener("pointercancel", lift);
  cal.addEventListener("click", (e) => {
    if (swallow) { e.preventDefault(); e.stopPropagation(); return; }
    const column = e.target.closest(".cal-col");
    if (!mouse || !column || e.target.closest(".cal-event")) return;
    const from = halfHour(column, e.clientY);
    raise(null, column, from, from + 60);
    Calendar.add(column.dataset.date, from, from + 60);
  }, true);
  // While something is dragged the page must not scroll, and Android opens a menu after a long press
  cal.addEventListener("touchmove", (e) => { if (Calendar.holding && e.cancelable) e.preventDefault(); }, { passive: false });
  cal.addEventListener("touchend", (e) => { if (swallow && e.cancelable) e.preventDefault(); }, { passive: false });
  cal.addEventListener("contextmenu", (e) => { if (!mouse && e.target.closest(".cal-col")) e.preventDefault(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && held && !drag) drop(); });
  Calendar.editor.addEventListener("close", drop);
  cal.addEventListener("calendar:shown", () => { held = null; stop(); forget(); });
})();
