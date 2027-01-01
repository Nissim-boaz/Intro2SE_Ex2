// Pictures, videos and documents in the chat: the "+" menu, the tray of files that wait to be sent, how files look
// inside a message, and a picture or a video on the whole screen. chat.js uses it through Model.chatFiles.
(function () {
  const root = document.getElementById("chat-root");
  if (!root) return;
  const esc = Model.escape;
  const MAX_FILES = Number(root.dataset.maxFiles);
  const MAX_BYTES = Number(root.dataset.maxBytes);
  const MAX_VIDEO = Number(root.dataset.maxVideo);
  const VIDEOS = root.dataset.videos.split(",");
  const SIDE = Number(root.dataset.pictureSide);
  const MB = 1024 * 1024;

  const composer = document.getElementById("composer");
  const input = document.getElementById("chat-input");
  const photosInput = document.getElementById("chat-photos");
  const documentsInput = document.getElementById("chat-documents");
  const endings = documentsInput.accept.split(",");

  // ---------- files inside a message ----------
  const urlOf = (m, f) => `/api/messages/${m.id}/files/${f.id}`;
  const endingOf = (name) => (name.match(/\.[^.]+$/) || [""])[0].toLowerCase();
  const sizeText = (bytes) => bytes >= MB ? `${(bytes / MB).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;

  const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
  const PLAY = '<span class="play-mark" aria-hidden="true"><svg viewBox="0 0 24 24" width="22" height="22"><path d="M8 5.2v13.6a.8.8 0 0 0 1.2.7l11-6.8a.8.8 0 0 0 0-1.4l-11-6.8a.8.8 0 0 0-1.2.7Z" fill="currentColor"/></svg></span>';

  // Up to four pictures and videos side by side ("+3" on the last one when there are more), and then the documents.
  function html(m) {
    const photos = m.files.filter((f) => f.image || f.video);
    const documents = m.files.filter((f) => !f.image && !f.video);
    const shown = photos.slice(0, 4);
    const hiddenCount = photos.length - shown.length;
    const tiles = shown.map((f, i) => {
      // one picture keeps its own shape, but a very long or a very wide one is cropped
      const ratio = photos.length === 1 ? Math.min(1.9, Math.max(0.75, f.width / f.height)) : photos.length === 3 && i === 0 ? 2 : 1;
      const more = hiddenCount && i === shown.length - 1 ? `<span class="photo-more">+${hiddenCount}</span>` : "";
      const film = f.video ? (more ? "" : PLAY) + `<span class="video-time" dir="ltr">${clock(f.seconds)}</span>` : "";
      return `<button type="button" class="photo" data-photo="${f.id}" style="aspect-ratio:${ratio.toFixed(3)}" aria-label="${f.video ? "הפעל סרטון" : "הצג תמונה"}"><img src="${urlOf(m, f)}${f.video ? "/poster" : ""}" loading="lazy" alt="">${film}${more}</button>`;
    }).join("");
    const grid = photos.length ? `<div class="photos${photos.length > 1 ? " many" : ""}${photos.length === 3 ? " three" : ""}">${tiles}</div>` : "";
    return grid + documents.map((f) => {
      const ending = endingOf(f.name);
      // a PDF opens in a new tab, anything else is downloaded
      const how = ending === ".pdf" ? 'target="_blank" rel="noopener"' : "download";
      return `<a class="doc" href="${urlOf(m, f)}" ${how}>
          <span class="doc-kind" aria-hidden="true">${esc(ending.slice(1))}</span>
          <span class="doc-text"><span class="doc-name" dir="auto">${esc(f.name)}</span><span class="doc-size" dir="ltr">${sizeText(f.size)}</span></span>
        </a>`;
    }).join("");
  }

  // ---------- the tray: files that were chosen and not sent yet ----------
  const box = document.getElementById("composer-files");
  const tray = document.getElementById("file-tray");
  const progress = document.getElementById("tray-progress");
  const anon = document.getElementById("anon-toggle");
  const anonNote = document.getElementById("file-anon-note");
  let items = [];   // { file, image, video, preview, ready }: ready is a promise of the file as it will be sent
  let onChange = () => {};

  const isPicture = (file) => (file.type.startsWith("image/") && file.type !== "image/svg+xml") || /\.hei[cf]$/i.test(file.name);

  const isVideo = (file) => file.type.startsWith("video/") || VIDEOS.includes(endingOf(file.name));

  // Draw the tray again, and tell chat.js, which wakes up the send button.
  function render() {
    tray.innerHTML = items.map((item, i) => `
      <li class="${item.preview ? "tray-photo" : "tray-doc"}">
        ${item.video ? `<video src="${item.preview}#t=0.1" muted playsinline preload="metadata" aria-label="${esc(item.file.name)}"></video>${PLAY}`
          : item.image ? `<img src="${item.preview}" alt="${esc(item.file.name)}">`
                     : `<span class="doc-kind" aria-hidden="true">${esc(endingOf(item.file.name).slice(1))}</span><span class="doc-name" dir="auto">${esc(item.file.name)}</span>`}
        <button type="button" class="tray-remove" data-remove="${i}" aria-label="הסר את ${esc(item.file.name)}">✕</button>
      </li>`).join("");
    box.hidden = !items.length;
    // a document can have its writer's name inside, and the site can't take it out of there
    if (anonNote) anonNote.hidden = !(anon.checked && items.some((item) => !item.preview));
    onChange();
  }

  // Put chosen files in the tray. What can't be sent is left out, with a short message that fades by itself.
  function add(files) {
    let list = [...files];
    const room = MAX_FILES - items.length;
    if (list.length > room) {
      Model.toast(room ? "זה הרבה בבת אחת, אז צורפו רק הראשונים" : "זה הרבה בבת אחת. שלח קודם את מה שכבר צורף");
      list = list.slice(0, room);
    }
    for (const file of list) {
      const image = isPicture(file);
      const video = !image && isVideo(file);
      if (video && file.size > MAX_VIDEO) { Model.toast("הסרטון ארוך מדי בשביל הצ׳אט. נסה לקצר אותו", "error"); continue; }
      if (video && !VIDEOS.includes(endingOf(file.name))) { Model.toast("אי אפשר לשלוח בצ׳אט סרטון מהסוג הזה", "error"); continue; }
      if (!image && !video && !endings.includes(endingOf(file.name))) { Model.toast("אי אפשר לשלוח בצ׳אט קובץ מהסוג הזה", "error"); continue; }
      if (!image && !video && file.size > MAX_BYTES) { Model.toast("הקובץ גדול מדי בשביל הצ׳אט", "error"); continue; }
      const preview = image || video ? URL.createObjectURL(file) : "";
      items.push({ file, image, video, preview, ready: image ? shrink(file, preview) : Promise.resolve(file) });
    }
    render();
  }

  // Empty the tray, or take one file out of it.
  function drop(list) {
    list.forEach((item) => item.preview && URL.revokeObjectURL(item.preview));
    items = items.filter((item) => !list.includes(item));
    render();
  }

  // A phone picture weighs 3 to 10 MB. Making it smaller here saves most of the upload. The server cleans every
  // picture anyway, so when it doesn't work here (a format this browser can't open) the original is sent.
  async function shrink(file, url) {
    const light = file.type === "image/png" ? 2 * MB : MB / 2;  // a light screenshot stays as it is, so its text is sharp
    if (file.type === "image/gif" || (file.size <= light && !/hei[cf]$/i.test(file.name))) return file;
    try {
      const img = new Image();
      img.src = url;
      await img.decode();
      const scale = Math.min(1, SIDE / Math.max(img.naturalWidth, img.naturalHeight));
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(img.naturalWidth * scale);
      canvas.height = Math.round(img.naturalHeight * scale);
      const pen = canvas.getContext("2d");
      pen.fillStyle = "#fff";  // JPEG has no transparency
      pen.fillRect(0, 0, canvas.width, canvas.height);
      pen.drawImage(img, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((done) => canvas.toBlob(done, "image/jpeg", 0.86));
      if (!blob || blob.size >= file.size) return file;
      return new File([blob], file.name.replace(/\.[^.]+$/, "") + ".jpg", { type: "image/jpeg" });
    } catch (_) { return file; }
  }

  // Send the tray with the message's fields, and then empty it. When sending fails the files stay in the tray.
  // XMLHttpRequest and not fetch, because only it reports how much was sent.
  async function send(url, fields) {
    const sent = [...items];
    const form = new FormData();
    Object.entries(fields).forEach(([name, value]) => form.append(name, value));
    const bar = progress.firstElementChild;
    bar.style.transform = "scaleX(0)";
    progress.hidden = false;
    box.classList.add("sending");
    try {
      for (const item of sent) {
        const file = await item.ready;
        form.append("files", file, file.name);
      }
      await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", url);
        xhr.upload.onprogress = (e) => { if (e.lengthComputable) bar.style.transform = `scaleX(${e.loaded / e.total})`; };
        xhr.onload = () => {
          let data = {};
          try { data = JSON.parse(xhr.responseText); } catch (_) {}
          if (data.ok) resolve();
          else reject(new Error(data.error || "הקבצים לא נשלחו. נסה שוב"));
        };
        xhr.onerror = () => reject(new Error("החיבור נקטע. נסה לשלוח שוב"));
        xhr.send(form);
      });
      drop(sent);
    } finally {
      progress.hidden = true;
      box.classList.remove("sending");
    }
  }

  tray.addEventListener("click", (e) => {
    const button = e.target.closest("[data-remove]");
    if (button) drop([items[Number(button.dataset.remove)]]);
  });
  if (anon) anon.addEventListener("change", render);

  // ---------- "+": pictures, videos and documents for everyone, and a poll for the lecturer and the admin ----------
  const plus = document.getElementById("plus-open");
  const menu = document.getElementById("plus-menu");
  function openMenu(on) {
    menu.hidden = !on;
    plus.setAttribute("aria-expanded", String(on));
  }
  plus.addEventListener("click", () => openMenu(menu.hidden));
  menu.addEventListener("click", (e) => {
    const button = e.target.closest("button");
    if (!button) return;
    openMenu(false);
    if (button.dataset.choose) document.getElementById(button.dataset.choose).click();
  });
  document.addEventListener("click", (e) => { if (!menu.hidden && !e.target.closest("#composer-plus")) openMenu(false); });
  document.getElementById("composer-plus").addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !menu.hidden) { openMenu(false); plus.focus(); }
  });
  [photosInput, documentsInput, document.getElementById("chat-camera")].forEach((picker) => picker.addEventListener("change", () => {
    add(picker.files);
    picker.value = "";  // choosing the same file again still counts as a change
  }));

  // a copied screenshot, pasted into the text box. Copied text from Word also carries a picture of itself: text wins
  input.addEventListener("paste", (e) => {
    const files = e.clipboardData?.files;
    if (!files?.length || e.clipboardData.getData("text/plain")) return;
    e.preventDefault();
    add(files);
  });
  // files dragged onto the chat on a computer. Without this the browser would leave the page and open the file
  const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
  root.addEventListener("dragover", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    composer.classList.add("dropping");
  });
  ["dragleave", "drop"].forEach((name) => root.addEventListener(name, () => composer.classList.remove("dropping")));
  root.addEventListener("drop", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    if (!composer.hidden) add(e.dataTransfer.files);  // hidden: the chat is muted for students
  });

  // ---------- a picture or a video on the whole screen ----------
  const viewer = document.getElementById("photo-dialog");
  const image = document.getElementById("photo-img");
  const film = document.getElementById("photo-video");
  const count = document.getElementById("photo-count");
  const save = document.getElementById("photo-save");
  let gallery = [];
  let at = 0;
  // Stop the video and stop loading it.
  function stopFilm() {
    film.pause();
    film.removeAttribute("src");
    film.load();
  }
  // Show picture or video number i of the message. The arrows show only when there is where to go.
  function showPhoto(i) {
    if (i < 0 || i >= gallery.length) return;
    at = i;
    const { url, video } = gallery[i];
    if (film.hasAttribute("src")) stopFilm();
    image.hidden = video;
    film.hidden = !video;
    save.href = url;
    if (video) {
      film.poster = url + "/poster";
      film.src = url;
      film.play()?.catch(() => {});  // a browser that doesn't start it by itself shows its play button
    } else image.src = url;
    save.download = gallery[i].name;
    count.textContent = gallery.length > 1 ? `${i + 1} מתוך ${gallery.length}` : "";
    document.getElementById("photo-prev").hidden = i === 0;
    document.getElementById("photo-next").hidden = i === gallery.length - 1;
  }
  // Open the viewer on one of the pictures and videos of message m.
  function view(m, fileId) {
    gallery = m.files.filter((f) => f.image || f.video).map((f) => ({ id: f.id, name: f.name, url: urlOf(m, f), video: f.video }));
    viewer.showModal();
    showPhoto(gallery.findIndex((f) => f.id === fileId));
  }
  document.getElementById("photo-prev").addEventListener("click", () => showPhoto(at - 1));
  document.getElementById("photo-next").addEventListener("click", () => showPhoto(at + 1));
  film.addEventListener("error", () => {
    if (film.hasAttribute("src")) Model.toast("הדפדפן הזה לא מצליח לנגן את הסרטון. אפשר להוריד אותו למעלה", "error");
  });
  viewer.addEventListener("close", () => { if (film.hasAttribute("src")) stopFilm(); });
  viewer.addEventListener("keydown", (e) => {
    if (e.target === film) return;  // there the arrows move inside the video
    if (e.key === "ArrowLeft") showPhoto(at + 1);   // right to left: the next one is on the left
    if (e.key === "ArrowRight") showPhoto(at - 1);
  });
  viewer.addEventListener("click", (e) => { if (e.target === viewer) viewer.close(); });
  let touch = null;
  viewer.addEventListener("touchstart", (e) => {
    const zoomed = (window.visualViewport?.scale || 1) > 1.05;
    // the bottom of a video is its control bar: a finger there moves the time and not the gallery
    const onControls = e.target === film && e.touches[0].clientY > film.getBoundingClientRect().bottom - 90;
    touch = e.touches.length === 1 && !zoomed && !onControls ? e.touches[0] : null;
  }, { passive: true });
  viewer.addEventListener("touchend", (e) => {
    if (!touch) return;
    const dx = e.changedTouches[0].clientX - touch.clientX, dy = e.changedTouches[0].clientY - touch.clientY;
    if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy)) showPhoto(at + Math.sign(dx));
    touch = null;
  }, { passive: true });

  Model.chatFiles = {
    html, view, send, add,
    count: () => items.length,
    onChange: (run) => { onChange = run; },
  };
})();
