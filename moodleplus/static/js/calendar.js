// The calendar: moving between its pages like in the calendar of the iPhone. Each page (a day, a week, a month, a year, a list) is a
// piece of HTML that the server builds (?part=1). The next page and the previous one are brought ahead of time, so they are already
// there when the finger moves. What opens in windows is in calendar_sheets.js, and holding and dragging events is in calendar_hold.js.
(function () {
  const cal = document.querySelector("[data-cal]");
  if (!cal) return;
  const path = location.pathname;
  const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const wide = window.matchMedia("(min-width: 820px)");
  const SLIDE = still ? 0 : 330;  // how long a page slides, like in the CSS
  const NO_ANSWER = "אין חיבור לאתר. נסה שוב";

  let page = cal.querySelector(".cal-page");
  const view = () => page.dataset.view;
  const hasHours = (p) => p.dataset.view === "day" || p.dataset.view === "week";
  const scroller = () => page.querySelector(".cal-scroll");
  const address = (name, day) => `${path}?view=${name}&day=${day}`;
  let here = view() === "list" ? path + location.search : address(view(), page.dataset.day);  // the address of the page on the screen
  const hour = () => parseFloat(getComputedStyle(cal).getPropertyValue("--hour")) || 54;  // the height of one hour, in pixels

  const field = cal.querySelector(".cal-search [name=q]");

  // ---------- pages from the server ----------
  const kept = new Map();  // address -> when it was asked for, and a promise of the page
  async function ask(url) {
    const box = document.createElement("template");
    try {
      const answer = await fetch(`${url}${url.includes("?") ? "&" : "?"}part=1`, { credentials: "same-origin" });
      box.innerHTML = await answer.text();
    } catch (_) { throw new Error(NO_ANSWER); }
    const found = box.content.querySelector(".cal-page");
    if (!found) throw new Error("not a page of the calendar");  // after signing out, for example
    return found;
  }
  // A page by its address: a copy of the one that was kept, or from the server.
  function bring(url) {
    let known = kept.get(url);
    if (!known || Date.now() - known.at > 60000) {
      known = { at: Date.now(), page: ask(url) };
      known.page.catch(() => kept.delete(url));
      kept.set(url, known);
      if (kept.size > 20) kept.delete(kept.keys().next().value);  // the oldest
    }
    return known.page.then((found) => found.cloneNode(true));
  }
  // Without a connection the page stays as it was. Any other trouble opens the address like an ordinary link, and the server says what is wrong.
  function failed(err, url) {
    if (err.message === NO_ANSWER) Model.toast(NO_ANSWER, "error");
    else location.href = url;
  }

  // ---------- sliding ----------
  // Put the parts of another page beside the same parts of this one. side is 1 for a later page, which in Hebrew is on the left.
  function beside(next, side) {
    alone();
    for (const part of page.querySelectorAll("[data-lane]")) {
      const twin = next.querySelector(`[data-lane="${part.dataset.lane}"]`);
      if (!twin) continue;
      if (part.dataset.week && part.dataset.week === twin.dataset.week) {  // another day of the same week: only the hours move
        part.classList.add("is-staying");
        continue;
      }
      const copy = twin.cloneNode(true);
      copy.classList.add("is-beside");
      copy.style.setProperty("--side", side);
      part.after(copy);
    }
  }
  function alone() {
    page.querySelectorAll(".is-beside").forEach((x) => x.remove());
    page.querySelectorAll(".is-staying").forEach((x) => x.classList.remove("is-staying"));
  }
  const slide = (x) => cal.style.setProperty("--slide", `${x}px`);
  let hurry = null;  // ends the slide at once, when another finger already wants to go on
  // Let the parts go to their place: to the page beside (side 1 or -1), or back (0).
  function release(side) {
    cal.classList.add("is-sliding");
    void cal.offsetWidth;  // the browser has to see where the move begins
    cal.style.setProperty("--turn", side);
    slide(0);
    return new Promise((done) => { hurry = done; setTimeout(done, SLIDE); });
  }
  function rest() {
    cal.classList.remove("is-sliding");
    cal.style.removeProperty("--slide");
    cal.style.removeProperty("--turn");
    alone();
  }

  // ---------- showing another page ----------
  let busy = false, waiting = null, ahead = 0;
  // What a page is about: its day, its week, its month or its year. Seven days bring the same week.
  const period = (p) => (p.dataset.view === "week" ? p.querySelector("[data-week]").dataset.week
    : p.dataset.day.slice(0, { day: 10, month: 7, year: 4 }[p.dataset.view]));
  // On which side another page is: 1 is later, -1 is earlier, and 0 is another kind of page, or the same one.
  function sideOf(next) {
    if (next.dataset.view !== view() || view() === "list" || period(next) === period(page)) return 0;
    return next.dataset.day > page.dataset.day ? 1 : -1;
  }

  // Go to a page of the calendar. past: "push" adds it to the history of the browser, and "keep" leaves the history alone.
  async function go(url, past) {
    if (busy) { waiting = [url, past]; return; }
    busy = true;
    try {
      const next = await bring(url), side = sideOf(next);
      if (side && SLIDE) {
        beside(next, side);
        await release(side);
      }
      show(next, url, past);
    } catch (err) {
      rest();
      failed(err, url);
    }
    await free();
  }
  // The page is in its place. What was asked for meanwhile comes now.
  function free() {
    busy = false;
    if (!waiting) return;
    const [url, past] = waiting;
    waiting = null;
    return go(url, past);
  }

  const CLOSER = ["list", "year", "month", "week", "day"];  // a day is the closest look, and going to it is like coming nearer
  function show(next, url, past) {
    const old = page, from = scroller(), top = from.scrollTop, edge = from.getBoundingClientRect().top;
    const arrow = [...old.querySelectorAll(".cal-move a")].indexOf(document.activeElement);
    const same = old.dataset.view === next.dataset.view && (view() === "list" ? here === url : period(old) === period(next));
    const nearer = CLOSER.indexOf(next.dataset.view) - CLOSER.indexOf(old.dataset.view);
    if (nearer) next.classList.add(nearer > 0 ? "is-in" : "is-out");
    rest();
    old.replaceWith(next);
    page = next;
    here = view() === "list" ? url : address(view(), page.dataset.day);
    cal.dataset.view = view();
    cal.classList.remove("is-searching");
    if (document.activeElement !== field) field.value = new URLSearchParams(here.split("?")[1]).get("q") || "";
    // The hours stay where they were on the screen, also when the row above them has another height
    if (hasHours(old) && hasHours(next)) scroller().scrollTop = top + scroller().getBoundingClientRect().top - edge;
    else if (same) scroller().scrollTop = top;
    else if (hasHours(next)) toHour();
    if (arrow >= 0) page.querySelectorAll(".cal-move a")[arrow]?.focus({ preventScroll: true });
    if (past === "push") history.pushState({ page: here }, "", here);
    else if (past !== "keep") history.replaceState({ page: here }, "", here);
    settle();
  }

  // What goes with the page that is shown: the switch below, the line of the present time, and the pages on both sides.
  function settle() {
    cal.querySelectorAll("[data-to-view]").forEach((link, i) => {
      link.href = address(link.dataset.toView, page.dataset.day);
      if (link.dataset.toView === view()) {
        link.setAttribute("aria-current", "page");
        link.parentElement.style.setProperty("--at", i);
      } else link.removeAttribute("aria-current");
    });
    cal.querySelectorAll("[data-today-btn]").forEach((link) => { link.href = `${path}?view=${view()}`; });
    cal.querySelector("[data-say]").textContent = page.querySelector(".cal-title").textContent;
    if (view() !== "list") document.cookie = `calendar_view=${view()}; path=${path}; max-age=31536000; samesite=lax`;
    now();
    clearTimeout(ahead);
    ahead = setTimeout(() => [page.dataset.next, page.dataset.previous].forEach((url) => url && bring(url).catch(() => {})), 300);
    cal.dispatchEvent(new Event("calendar:shown"));
  }

  // The same page again, after something in it changed. With an address, go there.
  function changed(url) {
    kept.clear();
    return go(url || here);
  }

  // ---------- the present time ----------
  const two = (n) => String(n).padStart(2, "0");
  let today = new Date().toDateString();
  function now() {
    const time = new Date(), minutes = time.getHours() * 60 + time.getMinutes();
    if (time.toDateString() !== today) {  // it was open over midnight
      today = time.toDateString();
      changed();
    }
    page.querySelectorAll(".cal-now, .cal-now-here").forEach((x) => x.remove());
    const column = page.querySelector(".cal-col.is-today");
    page.querySelectorAll(".cal-hours span").forEach((label, h) => label.classList.toggle("is-covered", !!column && Math.abs(h * 60 - minutes) < 11));
    if (!column) return;
    column.insertAdjacentHTML("beforeend", `<i class="cal-now-here" style="--top:${minutes}"></i>`);
    page.querySelector(".cal-grid").insertAdjacentHTML("beforeend",
      `<div class="cal-now" style="--top:${minutes}" aria-hidden="true"><b>${two(time.getHours())}:${two(time.getMinutes())}</b></div>`);
  }
  // Scroll to the present time, or to the first event when today isn't on the page.
  function toHour(behavior) {
    const box = scroller(), time = new Date();
    const top = page.querySelector(".cal-col.is-today") ? (time.getHours() + time.getMinutes() / 60) * hour() - box.clientHeight * .35
      : page.dataset.opens * hour() - 8;
    if (behavior) box.scrollTo({ top: Math.max(0, top), behavior });
    else box.scrollTop = Math.max(0, top);
  }
  setInterval(now, 20000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) now(); });

  // ---------- links, and the days of the month ----------
  // A tap on a day of the month lists it below, and another tap opens it. On a computer the day opens at once.
  function choose(cell) {
    page.querySelectorAll(".cal-cell[aria-current]").forEach((x) => x.removeAttribute("aria-current"));
    cell.setAttribute("aria-current", "date");
    page.querySelectorAll(".cal-agenda").forEach((x) => { x.hidden = x.dataset.date !== cell.dataset.date; });
    page.dataset.day = cell.dataset.date;
    here = address("month", cell.dataset.date);
    history.replaceState({ page: here }, "", here);
    settle();
  }
  // "Today" when today is already on the page: back to the present hour, or to the top.
  function backToToday() {
    const cell = page.querySelector(".cal-cell.is-today:not(.is-outside)"), { day, today } = page.dataset;
    const shown = { list: !here.includes("q="), year: day.slice(0, 4) === today.slice(0, 4), month: cell }[view()] ?? page.querySelector(".cal-col.is-today");
    if (!shown) return false;
    if (hasHours(page)) toHour("smooth");
    else scroller().scrollTo({ top: 0, behavior: "smooth" });
    if (cell) choose(cell);
    return true;
  }

  cal.addEventListener("click", async (e) => {
    const link = e.target.closest("a[href]");
    if (!link || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || new URL(link.href).pathname !== path) return;
    e.preventDefault();
    const url = link.getAttribute("href"), cell = link.closest(".cal-cell");
    if (link.matches("[data-search]")) return startSearch();
    if (link.matches("[data-search-end]")) return endSearch();
    if (link.matches("[data-later]")) return more(link, url);
    if (link.matches("[data-today-btn]") && backToToday()) return;
    if (cell && !wide.matches && !cell.matches(".is-outside, [aria-current]")) return choose(cell);
    from(cell || link.closest(".cal-small"));
    await go(url, new URL(link.href).searchParams.get("view") === view() ? undefined : "push");
  });
  // A day or a month that was pressed grows from its own place.
  function from(pressed) {
    if (!pressed) { cal.style.removeProperty("--from"); return; }
    const r = pressed.getBoundingClientRect(), box = scroller().getBoundingClientRect();
    cal.style.setProperty("--from", `${r.left + r.width / 2 - box.left}px ${r.top + r.height / 2 - box.top}px`);
  }
  // The list goes on: the next days come after the ones that are there.
  async function more(link, url) {
    try {
      const next = await bring(url);
      next.querySelectorAll("template[id^=item-]").forEach((x) => { if (!page.querySelector(`#${x.id}`)) page.append(x); });
      link.replaceWith(...next.querySelector(".cal-results").children);
    } catch (err) { failed(err, url); }
  }

  // ---------- the finger: sideways to the next page ----------
  let swipe = null, swallow = false, finger = null, moving = null;
  // Another week, from the strip of days. The server takes any date, so it is enough to count seven days.
  function weekAway(side) {
    const day = new Date(`${page.dataset.day}T12:00`);
    day.setDate(day.getDate() + 7 * side);
    return address("day", `${day.getFullYear()}-${two(day.getMonth() + 1)}-${two(day.getDate())}`);
  }
  const neighbour = (side) => (swipe.byWeek ? weekAway(side) : side > 0 ? page.dataset.next : page.dataset.previous);

  cal.addEventListener("pointerdown", async (e) => {
    if (!e.isPrimary || e.pointerType === "mouse") return;
    const strip = e.target.closest(".cal-strip-window"), area = strip || e.target.closest("[data-swipe]");
    if (!area) return;
    const width = area.clientWidth;
    finger = e.pointerId;
    swipe = null;
    if (busy) {  // a quick swipe after another: the page that is still sliding goes to its place at once
      if (!moving) return;
      try { cal.setPointerCapture(e.pointerId); } catch (_) {}  // what was touched is about to leave the page
      hurry();
      await moving;
      if (busy || finger !== e.pointerId) return;
    }
    swipe = { id: e.pointerId, x: e.clientX, y: e.clientY, at: e.timeStamp, dx: 0, side: 0, speed: 0, width, byWeek: strip && view() === "day" };
    if (swipe.byWeek) [1, -1].forEach((side) => bring(neighbour(side)).catch(() => {}));
  });
  cal.addEventListener("pointermove", (e) => {
    if (!swipe || e.pointerId !== swipe.id) return;
    if (Calendar.holding) { swipe = null; return; }
    const dx = e.clientX - swipe.x;
    if (!swipe.on) {
      const dy = e.clientY - swipe.y;
      if (Math.hypot(dx, dy) < 9) return;
      if (Math.abs(dx) < 1.2 * Math.abs(dy)) { swipe = null; return; }  // up and down is for the browser
      swipe.on = true;
      swipe.x = e.clientX;  // the page starts to move from here, without a jump
      return;
    }
    const side = Math.sign(dx);
    if (side && side !== swipe.side) {
      const mine = swipe;
      Object.assign(mine, { side, next: null, url: neighbour(side) });
      alone();
      bring(mine.url).then((next) => { if (swipe === mine && mine.side === side) { mine.next = next; beside(next, side); } }, () => {});
    }
    swipe.speed = .6 * ((dx - swipe.dx) / Math.max(1, e.timeStamp - swipe.at)) + .4 * swipe.speed;
    Object.assign(swipe, { dx, at: e.timeStamp });
    slide(dx);
  });
  function lift(e) {
    finger = null;
    if (!swipe || e.pointerId !== swipe.id) return;
    const { on, side, dx, at, width, url, next } = swipe, speed = e.timeStamp - at < 90 ? swipe.speed : 0;  // it may have stopped before
    swipe = null;
    if (!on) return;
    swallow = true;  // a click that comes after the move isn't a click
    setTimeout(() => { swallow = false; }, 350);
    const far = e.type === "pointerup" && side && (Math.abs(dx) > width * .35 || speed * side > .3);
    moving = turn(far ? side : 0, url, next).finally(() => { moving = null; });
  }
  // The finger let go: on to the page on this side, or back to the one that was (0).
  async function turn(side, url, next) {
    busy = true;
    try {
      const [found] = await Promise.all([side && (next || bring(url)), release(side)]);
      if (found) show(found, url);
      else rest();
    } catch (err) {
      await release(0);
      rest();
      failed(err, url);
    }
    free();
  }
  cal.addEventListener("pointerup", lift);
  cal.addEventListener("pointercancel", lift);
  cal.addEventListener("click", (e) => { if (swallow) { e.preventDefault(); e.stopPropagation(); } }, true);

  // ---------- two fingers: the hours get taller or shorter ----------
  let pinch = null;
  const spread = (e) => Math.max(40, Math.abs(e.touches[0].clientY - e.touches[1].clientY));
  cal.addEventListener("touchstart", (e) => {
    const box = e.target.closest(".cal-scroll");
    if (e.touches.length !== 2 || !box || !hasHours(page)) return;
    if (swipe) { swipe = null; rest(); }
    const middle = (e.touches[0].clientY + e.touches[1].clientY) / 2 - box.getBoundingClientRect().top;
    pinch = { spread: spread(e), hour: hour(), box, middle, at: (box.scrollTop + middle) / hour() };
  }, { passive: true });
  cal.addEventListener("touchmove", (e) => {
    if (!pinch || e.touches.length !== 2) return;
    if (e.cancelable) e.preventDefault();
    const height = Math.round(Math.min(130, Math.max(32, pinch.hour * spread(e) / pinch.spread)));
    cal.style.setProperty("--hour", `${height}px`);
    pinch.box.scrollTop = pinch.at * height - pinch.middle;  // the hour between the fingers stays between them
  }, { passive: false });
  const unpinch = () => {
    if (!pinch) return;
    pinch = null;
    try { localStorage.setItem("moodleplus.calendar.hour", String(hour())); } catch (_) {}
  };
  cal.addEventListener("touchend", unpinch);
  cal.addEventListener("touchcancel", unpinch);

  // ---------- search ----------
  let typing = 0, began = false;  // began: the search was opened from another page, and "back" returns to it
  function startSearch() {
    cal.classList.add("is-searching");
    field.value = "";
    field.focus();  // right away, or a phone doesn't open its keyboard
    began = true;
    return go(`${path}?view=list`, "push");
  }
  function endSearch() {
    clearTimeout(typing);
    field.blur();
    if (!began) return go(path);
    began = false;
    history.back();
  }
  field.addEventListener("input", () => {
    clearTimeout(typing);
    typing = setTimeout(() => go(`${path}?view=list${field.value.trim() ? `&q=${encodeURIComponent(field.value.trim())}` : ""}`), 220);
  });
  field.form.addEventListener("submit", (e) => { e.preventDefault(); field.blur(); });

  // ---------- the keyboard, and the buttons of the browser ----------
  document.addEventListener("keydown", (e) => {
    if (e.altKey || e.ctrlKey || e.metaKey || document.querySelector("dialog[open]") || e.target.closest?.("input, select, textarea")) return;
    const url = { ArrowLeft: page.dataset.next, ArrowRight: page.dataset.previous }[e.key];
    if (url) { e.preventDefault(); go(url); }
  });
  window.addEventListener("popstate", (e) => go(e.state?.page || path + location.search, "keep"));
  window.addEventListener("pageshow", (e) => { if (e.persisted) changed(); });  // back from another page: something may have changed there

  // ---------- starting ----------
  const Calendar = (window.Calendar = { el: cal, page: () => page, go, changed, hour, holding: false, NO_ANSWER });
  try {
    const saved = parseFloat(localStorage.getItem("moodleplus.calendar.hour"));
    if (saved >= 32 && saved <= 130) cal.style.setProperty("--hour", `${saved}px`);
  } catch (_) {}
  history.replaceState({ page: here }, "");  // the address in the bar stays short, and "back" still returns to this very page
  if (hasHours(page)) toHour();
  settle();
})();
