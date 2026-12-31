// Recordings: cards on the course page and the recording page.
// - chapter / transcript click seeks the player (like YouTube)
// - cards show the video length once the file's metadata loads
// - while a recording is processing, its status is polled: the progress bar moves, and the page reloads when the status changes
// - a recording is uploaded in pieces, and continues from the same place after a dropped connection
(function () {
  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-seek]");
    if (!btn) return;
    const rec = btn.closest(".recording");
    const player = rec && rec.querySelector(".player video, .player audio");
    if (!player) return;
    player.currentTime = Number(btn.dataset.seek);
    player.play().catch(() => {});
    player.scrollIntoView({ behavior: "smooth", block: "center" });
  });

  const fmt = (sec) => {
    sec = Math.round(sec);
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    const mm = h ? String(m).padStart(2, "0") : String(m);
    return (h ? h + ":" : "") + mm + ":" + String(s).padStart(2, "0");
  };
  document.querySelectorAll("[data-thumb]").forEach((media) => {
    const badge = media.closest(".rec-card")?.querySelector("[data-duration]");
    const show = () => {
      if (badge && isFinite(media.duration) && media.duration > 0) {
        badge.textContent = fmt(media.duration);
        badge.hidden = false;
      }
    };
    if (media.readyState >= 1) show();
    else media.addEventListener("loadedmetadata", show, { once: true });
  });
  // thumbnails on the course page: load a video's first frame only when its card comes into view
  const lazy = [...document.querySelectorAll("[data-thumb][data-src]")];
  const load = (media) => { media.preload = "metadata"; media.src = media.dataset.src; delete media.dataset.src; };
  if ("IntersectionObserver" in window) {
    const seen = new IntersectionObserver((entries) => entries.forEach((e) => {
      if (e.isIntersecting) { seen.unobserve(e.target); load(e.target); }
    }), { rootMargin: "200px" });
    lazy.forEach((m) => seen.observe(m));
  } else {
    lazy.forEach(load);
  }

  // ---------- edit mode (lecturer) ----------
  const editForm = document.getElementById("rec-edit");
  if (editForm) {
    // the live "save" button listens to input events; adding/removing rows must tell it too
    const changed = () => editForm.dispatchEvent(new Event("input", { bubbles: true }));
    const player = document.querySelector(".player video, .player audio");

    editForm.addEventListener("click", (e) => {
      const add = e.target.closest("[data-add-row]");
      if (add) {
        const tpl = document.getElementById("tpl-" + add.dataset.addRow);
        add.insertAdjacentHTML("beforebegin", tpl.innerHTML);
        const row = add.previousElementSibling;
        if (add.dataset.addRow === "chapter" && player) row.querySelector(".time-input").value = fmt(player.currentTime || 0);
        row.querySelector('input[type="text"]:not(.time-input)')?.focus();
        changed();
        return;
      }
      const remove = e.target.closest("[data-remove-row]");
      if (remove) { remove.closest(".edit-row").remove(); changed(); return; }
      const take = e.target.closest("[data-take-time]");
      if (take && player) {
        take.closest(".edit-row").querySelector(".time-input").value = fmt(player.currentTime || 0);
        changed();
      }
    });

    // transcript boxes grow with their text
    const grow = (ta) => { ta.style.height = "auto"; ta.style.height = ta.scrollHeight + "px"; };
    editForm.querySelectorAll(".seg-row textarea").forEach(grow);
    editForm.addEventListener("input", (e) => { if (e.target.matches(".seg-row textarea")) grow(e.target); });

    // don't lose edits by navigating away by mistake
    let submitting = false;
    editForm.addEventListener("submit", () => { submitting = true; });
    window.addEventListener("beforeunload", (e) => {
      const save = editForm.querySelector("button:not([type=button])");
      if (!submitting && save && !save.disabled) { e.preventDefault(); e.returnValue = ""; }
    });
  }

  const upload = document.getElementById("upload-form");
  if (upload) {
    const dialog = upload.closest("dialog");
    const btn = document.getElementById("upload-btn");
    const box = document.getElementById("upload-progress");
    const bar = box.querySelector("progress"), text = box.querySelector("p");
    let current = null; // the upload that is running now: { token, stopped, xhr, wake }

    const setBusy = (busy) => {
      btn.disabled = busy;
      btn.textContent = busy ? "מעלה…" : "העלה";
      upload.elements.title.disabled = upload.elements.file.disabled = busy;
      document.getElementById("upload-hint").hidden = busy;
      box.hidden = !busy;
    };
    const stop = () => { // the server keeps what arrived only if the page was closed, not if the lecturer cancelled
      if (!current) return;
      current.stopped = true;
      if (current.xhr) current.xhr.abort();
      if (current.wake) current.wake();
      if (current.token) Model.api("/api/recording-uploads/" + current.token, { method: "DELETE" }).catch(() => {});
      current = null;
      setBusy(false);
    };
    document.getElementById("upload-cancel").addEventListener("click", () => {
      if (current && !confirm("לבטל את ההעלאה?")) return;
      stop();
      dialog.close();
    });
    dialog.addEventListener("cancel", (e) => { if (current) e.preventDefault(); }); // Esc doesn't lose an upload
    window.addEventListener("beforeunload", (e) => { if (current) { e.preventDefault(); e.returnValue = ""; } });

    upload.addEventListener("submit", async (e) => {
      e.preventDefault();
      const file = upload.elements.file.files[0];
      if (!file || current) return;
      const run = (current = { token: "", stopped: false, xhr: null, wake: null });
      bar.value = 0;
      text.textContent = "מתחיל…";
      setBusy(true);
      try {
        const url = await sendRecording(file, upload.elements.title.value, upload.dataset.uploadsUrl, run, (message, percent) => {
          text.textContent = message;
          if (percent !== undefined) bar.value = percent;
        });
        if (run.stopped) return;
        current = null; // before leaving the page, so beforeunload doesn't ask
        location.href = url;
      } catch (err) {
        if (run.stopped) return;
        current = null;
        setBusy(false);
        Model.toast(err.message, "error");
      }
    });
  }

  // Send a file piece by piece. A failed piece is tried again for as long as it takes, after asking the server how much
  // arrived. Only an answer that says the upload can't continue (not signed in, not allowed, no space) ends it.
  async function sendRecording(file, title, startUrl, run, show) {
    const up = await persist(() => Model.api(startUrl, { json: {
      title, filename: file.name, mime: file.type, size: file.size, modified: String(file.lastModified),
    } }));
    if (run.stopped) return "";
    run.token = up.token;
    const url = "/api/recording-uploads/" + up.token;
    const startedAt = Date.now(), startedFrom = up.received;
    let received = up.received;
    const report = (bytes) => {
      const speed = (bytes - startedFrom) / Math.max(1, (Date.now() - startedAt) / 1000);
      const left = speed > 0 && Date.now() - startedAt > 5000 ? ", " + leftText((file.size - bytes) / speed) : "";
      show(`הועלו ${Math.floor(100 * bytes / file.size)}% (${size(bytes)} מתוך ${size(file.size)})${left}`, 100 * bytes / file.size);
    };
    report(received);
    let dropped = false;
    while (received < file.size && !run.stopped) {
      await persist(async () => {
        if (dropped) received = (await Model.api(url)).received;
        dropped = true; // stays true if the next lines throw
        if (received < file.size) {
          const at = received;
          received = await sendPiece(`${url}?at=${at}`, file.slice(at, at + up.piece), run, (sent) => report(at + sent));
        }
        dropped = false;
      });
      if (!run.stopped) report(received);
    }
    if (run.stopped) return "";
    show("ההעלאה הסתיימה, רגע…", 100);
    return (await persist(() => Model.api(url + "/finish", { method: "POST" }), false)).url;

    // Do `action` until it works, waiting longer after each failure (up to 15 seconds).
    // 409: the pieces don't match what the server has. Asking it again helps while sending, but not when finishing.
    async function persist(action, retryConflict = true) {
      for (let tries = 0; ; tries++) {
        try {
          return await action();
        } catch (err) {
          const temporary = !err.status || err.status >= 500 || [408, 429].includes(err.status) || (err.status === 409 && retryConflict);
          if (run.stopped || !temporary) throw err;
          show("החיבור נקטע. ההעלאה תמשיך לבד מאותו מקום…");
          await new Promise((resolve) => { run.wake = resolve; setTimeout(resolve, Math.min(15000, 1000 * 2 ** tries)); });
          if (run.stopped) throw err;
        }
      }
    }
  }

  // One piece. XMLHttpRequest and not fetch, because only it reports how much was sent.
  function sendPiece(url, blob, run, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = (run.xhr = new XMLHttpRequest());
      const fail = (status, message) => reject(Object.assign(new Error(message || "ההעלאה נכשלה"), { status }));
      xhr.open("PUT", url);
      xhr.timeout = 10 * 60 * 1000;
      xhr.upload.onprogress = (e) => onProgress(e.loaded);
      xhr.onload = () => {
        let data = {};
        try { data = JSON.parse(xhr.responseText); } catch (_) {}
        if (xhr.status === 200 && data.ok) resolve(data.received);
        else fail(xhr.status, data.error);
      };
      xhr.onerror = xhr.ontimeout = xhr.onabort = () => fail(0);
      xhr.send(blob);
    });
  }
  function size(bytes) {
    return bytes >= 1e9 ? (bytes / 1e9).toFixed(1) + " GB" : Math.round(bytes / 1e6) + " MB";
  }
  function leftText(seconds) {
    const minutes = Math.round(seconds / 60);
    return minutes < 1 ? "נשארה פחות מדקה" : minutes === 1 ? "נשארה בערך דקה" : `נשארו בערך ${minutes} דקות`;
  }

  // private feedback is written in the background: reload once it is ready
  const fbPending = document.querySelector("[data-feedback-pending]");
  if (fbPending) {
    const poll = async () => {
      try {
        const d = await Model.api(fbPending.dataset.feedbackUrl);
        if (d.status !== "pending") { location.hash = "feedback"; location.reload(); return; }
      } catch (_) {}
      setTimeout(poll, 4000);
    };
    setTimeout(poll, 4000);
  }

  const pending = [...document.querySelectorAll("[data-processing][data-status-url]")];
  if (!pending.length) return;
  async function check() {
    for (const el of pending) {
      try {
        const d = await Model.api(el.dataset.statusUrl);
        if (d.status !== el.dataset.status) {
          location.reload();
          return;
        }
        const bar = el.querySelector("[data-progress-bar]");
        if (bar && d.progress != null) {
          bar.hidden = false;
          bar.value = d.progress;
          el.querySelector("[data-progress-text]").textContent = `, ${d.progress}% הושלמו`;
        }
      } catch (_) {}
    }
    setTimeout(check, 5000);
  }
  setTimeout(check, 5000);
})();
