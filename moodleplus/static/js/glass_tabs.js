// Dragging along the course tab bar, with a glass lens like in the WhatsApp app on an iPhone.
// Pressing the bar turns the grey pill behind the current tab into a lens that follows the finger: what is under it
// grows and looks chosen, it stretches when it moves fast, and its edge bends and splits the light.
// Lifting the finger opens the tab under it.
//
// While the lens is out the tabs are drawn on a canvas (WebGL), because only there each pixel can be bent. At rest the
// bar is plain HTML again. Without WebGL, or when the user asked for less motion, the grey pill follows the finger.
(function () {
  const bar = document.querySelector("[data-tabbar]");
  if (!bar) return;
  const links = [...bar.querySelectorAll("a")];
  const pill = bar.querySelector(".tabbar-glow");
  const MARGIN = 28;   // room around the bar, in CSS pixels: the lens is taller than the bar and has a shadow
  const GROW = 1.18;   // how much larger a tab looks inside the lens

  // ---------- the glass itself ----------
  const VERTEX = `
    attribute vec2 corner;
    uniform vec2 size;
    varying vec2 at;
    void main() {
      at = vec2(corner.x + 1., 1. - corner.y) * .5 * size;
      gl_Position = vec4(corner, 0., 1.);
    }`;

  const FRAGMENT = `
    precision highp float;
    varying vec2 at;            // this pixel, in CSS pixels from the top left of the canvas
    uniform sampler2D tabs;     // two pictures of the tabs, one above the other: as usual, and as chosen
    uniform vec2 size;          // of the canvas, in CSS pixels
    uniform vec4 lens;          // its centre, and half of its width and height
    uniform vec3 row;           // the tabs: where the first starts, the width of each, and the middle of the bar
    uniform float glass;        // 0 is the grey pill at rest, 1 is a full lens
    uniform float grow;         // how much larger the tabs are inside the lens right now
    uniform float fine;         // one pixel of the screen, in CSS pixels
    uniform float night;        // 1 in the dark look
    uniform vec4 rest;          // the colour of the pill at rest

    const float RIM = 12.;      // the glass is curved this far in from the edge, and flat after that

    vec4 usual(vec2 p) { return texture2D(tabs, vec2(p.x / size.x, clamp(p.y / size.y, 0., 1.) * .5)); }
    // inside the lens each tab is larger, around its own middle
    vec4 chosen(vec2 p) {
      vec2 middle = vec2(row.x + (floor((p.x - row.x) / row.y) + .5) * row.y, row.z);
      p = middle + (p - middle) / grow;
      return texture2D(tabs, vec2(p.x / size.x, clamp(p.y / size.y, 0., 1.) * .5 + .5));
    }

    // How far p is from the edge of the lens (below 0 is inside), and which way is out.
    // The pill at rest has round ends, and the lens has fuller ones, like in iOS
    vec3 edge(vec2 p) {
      float N = mix(2., 2.3, glass), r = lens.w * mix(1., .97, glass);
      vec2 q = abs(p) - lens.zw + r, m = max(q, 0.);
      float away = pow(pow(m.x, N) + pow(m.y, N), 1. / N) + min(max(q.x, q.y), 0.) - r;
      vec2 out_ = m.x + m.y > 0. ? normalize(pow(m, vec2(N - 1.)) + 1e-5) : q.x > q.y ? vec2(1., 0.) : vec2(0., 1.);
      return vec3(away, out_ * sign(p));
    }
    vec4 over(vec4 top, vec4 below) { return top + below * (1. - top.a); }
    // Goes smoothly from 0 to 1 while x goes from a to b. Like smoothstep, which isn't promised to work when a is above b
    float fade(float a, float b, float x) { float t = clamp((x - a) / (b - a), 0., 1.); return t * t * (3. - 2. * t); }

    // The tabs seen through the edge of the lens. The glass is curved there, so what is seen really lies further in (bend),
    // and each colour of the light bends a little differently (split), which makes the coloured fringes
    vec4 through(vec2 from, vec2 split) {
      vec3 color = vec3(0.), cover = vec3(0.), total = vec3(0.);
      for (int i = 0; i < 9; i++) {
        float c = float(i) / 4. - 1.;                             // from red (-1) through green (0) to blue (1)
        vec3 share = max(1. - abs(c - vec3(-1., 0., 1.)), 0.);    // how much of red, green and blue this sample is
        vec4 seen = chosen(from - split * c);
        color += share * seen.rgb; cover += share * seen.a; total += share;
      }
      color /= total; cover /= total;
      float most = max(cover.r, max(cover.g, cover.b));
      return vec4(color + mix(.975, .17, night) * (most - cover), most);  // .975 and .17: the bar behind the tabs
    }

    void main() {
      vec2 p = at - lens.xy;
      vec3 e = edge(p);
      float deep = -e.x;          // how far inside the lens this pixel is
      vec2 out_ = e.yz;

      // around the lens: the tabs as usual, and the soft shadow under the lens
      float under = max(edge(p - vec2(0., 8.)).x, 0.);
      vec4 color = over(usual(at), vec4(0., 0., 0., glass * mix(.1, .34, night) * exp(-under * under / 90.)));

      float inside = fade(-.5 * fine, .5 * fine, deep);
      if (inside > 0.) {
        float side = abs(out_.x), t = clamp(1. - deep / RIM, 0., 1.);
        float bend = glass * mix(3., 9.5, side) * t * t;
        vec2 from = at - out_ * bend;
        vec4 tab = t > 0. ? through(from, (out_ * .22 + vec2(-out_.y, out_.x) * .3) * bend) : chosen(at);

        // the glass is clear in the middle, with a soft grey shade where it curves, mostly at the top
        vec4 body = mix(rest, vec4(mix(.55, .07, night)), glass);
        float shade = fade(0., .55, t) * fade(1.15, .55, t) * (.3 + .7 * fade(.2, -1., out_.y));
        body = over(vec4(0., 0., 0., glass * shade * mix(.07, .16, night)), body);

        // where the edge of the bar passes under the lens: its image, bent a bit further in, and a faint rainbow at its ends
        float along = abs(p.x) / lens.z, depth = lens.w - abs(p.y);
        float line = fade(.9, .2, abs(depth - 6.5)) * fade(.66, .5, along);
        float band = fade(7., 5.5, depth) * fade(.5, 2.5, depth) * fade(.15, .5, along) * fade(.78, .6, along);
        vec3 rainbow = .5 + .5 * cos(6.283 * (at.x * .045 + depth * .04 + vec3(0., .33, .67)));
        body = over(vec4(rainbow, 1.) * glass * band * mix(.25, .17, night), body);
        body = over(vec4(mix(rainbow * .4, rainbow, night), 1.) * glass * line * .16, body);

        color = mix(color, over(tab, body), inside);
        // the outline, and the light that it catches at the top left and at the bottom right
        float shine = pow(abs(dot(out_, vec2(.55, .835))), 5.);
        color = over(vec4(glass * shine * fade(.3, 1., deep) * fade(2.2, 1.2, deep) * mix(.8, .5, night)), color);
        color = over(mix(vec4(0., 0., 0., .34), vec4(.3), night) * glass * inside * fade(1., .3, deep), color);
      }
      gl_FragColor = color;
    }`;

  // Prepare WebGL on the canvas. Returns what draws one frame, or null when this browser can't.
  function createGlass(canvas) {
    const gl = canvas.getContext("webgl", { alpha: true, premultipliedAlpha: true, antialias: false });
    if (!gl) return null;
    const program = gl.createProgram();
    for (const [kind, code] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]]) {
      const shader = gl.createShader(kind);
      gl.shaderSource(shader, code);
      gl.compileShader(shader);
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return null;
    gl.useProgram(program);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    const corner = gl.getAttribLocation(program, "corner");
    gl.enableVertexAttribArray(corner);
    gl.vertexAttribPointer(corner, 2, gl.FLOAT, false, 0, 0);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    for (const [name, value] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR],
                                 [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) {
      gl.texParameteri(gl.TEXTURE_2D, name, value);
    }
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
    const spots = {};  // where each uniform is, by its name
    return {
      // the picture of the tabs, made by paint()
      load(picture) { gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, picture); },
      // values: a number or a list of up to four numbers for each uniform of the shader
      draw(values) {
        gl.viewport(0, 0, canvas.width, canvas.height);
        for (const [name, value] of Object.entries(values)) {
          const list = [].concat(value);
          spots[name] ??= gl.getUniformLocation(program, name);
          gl[`uniform${list.length}fv`](spots[name], list);
        }
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      },
    };
  }

  // ---------- drawing the tabs ----------
  // The size of the bar and of its pill, and the middle of each tab, in CSS pixels from the left end of the bar.
  function measure() {
    const zoom = parseFloat(getComputedStyle(bar).transform.slice(7)) || 1;  // "matrix(1.035, ...": a pressed bar is a bit larger
    const r = bar.getBoundingClientRect(), glow = pill.getBoundingClientRect();
    return {
      zoom, left: r.left, top: r.top, width: r.width / zoom, height: r.height / zoom,
      slot: glow.width / zoom, pill: glow.height / zoom,
      centres: links.map((a) => { const t = a.getBoundingClientRect(); return (t.left - r.left + t.width / 2) / zoom; }),
    };
  }

  // Draw the tabs twice, one picture above the other: as they usually look, and as the chosen tab looks.
  function paint(picture, place, scale) {
    picture.width = Math.round((place.width + 2 * MARGIN) * scale);
    picture.height = 2 * Math.round((place.height + 2 * MARGIN) * scale);
    const pen = picture.getContext("2d");
    const color = (name) => getComputedStyle(bar).getPropertyValue(name).trim();
    const boxOf = (el) => {
      const r = el.getBoundingClientRect();
      return { x: (r.left - place.left) / place.zoom, y: (r.top - place.top) / place.zoom, w: r.width / place.zoom, h: r.height / place.zoom };
    };
    for (const chosen of [false, true]) {
      pen.setTransform(scale, 0, 0, scale, MARGIN * scale, MARGIN * scale + (chosen ? picture.height / 2 : 0));
      for (const a of links) {
        const svg = a.querySelector("svg"), label = a.querySelector(".tab-label"), badge = a.querySelector(".tab-badge");
        const icon = boxOf(svg);
        pen.fillStyle = pen.strokeStyle = color("--ink");
        pen.save();
        pen.translate(icon.x, icon.y);
        pen.scale(icon.w / 24, icon.h / 24);
        pen.lineWidth = 1.8;
        pen.lineCap = pen.lineJoin = "round";
        svg.querySelectorAll(chosen ? ".solid" : ".line path").forEach((shape) => {
          const path = new Path2D(shape.getAttribute("d"));
          if (chosen || shape.classList.contains("fill")) pen.fill(path, "evenodd");
          else pen.stroke(path);
        });
        pen.restore();
        write(pen, label, chosen ? 600 : 500, boxOf(label));

        if (badge) {  // how many messages are waiting in the chat
          const b = boxOf(badge), r = b.h / 2;
          for (const [ring, paint] of [[2, color("--surface")], [0, getComputedStyle(badge).backgroundColor]]) {
            pen.fillStyle = paint;
            pen.beginPath();
            pen.arc(b.x + r, b.y + r, r + ring, Math.PI / 2, Math.PI * 1.5);
            pen.arc(b.x + b.w - r, b.y + r, r + ring, -Math.PI / 2, Math.PI / 2);
            pen.fill();
          }
          pen.fillStyle = "#fff";
          write(pen, badge, 700, b);
        }
      }
    }
  }
  // The text of an element in the middle of its box, on the same baseline as the browser's own.
  function write(pen, el, weight, box) {
    const look = getComputedStyle(el), text = el.textContent.trim();
    pen.font = `${weight} ${look.fontSize} ${look.fontFamily}`;
    pen.textAlign = "center";
    const m = pen.measureText(text);
    pen.fillText(text, box.x + box.w / 2, box.y + (box.h + m.fontBoundingBoxAscent - m.fontBoundingBoxDescent) / 2);
  }

  // ---------- the lens: where it is, how much of a lens it is, and how it moves ----------
  let layer, canvas, back, picture;           // the parts on the page, made in prepare()
  let glass = null;                           // what draws a frame, or null while there is no glass
  let place = null, painted = "";             // the measures of the bar, and what the picture was painted for
  let next = 0, last = 0, pressedAt = 0;      // the next frame (0 at rest), the time of the last one, and of the press
  let goal = 0, leaving = false;              // where the lens is pulled to, and whether it is turning back into the pill
  // three springs: the middle of the lens, how much of a lens it is (0 is the grey pill), and how much its speed flattens it
  const x = { at: 0, speed: 0 }, lensness = { at: 0, speed: 0 }, squash = { at: 0, speed: 0 };
  const pull = (spring, target, stiffness, damping, dt) => {
    spring.speed += ((target - spring.at) * stiffness - spring.speed * damping) * dt;
    spring.at += spring.speed * dt;
  };
  const mix = (a, b, t) => a + (b - a) * t;
  const currentTab = () => Math.max(0, links.findIndex((a) => a.classList.contains("on")));

  // Measure the bar and draw its picture, unless nothing changed since the last time.
  function refresh() {
    const night = getComputedStyle(document.documentElement).colorScheme === "dark";
    const key = [bar.offsetWidth, devicePixelRatio, night, document.fonts?.status, bar.querySelector(".tab-badge")?.textContent].join("|");
    if (key === painted) return;
    painted = key;
    const [r, g, b, a = 1] = getComputedStyle(pill).backgroundColor.match(/[\d.]+/g).map(Number);
    place = { ...measure(), night, rest: [r / 255 * a, g / 255 * a, b / 255 * a, a] };
    paint(picture, place, Math.min(3, Math.max(2, devicePixelRatio)));
    canvas.width = picture.width;
    canvas.height = picture.height / 2;
    layer.style.height = place.height + "px";
    glass.load(picture);
  }

  function draw() {
    const k = Math.max(0, lensness.at), full = Math.min(1, k), flat = squash.at * full;
    const width = place.slot * mix(1, 1.29, k) * (1 + .1 * flat);
    const height = mix(place.pill, place.height * 1.125, k) * (1 - .19 * flat);
    glass.draw({
      size: [place.width + 2 * MARGIN, place.height + 2 * MARGIN],
      lens: [MARGIN + x.at, MARGIN + place.height / 2, width / 2, height / 2],
      row: [MARGIN + Math.min(...place.centres) - place.slot / 2, place.slot, MARGIN + place.height / 2],
      glass: full,
      grow: mix(1, GROW, k),
      fine: (place.width + 2 * MARGIN) / canvas.width,
      night: place.night ? 1 : 0,
      rest: place.rest,
    });
    // behind the canvas, a piece of real frosted glass for the page itself
    back.style.cssText = `width: ${width - 2}px; height: ${height - 2}px; opacity: ${full}; `
      + `transform: translate(${x.at - width / 2 + 1}px, ${(place.height - height) / 2 + 1}px)`;
  }

  function frame(now) {
    const dt = Math.min(.034, Math.max(0, now - last) / 1000) / 4;
    last = now;
    for (let i = 0; i < 4; i++) {  // small steps keep the springs steady when a frame is late
      pull(x, goal, press ? 1100 : 430, press ? 60 : 33, dt);
      pull(lensness, leaving ? 0 : 1, leaving ? 420 : 800, leaving ? 38 : 42, dt);
      pull(squash, Math.min(1, Math.max(0, Math.abs(x.speed) - 120) / 620), 500, 40, dt);
    }
    // after the finger is lifted the lens first arrives, and only then turns back into the pill of the current tab
    // (after the chat that is another tab, because the chat slides in over the page)
    if (!press && !leaving && Math.abs(goal - x.at) < 5 && now - pressedAt > 170) leaving = true;
    if (leaving) goal = place.centres[currentTab()];
    if (leaving && lensness.at < .015 && Math.abs(goal - x.at) < .5) return rest();
    draw();
    next = requestAnimationFrame(frame);
  }
  // The bar was pressed: the pill of the current tab becomes a lens.
  function wake() {
    leaving = false;
    pressedAt = performance.now();
    if (!next) {
      refresh();
      x.at = place.centres[currentTab()];
      x.speed = lensness.at = lensness.speed = squash.at = squash.speed = 0;
      last = pressedAt;
      draw();
      next = requestAnimationFrame(frame);
    }
    for (const el of [bar, layer]) el.classList.add("is-glass", "is-pressed");  // the HTML tabs hide, the canvas shows
  }
  // The lens is the grey pill again, so the HTML tabs take over.
  function rest() {
    cancelAnimationFrame(next);
    next = 0;
    for (const el of [bar, layer]) el.classList.remove("is-glass", "is-pressed");
  }

  // ---------- the finger (or the mouse) ----------
  let press = null, swallowClick = false;
  // Where clientX is along the bar, and which tab is the closest to it.
  function under(clientX) {
    const r = bar.getBoundingClientRect();
    const along = (clientX - r.left) / r.width * place.width;
    const far = place.centres.map((c) => Math.abs(c - along));
    return { along, i: far.indexOf(Math.min(...far)) };
  }
  function follow(clientX) {
    const { along, i } = under(clientX);
    const first = Math.min(...place.centres), end = Math.max(...place.centres);
    const held = Math.min(end, Math.max(first, along));
    goal = held + Math.min(6, Math.max(-6, (along - held) * .1));  // past the last tab the lens gives way only a little
    if (i !== press.over) {
      if (press.moved) navigator.vibrate?.(4);
      press.over = i;
    }
    if (glass) return;
    pill.style.transform = `translateX(${held - end}px) scale(1.08)`;
    links.forEach((a, j) => a.classList.toggle("under-finger", j === i));
  }

  bar.addEventListener("pointerdown", (e) => {
    if (press || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;  // a new browser tab works as usual
    press = { id: e.pointerId, x: e.clientX, moved: false, over: -1 };
    try { bar.setPointerCapture(e.pointerId); } catch (_) {}  // the finger may leave the bar
    if (glass) { wake(); follow(e.clientX); }
    else place = measure();
  });
  bar.addEventListener("pointermove", (e) => {
    if (!press || e.pointerId !== press.id) return;
    if (!press.moved && Math.abs(e.clientX - press.x) < 6) return;
    press.moved = true;
    if (!glass) bar.classList.add("dragging");
    follow(e.clientX);
  });
  function lift(e) {
    if (!press || e.pointerId !== press.id) return;
    const { moved } = press, current = links[currentTab()];
    const target = e.type === "pointerup" ? links[under(e.clientX).i] : current;
    press = null;
    for (const el of [bar, layer]) el?.classList.remove("is-pressed", "dragging");
    pill.style.transform = "";
    links.forEach((a) => a.classList.remove("under-finger"));
    goal = place.centres[links.indexOf(target)];
    if (e.type !== "pointerup") return;
    // we open the tab ourselves: after a drag the browser's own click is on another tab, and after a long press there is none
    swallowClick = true;
    setTimeout(() => { swallowClick = false; }, 400);
    if (!moved || target !== current) target.click();
  }
  bar.addEventListener("pointerup", lift);
  bar.addEventListener("pointercancel", lift);
  bar.addEventListener("click", (e) => {
    if (swallowClick && e.isTrusted) { e.preventDefault(); e.stopPropagation(); }  // ours, from target.click(), is not "trusted"
  }, true);
  // on a phone the click isn't sent at all, because it could land on the chat that is already sliding in
  bar.addEventListener("touchend", (e) => { if (swallowClick && e.cancelable) e.preventDefault(); });
  // a long press on a link opens a menu of the browser, and dragging a link picks it up
  bar.addEventListener("contextmenu", (e) => { if (press) e.preventDefault(); });
  bar.addEventListener("dragstart", (e) => e.preventDefault());

  // ---------- getting ready, a moment after the page is shown ----------
  function prepare() {
    layer = document.createElement("div");
    layer.className = "tab-lens";
    layer.setAttribute("aria-hidden", "true");
    layer.innerHTML = '<div class="tab-lens-back"></div><canvas></canvas>';
    [back, canvas] = layer.children;
    picture = document.createElement("canvas");
    document.body.appendChild(layer);
    const start = () => { glass = createGlass(canvas); painted = ""; if (glass) refresh(); };
    // a phone may take the graphics memory away while the page is in the background, and give it back later
    canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); glass = null; rest(); });
    canvas.addEventListener("webglcontextrestored", start);
    document.fonts?.ready.then(() => { if (glass) refresh(); });
    start();
  }
  if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches) setTimeout(prepare, 300);
})();
