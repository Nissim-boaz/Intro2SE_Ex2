// Automated tests for the attendance sound code in the browser: audio_protocol.js, audio_listener.js and
// audio_emitter.js. They need no microphone and no speaker: the listener gets made-up readings, and the
// emitter plays into a fake oscillator that records what it was told.
// Run them at /debug/js-tests on a computer or on a phone (the phone's own browser is the one that matters).
(function () {
  const P = window.AudioProtocol;
  const tests = [];
  const test = (name, fn) => tests.push({ name, fn });
  const assert = (ok, message) => { if (!ok) throw new Error(message); };
  const same = (a, b, message) => assert(JSON.stringify(a) === JSON.stringify(b),
    `${message}: expected ${JSON.stringify(b)}, got ${JSON.stringify(a)}`);

  // code -> symbols, from AudioTokenService.symbols() on the server. tests/test_js_tests.py checks the server
  // gives the same, so the phone and the server can't drift apart.
  const VECTORS = [[0, [0, 0, 0, 0, 0]], [7, [0, 0, 0, 7, 7]], [1234, [2, 3, 2, 2, 1]], [2748, [5, 2, 7, 4, 2]], [4095, [7, 7, 7, 7, 4]]];

  // The same split as the server: 4 data symbols of 3 bits, high bits first, then their sum mod 8.
  const encode = (code) => {
    const data = [9, 6, 3, 0].map((shift) => (code >> shift) & 7);
    return [...data, data.reduce((a, b) => a + b, 0) % 8];
  };

  // ---------- the protocol ----------
  test("the decoder reads every server vector", () => {
    VECTORS.forEach(([code, symbols]) => same(P.decodeSymbols(symbols), code, `symbols ${symbols}`));
  });

  test("all 4096 codes survive encode then decode", () => {
    for (let code = 0; code < 4096; code++) assert(P.decodeSymbols(encode(code)) === code, `code ${code}`);
  });

  test("a wrong check symbol or a wrong length is refused", () => {
    same(P.decodeSymbols([2, 3, 2, 2, 2]), null, "wrong check");
    same(P.decodeSymbols([2, 3, 2, 2]), null, "4 symbols");
    same(P.decodeSymbols([2, 3, 2, 2, 1, 0]), null, "6 symbols");
  });

  test("the tones are ultrasonic, rising, and each falls in its own FFT bin", () => {
    assert(P.DATA_FREQS.length === 8, "8 data tones");
    assert(P.SYNC_FREQ < P.DATA_FREQS[0], "sync below the data tones");
    assert(P.SYNC_FREQ >= 17000 && P.DATA_FREQS[7] <= 20000, "between 17 and 20 kHz");
    [44100, 48000].forEach((rate) => {
      const bins = [P.SYNC_FREQ, ...P.DATA_FREQS].map((f) => Math.round(f / (rate / 2048)));
      bins.slice(1).forEach((b, i) => assert(b - bins[i] >= 3, `bins too close at ${rate} Hz`));
    });
  });

  test("two whole frames fit in one 4-second code window", () => {
    assert(2 * P.frameMs() <= 4000, `a frame is ${P.frameMs()} ms`);
  });

  // ---------- the listener, fed made-up readings every 12 ms ----------
  // One frame as the microphone would hear it: the sync tone, the 5 symbols, then silence.
  // loud: dB of the tone that is playing. echo: the previous tone, still heard for `echoMs` at the start of a slot.
  function frameReadings(symbols, { loud = 30, echo = 0, echoMs = 0 } = {}) {
    const parts = [{ tone: 0, ms: P.SYNC_MS }, ...symbols.map((s) => ({ tone: s + 1, ms: P.SYMBOL_MS })), { tone: null, ms: P.GAP_MS }];
    const out = [];
    let prev = null;
    for (const part of parts) {
      for (let t = 0; t < part.ms; t += 12) {
        const levels = new Array(9).fill(0);
        if (part.tone !== null) levels[part.tone] = loud;
        if (prev !== null && t < echoMs) levels[prev] = Math.max(levels[prev], echo);
        out.push(levels);
      }
      prev = part.tone;
    }
    return out;
  }

  // Play frames into a new listener and return the codes it reported.
  function listen(frames, options) {
    const listener = new AudioTokenListener({ timeoutMs: 0 });
    const codes = [];
    listener.onCode = (code) => codes.push(code);
    let t = 1000;
    frames.forEach((symbols) => frameReadings(symbols, options).forEach((levels) => { listener._process(levels, t); t += 12; }));
    for (let i = 0; i < 20; i++) { listener._process(new Array(9).fill(0), t); t += 12; }  // let the last frame finish
    return codes;
  }

  test("two clean frames of the same code report it once", () => {
    same(listen([encode(1234), encode(1234)]), [1234], "codes");
  });

  test("one frame is not enough: the code must be read twice in a row", () => {
    same(listen([encode(1234)]), [], "codes");
  });

  test("two different codes in a row report nothing", () => {
    same(listen([encode(1234), encode(2748)]), [], "codes");
  });

  test("an echo of the previous tone at the start of each slot doesn't change the code", () => {
    same(listen([encode(2748), encode(2748)], { echo: 24, echoMs: 25 }), [2748], "codes");
  });

  test("a tone below the 14 dB threshold is ignored", () => {
    same(listen([encode(1234), encode(1234)], { loud: 10 }), [], "codes");
  });

  test("a frame with a broken check symbol is dropped", () => {
    const bad = encode(1234); bad[4] = (bad[4] + 1) % 8;
    same(listen([bad, bad]), [], "codes");
  });

  // ---------- the emitter, playing into a fake oscillator ----------
  test("the emitter plays the sync tone, then one tone per symbol, for the right lengths", () => {
    const calls = [];
    const param = (name) => ({
      value: 0,
      setValueAtTime: (v, t) => calls.push([name, v, t]),
      linearRampToValueAtTime: () => {},
    });
    const emitter = new AudioTokenEmitter({ volume: 0.5 });
    emitter.osc = { frequency: param("f") };
    emitter.gain = { gain: param("g") };
    const symbols = encode(2748);
    emitter._scheduleFrame(10, symbols);

    const freqs = calls.filter((c) => c[0] === "f");
    same(freqs.map((c) => c[1]), [P.SYNC_FREQ, ...symbols.map((s) => P.DATA_FREQS[s])], "frequencies");
    const starts = freqs.map((c) => Math.round((c[2] - 10) * 1000));
    same(starts, [0, ...symbols.map((_, i) => P.SYNC_MS + i * P.SYMBOL_MS)], "start times (ms)");
  });

  // ---------- run, and show the results on the page ----------
  const results = tests.map(({ name, fn }) => {
    try { fn(); return { name, ok: true }; } catch (err) { return { name, ok: false, error: err.message }; }
  });
  const failed = results.filter((r) => !r.ok).length;
  window.JS_TEST_RESULTS = { total: results.length, failed, results };
  const list = document.getElementById("js-tests");
  if (list) {
    list.innerHTML = "";
    results.forEach((r) => {
      const li = document.createElement("li");
      li.className = r.ok ? "ok" : "fail";
      li.textContent = (r.ok ? "✓ " : "✗ ") + r.name + (r.ok ? "" : " — " + r.error);
      list.append(li);
    });
    const summary = document.getElementById("js-tests-summary");
    summary.textContent = failed ? `${failed} מתוך ${results.length} נכשלו` : `כל ${results.length} הבדיקות עברו`;
    summary.className = "pill " + (failed ? "pill-danger" : "pill-ok");
    document.body.dataset.jsTests = failed ? "fail" : "pass";
  }
})();
