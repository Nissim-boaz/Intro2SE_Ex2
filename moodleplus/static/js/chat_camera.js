// The camera of the chat: take a picture or film a video and send it, without saving it first.
// On an iPhone the phone's own camera opens. Everywhere else a window with the live camera opens inside the site.
(function () {
  const dialog = document.getElementById("camera-dialog");
  const files = Model.chatFiles;
  if (!dialog || !files) return;
  const MAX_VIDEO = Number(document.getElementById("chat-root").dataset.maxVideo);
  const KINDS = ["video/mp4;codecs=avc1.42E01F,mp4a.40.2", "video/webm;codecs=vp9,opus", "video/webm;codecs=vp8,opus", "video/webm", "video/mp4"];
  const isApplePhone = /iPhone|iPad|iPod/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);

  const live = document.getElementById("camera-live");
  const shutter = document.getElementById("camera-shutter");
  const flip = document.getElementById("camera-flip");
  const clock = document.getElementById("camera-clock");
  const note = document.getElementById("camera-note");
  const modes = [...dialog.querySelectorAll("[data-camera-mode]")];
  let mode = "photo";
  let facing = "environment";
  let stream = null;
  let recorder = null;
  let ticking = null;
  let turn = 0;  // grows with every start and stop, so an answer that arrives late is thrown away

  const filming = () => recorder !== null;
  const WHY = {
    NotAllowedError: "אין לאתר הרשאה למצלמה. אפשר לתת אותה בהגדרות של הדפדפן ולנסות שוב",
    NotFoundError: "לא נמצאה מצלמה במכשיר הזה",
    NotReadableError: "תוכנה אחרת משתמשת עכשיו במצלמה. סגור אותה ונסה שוב",
  };

  function stop() {
    turn += 1;
    stream?.getTracks().forEach((track) => track.stop());
    stream = null;
    live.srcObject = null;
    shutter.disabled = true;
  }
  // Ask for the camera, and for the microphone only when filming. Without a microphone it films without sound.
  async function start() {
    stop();
    const mine = turn;
    note.textContent = "";
    const video = { facingMode: facing, width: { ideal: 1920 }, height: { ideal: 1080 } };
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new DOMException("", "NotFoundError");
      let got = null;
      if (mode === "video") got = await navigator.mediaDevices.getUserMedia({ video, audio: true }).catch(() => null);
      const silent = mode === "video" && !got;
      if (!got && mine === turn) got = await navigator.mediaDevices.getUserMedia({ video });
      if (mine !== turn) return got?.getTracks().forEach((track) => track.stop());
      stream = got;
      live.srcObject = got;
      // the front camera is seen like a mirror, but what is saved isn't turned around
      live.classList.toggle("mirror", got.getVideoTracks()[0].getSettings().facingMode !== "environment");
      if (silent) note.textContent = "אין גישה למיקרופון, אז הסרטון יהיה בלי קול";
      shutter.disabled = false;
      const cameras = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
      flip.hidden = cameras.length < 2;
    } catch (err) {
      if (mine === turn) note.textContent = WHY[err.name] || "המצלמה לא נפתחה. נסה שוב";
    }
  }
  function show() {
    modes.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.cameraMode === mode)));
    dialog.classList.toggle("for-video", mode === "video");
    dialog.classList.toggle("filming", filming());
    shutter.setAttribute("aria-label", mode === "photo" ? "צלם תמונה" : filming() ? "סיים לצלם" : "התחל לצלם");
  }

  // What was taken waits above the text box like any other file, where it can still be removed.
  function keep(blob, name) {
    dialog.close();
    files.add([new File([blob], name, { type: blob.type.split(";")[0] })]);
  }
  function takePhoto() {
    if (!live.videoWidth) return;
    const canvas = document.createElement("canvas");
    canvas.width = live.videoWidth;
    canvas.height = live.videoHeight;
    canvas.getContext("2d").drawImage(live, 0, 0);
    canvas.toBlob((blob) => blob && keep(blob, "צילום.jpg"), "image/jpeg", 0.9);
  }
  function film() {
    const kind = KINDS.find((k) => window.MediaRecorder?.isTypeSupported(k));
    if (!kind) return Model.toast("הדפדפן הזה לא יכול לצלם סרטון", "error");
    const parts = [];
    let size = 0;
    const current = new MediaRecorder(stream, { mimeType: kind, videoBitsPerSecond: 2_500_000 });
    recorder = current;
    current.ondataavailable = (e) => {
      parts.push(e.data);
      size += e.data.size;
      if (size > MAX_VIDEO * 0.92 && current.state === "recording") {
        current.stop();
        Model.toast("הסרטון כבר ארוך, אז הצילום נעצר כאן");
      }
    };
    current.onstop = () => {
      clearInterval(ticking);
      const wanted = recorder === current;  // closing the window in the middle throws the video away
      recorder = null;
      show();
      if (wanted && size) keep(new Blob(parts, { type: kind }), "סרטון" + (kind.startsWith("video/mp4") ? ".mp4" : ".webm"));
    };
    current.start(1000);
    const began = Date.now();
    const tick = () => {
      const seconds = Math.floor((Date.now() - began) / 1000);
      clock.textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
    };
    tick();
    ticking = setInterval(tick, 500);
    show();
  }

  document.getElementById("camera-open").addEventListener("click", () => {
    if (isApplePhone) return document.getElementById("chat-camera").click();
    mode = "photo";
    show();
    dialog.showModal();
    start();
  });
  shutter.addEventListener("click", () => {
    if (mode === "photo") takePhoto();
    else if (filming()) recorder.stop();
    else film();
  });
  modes.forEach((b) => b.addEventListener("click", () => {
    if (filming() || b.dataset.cameraMode === mode) return;
    mode = b.dataset.cameraMode;
    show();
    start();
  }));
  flip.addEventListener("click", () => {
    if (filming()) return;
    facing = facing === "environment" ? "user" : "environment";
    start();
  });
  dialog.addEventListener("close", () => {
    const current = recorder;
    recorder = null;
    if (current && current.state !== "inactive") current.stop();
    stop();
  });
  // the camera never stays on behind: not in another tab, and not when the chat slides away
  document.addEventListener("visibilitychange", () => { if (document.hidden && dialog.open && !filming()) dialog.close(); });
  window.addEventListener("message", (e) => {
    if (e.origin === location.origin && e.data?.type === "chat:hide" && dialog.open) dialog.close();
  });
})();
