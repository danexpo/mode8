/* Mode 8 - home page behavior. Vanilla JS, no dependencies, no network requests.
   Every demo is driven by window.M8_SHOWCASE (assets/js/showcase-data.js), which
   site/tools/make_showcase.py generates from real `mode8` runs. */
(function () {
  "use strict";

  var D = window.M8_SHOWCASE;
  if (!D) return;

  var BASE = "assets/showcase/";
  var root = document.documentElement;
  var theme = window.M8Theme || { read: function () { return null; }, write: function () {} };
  var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var storedMotion = theme.read("mode8-motion");
  var motion = storedMotion ? storedMotion === "on" : !reduced;

  function $(sel, el) { return (el || document).querySelector(sel); }
  function $$(sel, el) { return Array.prototype.slice.call((el || document).querySelectorAll(sel)); }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function abs(name) { return new URL(BASE + name, document.baseURI).href; }

  var images = {};
  function loadImage(src) {
    if (!images[src]) {
      images[src] = new Promise(function (resolve, reject) {
        var img = new Image();
        img.onload = function () { resolve(img); };
        img.onerror = function () { reject(new Error("image failed: " + src)); };
        img.src = src.indexOf("data:") === 0 ? src : BASE + src;
      });
    }
    return images[src];
  }

  /* ---------------------------------------------------------------- placeholders

     D.media says, for every image id, whether the site is showing final art, a placeholder
     (no art yet) or art that waits for a redraw. Hosts name their ids in data-media; each host
     that shows anything unfinished gets a visible tag, and the bar under the header counts them. */

  function mediaState(ids) {
    var out = { placeholder: false, pending: null };
    String(ids || "").split(",").forEach(function (id) {
      var m = D.media[id.trim()];
      if (!m) return;
      if (m.placeholder) out.placeholder = true;
      if (m.pending && !out.pending) out.pending = m.pending;
    });
    return out;
  }
  function tempTag(state) {
    var tag = el("span", "temp-tag px" + (state.placeholder ? "" : " pending"), state.placeholder ? "Placeholder" : "Redraw pending");
    tag.title = state.placeholder
      ? "A stand-in of the right size. The real art has not been generated yet."
      : "Real Mode 8 output, but " + state.pending + ".";
    return tag;
  }
  function tagHost(host, state) {
    if (!state.placeholder && !state.pending) return;
    if (host.classList.contains("is-temp") || host.classList.contains("is-pending")) return;
    host.classList.add(state.placeholder ? "is-temp" : "is-pending");
    var tag = tempTag(state);
    var slot = host.querySelector("[data-temp-slot]");
    var cap = host.querySelector(":scope > figcaption");
    if (slot) { tag.classList.add("lead"); slot.insertBefore(tag, slot.firstChild); }
    else if (/^H[2-4]$/.test(host.tagName)) host.appendChild(tag);
    else if (cap && !cap.classList.contains("px")) cap.appendChild(tag);
    else if (host.classList.contains("screen") || host.classList.contains("cta-critter")) { tag.classList.add("float"); host.appendChild(tag); }
    else host.insertBefore(tag, host.firstChild);
  }
  function mediaTags() {
    $$("[data-media]").forEach(function (host) { tagHost(host, mediaState(host.getAttribute("data-media"))); });
    $$("[data-if-temp]").forEach(function (node) { node.hidden = !mediaState(node.getAttribute("data-if-temp")).placeholder; });
    $$("[data-if-final]").forEach(function (node) { node.hidden = mediaState(node.getAttribute("data-if-final")).placeholder; });
    $$("img[data-temp-alt]").forEach(function (img) {
      var m = /m_([a-z_]+)\.png|(hero)\.png|t_(vignette)\.png/.exec(img.getAttribute("src") || "");
      var id = m && (m[1] || m[2] || (m[3] && "terrain_vignette"));
      if (id && mediaState(id).placeholder) img.alt = img.getAttribute("data-temp-alt");
    });
    $$("[data-media-meta]").forEach(function (node) {
      var m = D.media[node.getAttribute("data-media-meta")];
      if (!m) return;
      var text = m.size[0] + "×" + m.size[1];
      if (node.closest(".g-sprite")) text = ["knight", "wolf", "slime"].map(function (id) { return D.media[id].size.join("×"); }).join(", ");
      node.textContent = text + " · ";
      var pal = el("i", null, m.palette === "auto" ? "auto palette, " + m.colors + " colors" : m.palette);
      node.appendChild(pal);
    });
    var total = 0, open = 0;
    Object.keys(D.media).forEach(function (id) { total++; if (D.media[id].placeholder || D.media[id].pending) open++; });
    var note = $("[data-preview-note]");
    if (note && open) {
      $("[data-preview-count]", note).textContent = open + " of " + total + " images";
      note.hidden = false;
    }
  }

  /* ---------------------------------------------------------------- whole-number scale

     A [data-fit="N"] frame shows its pixel art at the largest whole-number scale that fits its
     width, up to N. Every image in the frame shares that scale, so they share one pixel density.
       data-fit-wrap="M"    the images may wrap onto rows: fit the widest one, at least at Mx
       data-fit-h="P"       and never taller than P CSS pixels
       data-fit-chrome="P"  each image sits in its own box that adds P pixels of padding and border
     CSS keeps a sensible --s for the moment before this runs, and for no script at all. */
  var fitHosts = [];
  function fitOne(host) {
    var arts = $$("img.pixel, canvas.pixel", host).filter(function (n) { return !n.hasAttribute("data-fit-skip") && !n.hidden; });
    if (!arts.length) return;
    var cs = getComputedStyle(host);
    var room = host.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
    if (room <= 0) return;
    var max = parseInt(host.getAttribute("data-fit"), 10) || 2;
    var wrap = parseInt(host.getAttribute("data-fit-wrap"), 10) || 0;
    var chrome = parseFloat(host.getAttribute("data-fit-chrome")) || 0;
    var tall = parseFloat(host.getAttribute("data-fit-h")) || 0;
    var gap = parseFloat(cs.columnGap) || 0;
    var sum = 0, widest = 0, highest = 0;
    arts.forEach(function (n) {
      var w = parseFloat(n.style.getPropertyValue("--w")) || n.width, h = parseFloat(n.style.getPropertyValue("--h")) || n.height;
      sum += w; widest = Math.max(widest, w); highest = Math.max(highest, h);
    });
    var free = room - gap * (arts.length - 1) - chrome * arts.length;
    var s = Math.floor(free / sum);
    if (wrap && s < max) s = Math.max(s, Math.min(wrap, Math.floor((room - chrome) / widest)));
    if (tall) s = Math.min(s, Math.floor(tall / highest));
    s = Math.max(1, Math.min(max, s));
    if (host.style.getPropertyValue("--s") !== String(s)) host.style.setProperty("--s", s);
  }
  function fitPixels() {
    fitHosts = $$("[data-fit]");
    function all() { fitHosts.forEach(fitOne); }
    all();
    if ("ResizeObserver" in window) {
      var ro = new ResizeObserver(function (entries) { entries.forEach(function (e) { fitOne(e.target); }); });
      fitHosts.forEach(function (h) { ro.observe(h); });
    } else window.addEventListener("resize", all);
  }
  function refit(node) { var host = node && node.closest("[data-fit]"); if (host) fitOne(host); }

  /* Run `init` once, the first time `node` comes near the viewport. */
  function whenNear(node, init) {
    if (!node) return;
    if (!("IntersectionObserver" in window)) { init(node); return; }
    var io = new IntersectionObserver(function (entries) {
      for (var i = 0; i < entries.length; i++) {
        if (entries[i].isIntersecting) { io.disconnect(); init(node); return; }
      }
    }, { rootMargin: "600px 0px" });
    io.observe(node);
  }

  /* ---------------------------------------------------------------- one animation clock */

  var tickers = [];
  var visible = typeof WeakMap === "function" ? new WeakMap() : null;
  var seen = "IntersectionObserver" in window ? new IntersectionObserver(function (entries) {
    for (var i = 0; i < entries.length; i++) visible.set(entries[i].target, entries[i].isIntersecting);
  }, { rootMargin: "100px 0px" }) : null;
  var last = 0;

  function addTicker(node, fn) {
    if (seen && visible) { visible.set(node, false); seen.observe(node); }
    tickers.push({ node: node, fn: fn });
  }
  function frame(now) {
    var dt = Math.min(100, now - (last || now));
    last = now;
    if (motion && !document.hidden) {
      for (var i = 0; i < tickers.length; i++) {
        var t = tickers[i];
        if (!visible || !seen || visible.get(t.node)) t.fn(dt);
      }
    }
    window.requestAnimationFrame(frame);
  }
  window.requestAnimationFrame(frame);

  /* ---------------------------------------------------------------- atlas player */

  function Player(canvas, atlas, image) {
    var first = atlas.frames[Object.keys(atlas.frames)[0]];
    canvas.width = first[2]; canvas.height = first[3];      /* the canvas is one frame, whatever the sprite's size */
    canvas.style.setProperty("--w", first[2]);
    canvas.style.setProperty("--h", first[3]);
    refit(canvas);
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.ctx.imageSmoothingEnabled = false;
    this.atlas = atlas;
    this.img = null;
    this.playing = true;
    this.boxes = false;
    this.frames = [];
    this.index = 0;
    this.acc = 0;
    this.fps = 8;
    this.hold = 0;
    this.onframe = null;
    var self = this;
    this.setImage(image);
    addTicker(canvas, function (dt) { self.tick(dt); });
  }
  Player.prototype.setImage = function (image) {
    var self = this;
    return loadImage(image).then(function (img) { self.img = img; self.draw(); });
  };
  Player.prototype.setAnimation = function (name) {
    var anim = this.atlas.animations[name];
    if (!anim) return;
    this.name = name;
    this.frames = anim.frames;
    this.fps = anim.fps;
    this.loop = anim.loop;
    this.index = 0;
    this.acc = 0;
    this.hold = 0;
    this.draw();
  };
  Player.prototype.tick = function (dt) {
    if (!this.playing || !this.frames.length) return;
    if (this.frames.length === 1 && !this.ondone) return;
    if (this.hold > 0) {            /* a one-shot animation rests on its last frame, then replays */
      this.hold -= dt;
      if (this.hold <= 0) {
        if (this.ondone) { var done = this.ondone; this.ondone = null; done(); return; }
        this.index = 0; this.draw();
      }
      return;
    }
    this.acc += dt;
    var step = 1000 / this.fps;
    while (this.acc >= step) {
      this.acc -= step;
      if (this.index === this.frames.length - 1) {
        if (this.loop && !this.ondone) this.index = 0;
        else { this.hold = 700; this.acc = 0; break; }
      } else {
        this.index++;
      }
    }
    this.draw();
  };
  Player.prototype.draw = function () {
    if (!this.img || !this.frames.length) return;
    var name = this.frames[this.index];
    var r = this.atlas.frames[name];
    var c = this.ctx;
    c.clearRect(0, 0, this.canvas.width, this.canvas.height);
    c.drawImage(this.img, r[0], r[1], r[2], r[3], 0, 0, r[2], r[3]);
    if (this.boxes && this.atlas.boxes) {
      var b = this.atlas.boxes.frames[name] || {};
      if (b.hurtbox) outline(c, b.hurtbox, "rgba(92,157,255,.95)", "rgba(92,157,255,.18)");
      if (b.hitbox) outline(c, b.hitbox, "rgba(255,107,94,1)", "rgba(255,107,94,.3)");
      var p = this.atlas.boxes.pivot;
      c.fillStyle = "#5ee6c8";
      c.fillRect(p[0] - 2, p[1] - 1, 4, 1);
    }
    if (this.onframe) this.onframe(name);
  };
  function outline(c, box, stroke, fill) {
    c.fillStyle = fill;
    c.fillRect(box.x, box.y, box.w, box.h);
    c.fillStyle = stroke;
    c.fillRect(box.x, box.y, box.w, 1);
    c.fillRect(box.x, box.y + box.h - 1, box.w, 1);
    c.fillRect(box.x, box.y, 1, box.h);
    c.fillRect(box.x + box.w - 1, box.y, 1, box.h);
  }

  /* ---------------------------------------------------------------- small renderers */

  function stats() {
    $$("[data-stat]").forEach(function (node) {
      var key = node.getAttribute("data-stat");
      var value = key === "version" ? D.version : D.stats[key];
      if (value != null) node.textContent = value;
    });
  }

  function mediaImg(info, alt) {
    var img = el("img", "pixel");
    img.src = BASE + info.image;
    img.width = info.size[0]; img.height = info.size[1];
    img.style.setProperty("--w", info.size[0]);
    img.style.setProperty("--h", info.size[1]);
    img.alt = alt || "";
    img.loading = "lazy";
    return img;
  }

  function icons() {
    var host = $("[data-icons]");
    if (!host) return;
    D.icons.forEach(function (icon) {
      var img = mediaImg(icon, "");
      img.title = icon.name;
      host.appendChild(img);
    });
    refit(host);
  }

  /* ---------------------------------------------------------------- hero: still, or the 4 s loop */

  function hero() {
    var img = $("[data-hero]");
    var info = D.media.hero;
    if (!img || !info) return;
    var toggle = $("[data-hero-toggle]");
    var wanted = true;
    function show() {
      var on = wanted && motion && !!info.loop;
      var src = BASE + (on ? info.loop : info.still);
      if (img.getAttribute("src") !== src) img.setAttribute("src", src);
      if (toggle) {
        toggle.setAttribute("aria-pressed", on ? "true" : "false");
        toggle.querySelector("b").textContent = on ? "on" : "off";
      }
    }
    if (toggle && info.loop) {
      toggle.hidden = false;
      toggle.addEventListener("click", function () {
        if (!motion) { setMotion(true); wanted = true; } else { wanted = !wanted; }
        show();
      });
    }
    motionListeners.push(show);
    if (info.loop && motion) {            /* fetch the loop first, so the poster never flashes to blank */
      var pre = new Image();
      pre.onload = show;
      pre.src = BASE + info.loop;
    } else show();
  }

  /* JSON reports are highlighted here; the text itself comes verbatim from the generator. */
  function highlightJson(text) {
    var out = "";
    var re = /("(?:[^"\\]|\\.)*")(\s*:)?|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|\b(true|false|null)\b|(\.\.\.)|([{}\[\],])|([^"\d{}\[\],.tfn-]+|.)/g;
    var m;
    while ((m = re.exec(text))) {
      if (m[1]) out += '<span class="' + (m[2] ? "tok-key" : "tok-str") + '">' + esc(m[1]) + "</span>" + (m[2] ? '<span class="tok-punct">' + m[2] + "</span>" : "");
      else if (m[3]) out += '<span class="tok-num">' + m[3] + "</span>";
      else if (m[4]) out += '<span class="tok-const">' + m[4] + "</span>";
      else if (m[5]) out += '<span class="tok-ell">...</span>';
      else if (m[6]) out += '<span class="tok-punct">' + m[6] + "</span>";
      else out += esc(m[7]);
    }
    return out;
  }
  function esc(s) { return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
  /* The human summary, verbatim. Only its marks are tinted: the check, the cross, "error:" and
     the "Next:" hints, which a terminal shows dimmed. */
  function highlightHuman(text) {
    var next = false;
    return text.split("\n").map(function (line) {
      if (/^Next:/.test(line)) next = true;
      var html = esc(line)
        .replace(/^(\s*)✓/, '$1<span class="h-ok">✓</span>')
        .replace(/^(\s*)✗/, '$1<span class="h-bad">✗</span>')
        .replace(/^error:/, '<span class="h-bad">error:</span>');
      return '<span class="' + (next ? "h-next" : /^\S/.test(line) ? "h-lead" : "out") + '">' + html + "</span>";
    }).join("\n");
  }

  function copyText(text, button) {
    function done() {
      var old = button.textContent;
      button.textContent = "Copied";
      button.classList.add("done");
      window.setTimeout(function () { button.textContent = old; button.classList.remove("done"); }, 1400);
    }
    function fallback() {
      var area = el("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      try { document.execCommand("copy"); done(); } catch (e) { /* nothing else to try */ }
      document.body.removeChild(area);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, fallback);
    else fallback();
  }

  /* A transcript shows what a person sees on a terminal: the command and its plain summary. The
     JSON report the same command prints when piped sits behind "Show JSON". data-view="json" shows
     only the report (the scripting section), data-view="both" shows the two one after the other. */
  function terminals() {
    $$("[data-term]").forEach(function (host) {
      var t = D.terminal[host.getAttribute("data-term")];
      if (!t) return;
      var view = host.getAttribute("data-view") || "human";
      if (!t.human) view = "json";
      var head = el("div", "term-head px");
      var dots = el("span", "dots");
      dots.setAttribute("aria-hidden", "true");
      dots.innerHTML = "<i></i><i></i><i></i>";
      head.appendChild(dots);
      head.appendChild(el("span", "title", host.getAttribute("data-title") || "mode8"));
      var kind = t.exit === 0 ? "ok" : t.exit === 1 ? "check" : "bad";
      head.appendChild(el("span", "exit " + kind, "exit " + t.exit));
      var copy = el("button", "copy-btn", "Copy");
      copy.type = "button";
      copy.setAttribute("aria-label", "Copy the command");
      copy.addEventListener("click", function () { copyText(t.cmd.replace(/\\\n\s*/g, ""), copy); });
      head.appendChild(copy);
      host.appendChild(head);
      var prompt = '<span class="ps">$ </span><span class="cmd">' + esc(t.cmd) + "</span>";
      var json = '<span class="out">' + highlightJson(t.out) + "</span>";
      var pre = el("pre");
      if (view === "json") {
        pre.innerHTML = prompt + "\n" + json;
        host.appendChild(pre);
        return;
      }
      pre.innerHTML = prompt + "\n" + highlightHuman(t.human);
      host.appendChild(pre);
      if (view === "both") {
        host.appendChild(el("p", "term-note px", "Piped, the same command prints"));
        var piped = el("pre");
        piped.innerHTML = json;
        host.appendChild(piped);
        return;
      }
      var fold = el("details", "term-json");
      var summary = el("summary", "px");
      summary.appendChild(el("span", "closed", "Show JSON"));
      summary.appendChild(el("span", "open", "Hide JSON"));
      summary.appendChild(el("small", null, "what a script reads"));
      fold.appendChild(summary);
      var body = el("pre");
      body.innerHTML = json;
      fold.appendChild(body);
      host.appendChild(fold);
    });
    /* a command quoted in a sentence: the line the build really ran, on one line */
    $$("[data-cmd]").forEach(function (node) {
      var t = D.terminal[node.getAttribute("data-cmd")];
      if (t) node.textContent = node.hasAttribute("data-cmd-wrap") ? t.cmd.replace(/\n {4}/g, "\n  ") : t.cmd.replace(/ \\\n\s*/g, " ");
    });
    $$("[data-copy]").forEach(function (button) {
      button.addEventListener("click", function () {
        var pre = button.closest(".code").querySelector("pre");
        copyText(pre.textContent, button);
      });
    });
  }

  function fileLists() {
    var sizes = {};
    D.export_files.forEach(function (f) { sizes[f.name] = f.bytes; });
    $$("[data-files]").forEach(function (ul) {
      ul.getAttribute("data-files").split(",").forEach(function (name) {
        var li = el("li", null, name);
        if (sizes[name] != null) {
          var kb = sizes[name] >= 1024 ? (sizes[name] / 1024).toFixed(1) + " kB" : sizes[name] + " B";
          li.appendChild(el("small", null, kb));
        }
        ul.appendChild(li);
      });
    });
  }

  function journal() {
    var host = $("[data-journal]");
    if (!host) return;
    D.journal.forEach(function (entry) {
      var li = el("li");
      li.appendChild(el("span", "actor " + entry.actor, entry.actor));
      li.appendChild(el("span", "op", entry.op));
      li.appendChild(el("span", "asset", entry.asset));
      host.appendChild(li);
    });
  }

  /* ---------------------------------------------------------------- logo: try a palette on */

  function luminance(hex) {
    var n = parseInt(hex.slice(1), 16);
    return 0.2126 * (n >> 16 & 255) + 0.7152 * (n >> 8 & 255) + 0.0722 * (n & 255);
  }
  function logoPalette(colors) {
    var logo = $("[data-logo]");
    if (!logo) return;
    var names = ["--k-shadow", "--k-body", "--k-light", "--k-ink"];
    if (!colors) { names.forEach(function (n) { logo.style.removeProperty(n); }); return; }
    var ramp = colors.slice().sort(function (a, b) { return luminance(a) - luminance(b); });
    var at = function (f) { return ramp[Math.min(ramp.length - 1, Math.round(f * (ramp.length - 1)))]; };
    var body = at(0.62);
    logo.style.setProperty("--k-shadow", at(0.25));
    logo.style.setProperty("--k-body", body);
    logo.style.setProperty("--k-light", at(1));
    logo.style.setProperty("--k-ink", luminance(body) > 110 ? "#0d0f18" : "#ffffff");
  }

  function swatches(colors) {
    var bar = el("span", "swatches");
    bar.setAttribute("aria-hidden", "true");
    colors.forEach(function (c) { var i = el("i"); i.style.background = c; bar.appendChild(i); });
    return bar;
  }
  function paletteColors(name) {
    var found = D.palettes.filter(function (p) { return p.name === name; })[0];
    return found ? found.colors : [];
  }

  function palettes() {
    var host = $("[data-palettes]");
    var sticky = null;
    if (host) {
      D.palettes.forEach(function (p) {
        var b = el("button", "swatch-btn");
        b.type = "button";
        b.setAttribute("aria-pressed", "false");
        b.setAttribute("aria-label", p.name + ", " + p.colors.length + " colors. Try it on the logo.");
        var name = el("span", "name", p.name);
        name.appendChild(el("span", "count", String(p.colors.length)));
        b.appendChild(name);
        b.appendChild(swatches(p.colors));
        var show = function () { logoPalette(p.colors); };
        var hide = function () { logoPalette(sticky); };
        b.addEventListener("pointerenter", show);
        b.addEventListener("focus", show);
        b.addEventListener("pointerleave", hide);
        b.addEventListener("blur", hide);
        b.addEventListener("click", function () {
          var on = b.getAttribute("aria-pressed") !== "true";
          $$(".swatch-btn", host).forEach(function (x) { x.setAttribute("aria-pressed", "false"); });
          b.setAttribute("aria-pressed", on ? "true" : "false");
          sticky = on ? p.colors : null;
          logoPalette(sticky);
        });
        host.appendChild(b);
      });
    }
    /* hovering the logo itself cycles the bundled palettes */
    var logo = $("[data-logo]");
    if (logo) {
      var timer = null, i = 0;
      logo.addEventListener("pointerenter", function () {
        if (!motion || timer) return;
        timer = window.setInterval(function () { logoPalette(D.palettes[i++ % D.palettes.length].colors); }, 380);
      });
      logo.addEventListener("pointerleave", function () {
        window.clearInterval(timer); timer = null; logoPalette(sticky);
      });
    }
  }

  /* ---------------------------------------------------------------- MODE 1: blockout -> sprite */

  function draftToSprite() {
    var host = $("[data-d2s]");
    if (!host) return;
    var pair = $("[data-d2s-pair]", host);
    var blockoutImg = $("[data-d2s-blockout]", host);
    var spriteImg = $("[data-d2s-sprite]", host);
    var overlay = $("[data-d2s-overlay]", host);
    var hold = $("[data-d2s-hold]", host);
    var compare = $("[data-d2s-compare]", host);
    var outline = $("[data-d2s-outline]", host);
    var shown = $("[data-d2s-shown]", host);
    var current = null, flipped = false, latched = false, outlined = false;

    function size(node, d) {
      node.width = d.size[0]; node.height = d.size[1];
      node.style.setProperty("--w", d.size[0]);
      node.style.setProperty("--h", d.size[1]);
    }
    /* One whole-number scale for both frames: the largest that fits side by side. If that would
       be 1x on a narrow screen, the frames stack instead, so the art is never shown tiny. */
    function fit() {
      if (!current) return;
      var w = current.size[0], h = current.size[1];
      var room = pair.getBoundingClientRect().width;
      var gap = parseFloat(getComputedStyle(pair).columnGap) || 0;
      var side = Math.min(4, Math.floor(((room - gap) / 2 - 16) / w), Math.floor(300 / h));
      var stacked = Math.min(3, Math.floor((room - 16) / w), Math.floor(300 / h));
      var stack = side < 2 && stacked >= 2;
      pair.classList.toggle("stack", stack);
      pair.style.setProperty("--s", Math.max(1, stack ? stacked : side));
      pair.style.setProperty("--stage-h", h);
    }
    function flip(on) {
      flipped = on;
      spriteImg.src = BASE + (on ? current.blockout : current.sprite);
      shown.textContent = on ? "Blockout, for comparison" : "Sprite";
      compare.setAttribute("aria-pressed", on ? "true" : "false");
    }
    /* the blockout's outline, tinted at 40%, on a canvas that sits exactly on the sprite */
    function drawOutline() {
      overlay.hidden = !outlined;
      if (!outlined) return;
      var d = current;
      loadImage(d.blockout_data).then(function (img) {
        if (d !== current) return;
        var w = d.size[0], h = d.size[1];
        var off = document.createElement("canvas");
        off.width = w; off.height = h;
        var o = off.getContext("2d");
        o.drawImage(img, 0, 0);
        var a = o.getImageData(0, 0, w, h).data;
        var solid = function (x, y) { return x >= 0 && y >= 0 && x < w && y < h && a[(y * w + x) * 4 + 3] > 127; };
        var c = overlay.getContext("2d");
        c.clearRect(0, 0, w, h);
        c.fillStyle = "rgba(94, 230, 200, 0.4)";
        for (var y = 0; y < h; y++) for (var x = 0; x < w; x++) {
          if (solid(x, y) && !(solid(x - 1, y) && solid(x + 1, y) && solid(x, y - 1) && solid(x, y + 1))) c.fillRect(x, y, 1, 1);
        }
      });
    }

    function show(name) {
      var d = D.d2s.filter(function (x) { return x.name === name; })[0];
      if (!d) return;
      current = d;
      latched = false;
      $$("[data-d2s-pick]", host).forEach(function (b) { b.setAttribute("aria-pressed", b.getAttribute("data-d2s-pick") === name ? "true" : "false"); });
      var title = name.charAt(0).toUpperCase() + name.slice(1);
      [blockoutImg, spriteImg, overlay].forEach(function (node) { size(node, d); });
      blockoutImg.src = BASE + d.blockout;
      blockoutImg.alt = d.placeholder ? "Placeholder for the " + name + " blockout" : "The " + name + "'s pose blockout";
      spriteImg.alt = d.placeholder ? "Placeholder for the " + name + " sprite" : "The generated " + name + " sprite";
      flip(false);
      fit();
      drawOutline();
      $("[data-d2s-archetype]", host).textContent = "mode8 draft " + d.archetype;

      var card = document;
      var checks = $("[data-d2s-checks]", card);
      checks.textContent = "";
      var failed = 0, waiting = 0;
      d.checks.forEach(function (c) {
        var li = el("li", c.state);
        li.appendChild(el("i"));
        li.appendChild(el("b", null, c.label));
        li.appendChild(el("span", null, c.state === "pending" ? "pending" : c.detail));
        checks.appendChild(li);
        if (c.state === "fail") failed++;
        if (c.state === "pending") waiting++;
      });
      var verdict = $("[data-d2s-verdict]", card);
      verdict.textContent = waiting ? "pending" : failed ? "fail" : "pass";
      verdict.className = "tag px " + (waiting ? "wait" : failed ? "fail" : "pass");
      $("[data-d2s-prompt]", card).textContent = d.prompt;
      $("[data-d2s-size]", card).textContent = d.size[0] + "×" + d.size[1];
      $("[data-d2s-palette]", card).textContent = d.palette;
      $("[data-d2s-seed]", card).textContent = d.seed;
      $("[data-d2s-source]", card).textContent = d.placeholder
        ? "The checks fill in when " + title.toLowerCase() + " art is generated. The prompt, seed and palette are the ones it will be made with."
        : "Read from the reports of mode8 gen and mode8 lint for these exact files.";

      var cands = $("[data-d2s-cands]");
      cands.textContent = "";
      var run = (D.runs || {})[name] || { candidates: d.candidates, kept: d.chosen, size: d.size };
      candidateItems(run, title).forEach(function (li) { cands.appendChild(li); });
      refit(cands);
      var note = $("[data-d2s-run-note]");
      if (note) note.textContent = runNote(run);
      [$(".tabs", host), $("[data-d2s-cands-title]")].forEach(function (node) {   /* tag the pair and the candidates */
        if (!node) return;
        var old = node.querySelector(":scope > .temp-tag");
        if (old) old.remove();
        if (d.placeholder) node.appendChild(tempTag({ placeholder: true }));
      });
    }

    /* Compare: momentary while a pointer holds the button or the sprite; a keyboard press latches it */
    function press(e) { if (e.pointerType === "mouse" && e.button !== 0) return; flip(true); }
    function release() { if (!latched) flip(false); }
    [compare, hold].forEach(function (node) {
      node.addEventListener("pointerdown", press);
      ["pointerup", "pointerleave", "pointercancel"].forEach(function (name) { node.addEventListener(name, release); });
      node.addEventListener("contextmenu", function (e) { e.preventDefault(); });
    });
    compare.addEventListener("click", function (e) {
      if (e.detail !== 0) return;                 /* a pointer click already flipped and released */
      latched = !latched;
      flip(latched);
    });
    outline.addEventListener("click", function () {
      outlined = !outlined;
      outline.setAttribute("aria-pressed", outlined ? "true" : "false");
      drawOutline();
    });
    $$("[data-d2s-pick]", host).forEach(function (b) {
      b.addEventListener("click", function () { show(b.getAttribute("data-d2s-pick")); });
    });
    window.addEventListener("resize", fit);
    show("knight");
  }

  /* ---------------------------------------------------------------- the whole run behind an image

     D.runs has, for every generated image, the command, the prompt and seed, every candidate of
     its one run, which one mode8 ranked first and which one the page shows. The d2s section lays
     the knight, wolf and slime runs out in the page; every other image has a button that opens
     the same sheet in a dialog. */

  function candidateItems(run, title) {
    return run.candidates.map(function (file, i) {
      var kept = run.kept === i + 1, first = run.ranked_first === i + 1;
      var li = el("li", kept ? "chosen" : null);
      var fig = el("figure");
      var screen = el("div", "screen");
      screen.appendChild(mediaImg({ image: file, size: run.size },
        title + " candidate " + (i + 1) + (kept ? ", the one shown on this page" : "")));
      fig.appendChild(screen);
      var cap = el("figcaption", "px", "Candidate " + (i + 1));
      if (kept) cap.appendChild(el("b", null, "shown"));
      if (first && !kept) cap.appendChild(el("i", null, "ranked first"));
      fig.appendChild(cap);
      li.appendChild(fig);
      return li;
    });
  }
  function runNote(run) {
    if (run.placeholder) return "The candidates appear here when this image is generated.";
    var n = run.candidates.length;
    var text = "One run, " + n + " candidate" + (n === 1 ? "" : "s") + ". ";
    if (run.ranked_first && run.kept && run.ranked_first !== run.kept)
      text += "Mode 8 ranked candidate " + run.ranked_first + " first; a person picked candidate " + run.kept + ". ";
    else if (run.kept) text += "Candidate " + run.kept + " is the one Mode 8 ranked first, and the one shown. ";
    if (run.pending) text += "This image waits for a redraw: " + run.pending + ".";
    return text;
  }
  function runSheets() {
    var dialog = $("[data-sheet-dialog]");
    var buttons = $$("[data-sheet]");
    if (!dialog || !dialog.showModal || !D.runs) return;
    var body = $("[data-sheet-body]", dialog), heading = $("[data-sheet-title]", dialog);
    /* the sentence under the gallery says what is true today: the rule, and whether every image meets it */
    var met = Object.keys(D.runs).every(function (id) { return !D.runs[id].rule_breaks.length && !D.runs[id].placeholder; });
    var line = $("[data-rule-line]"), open = $("[data-rule-open]");
    if (line && open) { line.hidden = !met; open.hidden = met; }
    function section(id) {
      var run = D.runs[id];
      var box = el("section", "sheet-run");
      var name = id.replace(/^icon_/, "").replace(/_/g, " ");
      var h = el("h3", null, name);
      h.appendChild(el("span", "px", run.art_type + " · " + run.size.join("×") + " · seed " + run.seed));
      box.appendChild(h);
      box.appendChild(el("p", "sheet-prompt", run.prompt));
      var cmd = el("pre", "sheet-cmd");
      cmd.appendChild(el("code", null, run.command));
      box.appendChild(cmd);
      var row = el("ol", "cands");
      row.style.setProperty("--s", run.size[0] >= 64 ? 2 : 3);      /* one row of candidates where it fits */
      if (run.blockout) {
        var li = el("li", "draft");
        var fig = el("figure");
        var screen = el("div", "screen");
        screen.appendChild(mediaImg({ image: run.blockout, size: run.size }, "The " + name + " blockout the run started from"));
        fig.appendChild(screen);
        fig.appendChild(el("figcaption", "px", "Blockout"));
        li.appendChild(fig);
        row.appendChild(li);
      }
      candidateItems(run, name).forEach(function (item) { row.appendChild(item); });
      box.appendChild(row);
      box.appendChild(el("p", "fine", runNote(run)));
      return box;
    }
    buttons.forEach(function (button) {
      var ids = button.getAttribute("data-sheet").split(",").filter(function (id) { return D.runs[id]; });
      if (!ids.length) return;
      var total = ids.reduce(function (n, id) { return n + D.runs[id].candidates.length; }, 0);
      button.textContent = "All " + total + " candidates";
      button.hidden = false;
      button.addEventListener("click", function () {
        body.textContent = "";
        heading.textContent = ids.length === 1 ? "The whole run" : "The whole run, " + ids.length + " images";
        ids.forEach(function (id) { body.appendChild(section(id)); });
        dialog.showModal();
        body.scrollTop = 0;
      });
    });
    $("[data-sheet-close]", dialog).addEventListener("click", function () { dialog.close(); });
    dialog.addEventListener("click", function (e) { if (e.target === dialog) dialog.close(); });   /* the backdrop */
  }

  function terrainSets() {
    var host = $("[data-terrain-sets]");
    if (!host || !D.terrain) return;
    D.terrain.sets.forEach(function (set) {
      var fig = el("figure", "terrain-set");
      var head = el("h4", null, set.name);
      head.appendChild(el("small", null, set.variants.length + " variants + edge set"));
      fig.appendChild(head);
      var screen = el("div", "screen");
      var variants = el("div", "part");
      var row = el("div", "row");
      set.variants.forEach(function (file, i) {
        row.appendChild(mediaImg({ image: file, size: set.size }, set.name + " tile, variant " + (i + 1)));
      });
      variants.appendChild(row);
      var edges = el("div", "part edges");
      if (set.sample) edges.appendChild(mediaImg({ image: set.sample, size: set.sample_size }, "A patch of " + set.name + " laid out from its 47-tile edge set"));
      else edges.appendChild(mediaImg({ image: set.edges, size: set.edges_size }, "The " + set.name + " edge set"));
      screen.appendChild(variants);
      screen.appendChild(edges);
      fig.appendChild(screen);
      host.appendChild(fig);
      if (set.placeholder || set.pending) head.appendChild(tempTag(set));
    });
  }

  /* ---------------------------------------------------------------- MODE 2: animation */

  function animation() {
    var host = $('[data-player="knight"]');
    if (host) whenNear(host, function () {
      var canvas = $("[data-player-canvas]", host);
      var label = $("[data-player-frame]", host);
      var player = new Player(canvas, D.knight, "knight_atlas.png");
      player.onframe = function (name) { label.textContent = name; };
      var bar = $("[data-player-anims]", host);
      var order = ["walk", "idle", "attack", "jump", "hurt"].filter(function (n) { return D.knight.animations[n]; });
      order.forEach(function (name) {
        var b = el("button", "btn small", name);
        b.type = "button";
        b.setAttribute("aria-pressed", "false");
        b.addEventListener("click", function () {
          $$("button", bar).forEach(function (x) { x.setAttribute("aria-pressed", "false"); });
          b.setAttribute("aria-pressed", "true");
          player.setAnimation(name);
        });
        bar.appendChild(b);
      });
      bar.firstChild.setAttribute("aria-pressed", "true");
      player.setAnimation(order[0]);
      var toggle = $("[data-player-toggle]", host);
      function label2() {
        var on = player.playing && motion;
        toggle.textContent = on ? "Pause" : "Play";
        toggle.setAttribute("aria-pressed", on ? "true" : "false");
      }
      toggle.addEventListener("click", function () {
        if (!motion) { setMotion(true); player.playing = true; } else { player.playing = !player.playing; }
        label2();
      });
      motionListeners.push(label2);
      label2();
      var boxes = $("[data-player-boxes]", host);
      boxes.addEventListener("click", function () {
        player.boxes = !player.boxes;
        boxes.setAttribute("aria-pressed", player.boxes ? "true" : "false");
        player.draw();
      });
    });

    $$("[data-mini]").forEach(function (fig) {
      whenNear(fig, function () {
        var key = fig.getAttribute("data-mini");
        var player = new Player($("canvas", fig), D[key], key + "_atlas.png");
        var want = fig.getAttribute("data-anim");
        player.setAnimation(D[key].animations[want] ? want : Object.keys(D[key].animations)[0]);
      });
    });

    var zoom = $("[data-css-zoom]");
    if (zoom) {
      var f = D.knight.frames[Object.keys(D.knight.frames)[0]];
      zoom.style.width = f[2] + "px";
      zoom.style.height = f[3] + "px";
    }

    var mascot = $("[data-mascot]");
    if (mascot) whenNear(mascot, function () {
      var player = new Player($("canvas", mascot), D.slime, "slime_atlas.png");
      var note = $("[data-mascot-note]");
      var quips = [
        "Still doesn\u2019t talk.",
        "100% deterministic squash-and-stretch. Zero tokens burned.",
        "He\u2019s not a chatbot. Please stop poking him.",
        "Okay, now you\u2019re just procrastinating on your game.",
      ];
      var pokes = 0;
      player.setAnimation("idle");
      mascot.addEventListener("click", function () {
        player.setAnimation("flare");
        player.ondone = function () { player.setAnimation("idle"); };
        if (note) note.textContent = quips[pokes++ % quips.length];
        if (!motion) { player.index = 0; player.draw(); window.setTimeout(function () { player.ondone = null; player.setAnimation("idle"); }, 500); }
      });
    });
  }

  /* ---------------------------------------------------------------- MODE 3: palette swap */

  function swap() {
    var host = $("[data-swap]");
    if (host) whenNear(host, function () {
      var player = new Player($("[data-swap-canvas]", host), D.knight, "knight_atlas.png");
      player.setAnimation("walk");
      var chips = $("[data-swap-chips]", host);
      D.swaps.forEach(function (s, i) {
        var b = el("button", "swatch-btn");
        b.type = "button";
        b.setAttribute("aria-pressed", i === 0 ? "true" : "false");
        b.appendChild(el("span", "name", s.palette + (s.original ? " (original)" : "")));
        b.appendChild(swatches(paletteColors(s.palette)));
        b.addEventListener("click", function () {
          $$("button", chips).forEach(function (x) { x.setAttribute("aria-pressed", "false"); });
          b.setAttribute("aria-pressed", "true");
          player.setImage(s.atlas);
        });
        b.addEventListener("pointerenter", function () { loadImage(s.atlas); });
        chips.appendChild(b);
      });
    });
  }

  /* ---------------------------------------------------------------- lighting: a light over the exported normal map */

  function lighting() {
    var host = $("[data-lit]");
    if (!host || !D.lighting) return;
    host.hidden = false;
    var L = D.lighting, W = L.size[0], H = L.size[1];
    $("[data-lit-sprite]", host).src = BASE + L.sprite;
    $("[data-lit-normal]", host).src = BASE + L.normal;
    whenNear(host, function () {
      var stage = $("[data-lit-stage]", host), canvas = $("[data-lit-canvas]", host), lamp = $("[data-lit-lamp]", host);
      var ctx = canvas.getContext("2d");
      function pixels(img) {
        var c = document.createElement("canvas");
        c.width = W; c.height = H;
        var x = c.getContext("2d");
        x.drawImage(img, 0, 0);
        return x.getImageData(0, 0, W, H).data;
      }
      Promise.all([loadImage(L.sprite_data), loadImage(L.normal_data)]).then(function (imgs) {
        var base = pixels(imgs[0]), normal = pixels(imgs[1]);
        var out = ctx.createImageData(W, H);
        var light = { x: W * 0.15, y: H * 0.2 }, held = false, t0 = null;
        function draw() {
          for (var y = 0; y < H; y++) for (var x = 0; x < W; x++) {
            var i = (y * W + x) * 4;
            out.data[i + 3] = base[i + 3];
            if (!base[i + 3]) continue;
            /* the normal map: red is x, green is y (up), blue points at the viewer */
            var nx = normal[i] / 127.5 - 1, ny = 1 - normal[i + 1] / 127.5, nz = normal[i + 2] / 127.5 - 1;
            var lx = light.x - x, ly = light.y - y, lz = 26;
            var d = Math.sqrt(lx * lx + ly * ly + lz * lz);
            var k = Math.max(0, (nx * lx + ny * ly + nz * lz) / d);
            var fall = 1 / (1 + (d * d) / 5200);
            var gain = 0.3 + 1.45 * k * fall;
            /* four steps, so the light stays as crisp as the sprite */
            gain = Math.round(gain * 5) / 5;
            out.data[i] = Math.min(255, base[i] * gain * 1.04);
            out.data[i + 1] = Math.min(255, base[i + 1] * gain * 0.97);
            out.data[i + 2] = Math.min(255, base[i + 2] * gain * 0.86);
          }
          ctx.putImageData(out, 0, 0);
          var r = canvas.getBoundingClientRect(), s = stage.getBoundingClientRect();
          lamp.style.left = (r.left - s.left + light.x / W * r.width) + "px";
          lamp.style.top = (r.top - s.top + light.y / H * r.height) + "px";
        }
        function place(ev) {
          var r = canvas.getBoundingClientRect();
          light.x = Math.max(-W * 0.6, Math.min(W * 1.6, (ev.clientX - r.left) / r.width * W));
          light.y = Math.max(-H * 0.4, Math.min(H * 1.3, (ev.clientY - r.top) / r.height * H));
          held = true;
          draw();
        }
        stage.addEventListener("pointermove", place);
        stage.addEventListener("pointerdown", place);
        stage.addEventListener("pointerleave", function () { held = false; });
        function orbit(now) {      /* until someone takes the light, it circles on its own */
          if (t0 === null) t0 = now;
          if (!held && motion) {
            var a = (now - t0) / 1600;
            light.x = W / 2 + Math.cos(a) * W * 0.75;
            light.y = H * 0.4 + Math.sin(a) * H * 0.45;
            draw();
          }
          window.requestAnimationFrame(orbit);
        }
        draw();
        window.requestAnimationFrame(orbit);
      });
    });
  }

  /* ---------------------------------------------------------------- MODE 4: autotile painter */

  function autotile() {
    var host = $("[data-autotile]");
    if (host) whenNear(host, function () {
      var canvas = $("[data-autotile-canvas]", host);
      var ctx = canvas.getContext("2d");
      var status = $("[data-autotile-status]", host);
      var sheetImg = $("[data-autotile-sheet]", host);
      var stage = canvas.parentNode;
      if (!D.autotiles.length) { host.hidden = true; return; }
      var terrain = D.autotiles[0];
      var img = null;
      var T = terrain.tile_size[0];
      var ROWS = 9, cols = 0, grid = [], cursor = { x: 0, y: 0 }, focused = false;

      function filled(x, y) { return x >= 0 && y >= 0 && x < cols && y < ROWS && grid[y][x]; }
      function mask(x, y) {
        var b = terrain.bits;
        var n = filled(x, y - 1), e = filled(x + 1, y), s = filled(x, y + 1), w = filled(x - 1, y);
        var m = (n ? b.n : 0) | (e ? b.e : 0) | (s ? b.s : 0) | (w ? b.w : 0);
        /* blob47: a corner only counts when both edges beside it are filled */
        if (n && e && filled(x + 1, y - 1)) m |= b.ne;
        if (s && e && filled(x + 1, y + 1)) m |= b.se;
        if (s && w && filled(x - 1, y + 1)) m |= b.sw;
        if (n && w && filled(x - 1, y - 1)) m |= b.nw;
        return m;
      }
      function draw() {
        ctx.imageSmoothingEnabled = false;
        ctx.fillStyle = "#0b0c1c";
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.fillStyle = "#11132a";
        for (var gy = 0; gy < ROWS; gy++) for (var gx = 0; gx < cols; gx++) if ((gx + gy) % 2) ctx.fillRect(gx * T, gy * T, T, T);
        var used = {}, count = 0;
        if (img) {
          for (var y = 0; y < ROWS; y++) for (var x = 0; x < cols; x++) {
            if (!grid[y][x]) continue;
            var m = mask(x, y), at = terrain.mask_to_tile[m];
            if (!at) continue;
            used[m] = 1; count++;
            ctx.drawImage(img, at[0] * T, at[1] * T, T, T, x * T, y * T, T, T);
          }
        }
        if (focused) {
          ctx.fillStyle = "#5ee6c8";
          var cx = cursor.x * T, cy = cursor.y * T;
          ctx.fillRect(cx, cy, T, 1); ctx.fillRect(cx, cy + T - 1, T, 1);
          ctx.fillRect(cx, cy, 1, T); ctx.fillRect(cx + T - 1, cy, 1, T);
        }
        status.textContent = count + " cells painted, using " + Object.keys(used).length + " of the 47 tiles.";
      }
      function blank() { grid = []; for (var y = 0; y < ROWS; y++) { grid.push([]); for (var x = 0; x < cols; x++) grid[y].push(0); } }

      /* The opening board spells MODE 8 (or just 8 on a narrow screen) in the exported bitmap font. */
      function spell() {
        blank();
        return loadImage(D.font.data_url).then(function (font) {
          var text = cols >= 34 ? "MODE 8" : cols >= 13 ? "M8" : "8";
          var off = document.createElement("canvas");
          off.width = font.width; off.height = font.height;
          var o = off.getContext("2d");
          o.drawImage(font, 0, 0);
          var px = o.getImageData(0, 0, off.width, off.height).data;
          var width = 0, top = 99, i, g;
          for (i = 0; i < text.length; i++) {
            g = D.font.glyphs[text.charCodeAt(i)];
            if (!g) continue;
            width += g[6];
            if (text[i] !== " ") top = Math.min(top, g[5]);
          }
          var pen = Math.floor((cols - width) / 2), y0 = 1 - (top === 99 ? 0 : top);
          for (i = 0; i < text.length; i++) {
            g = D.font.glyphs[text.charCodeAt(i)];
            if (!g) continue;
            if (text[i] !== " ") {
              for (var gy = 0; gy < g[3]; gy++) for (var gx = 0; gx < g[2]; gx++) {
                var tx = pen + gx + g[4], ty = y0 + gy + g[5];
                if (px[((g[1] + gy) * off.width + g[0] + gx) * 4 + 3] > 0 && ty >= 0 && ty < ROWS && tx >= 0 && tx < cols) grid[ty][tx] = 1;
              }
            }
            pen += g[6];
          }
          draw();
        });
      }
      function shuffle() {
        blank();
        var seed = (Date.now() & 0xffff) || 1;
        function rnd() { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; }
        for (var y = 0; y < ROWS; y++) for (var x = 0; x < cols; x++) grid[y][x] = rnd() < 0.5 ? 1 : 0;
        for (var pass = 0; pass < 3; pass++) {
          var next = [];
          for (var yy = 0; yy < ROWS; yy++) {
            next.push([]);
            for (var xx = 0; xx < cols; xx++) {
              var n = 0;
              for (var dy = -1; dy <= 1; dy++) for (var dx = -1; dx <= 1; dx++) if ((dx || dy) && filled(xx + dx, yy + dy)) n++;
              next[yy].push(n >= 5 || (n === 4 && grid[yy][xx]) ? 1 : 0);
            }
          }
          grid = next;
        }
        draw();
      }
      function layout() {
        var scale = 2;
        var room = stage.clientWidth - 32;
        var next = Math.max(8, Math.min(46, Math.floor(room / (T * scale))));
        if (next === cols) return false;
        cols = next;
        canvas.width = cols * T; canvas.height = ROWS * T;
        canvas.style.setProperty("--w", canvas.width);
        canvas.style.setProperty("--h", canvas.height);
        canvas.style.setProperty("--s", scale);
        cursor.x = Math.min(cursor.x, cols - 1);
        return true;
      }
      function cellAt(e) {
        var box = canvas.getBoundingClientRect();
        return { x: Math.floor((e.clientX - box.left) / box.width * cols), y: Math.floor((e.clientY - box.top) / box.height * ROWS) };
      }
      var painting = null;
      canvas.addEventListener("pointerdown", function (e) {
        var c = cellAt(e);
        if (c.x < 0 || c.y < 0 || c.x >= cols || c.y >= ROWS) return;
        painting = grid[c.y][c.x] ? 0 : 1;
        grid[c.y][c.x] = painting;
        cursor = c;
        canvas.setPointerCapture(e.pointerId);
        draw();
        e.preventDefault();
      });
      canvas.addEventListener("pointermove", function (e) {
        if (painting === null) return;
        var c = cellAt(e);
        if (c.x < 0 || c.y < 0 || c.x >= cols || c.y >= ROWS || grid[c.y][c.x] === painting) return;
        grid[c.y][c.x] = painting;
        draw();
      });
      ["pointerup", "pointercancel"].forEach(function (name) { canvas.addEventListener(name, function () { painting = null; }); });
      canvas.addEventListener("focus", function () { focused = true; draw(); });
      canvas.addEventListener("blur", function () { focused = false; draw(); });
      canvas.addEventListener("keydown", function (e) {
        var k = e.key;
        if (k === "ArrowLeft") cursor.x = Math.max(0, cursor.x - 1);
        else if (k === "ArrowRight") cursor.x = Math.min(cols - 1, cursor.x + 1);
        else if (k === "ArrowUp") cursor.y = Math.max(0, cursor.y - 1);
        else if (k === "ArrowDown") cursor.y = Math.min(ROWS - 1, cursor.y + 1);
        else if (k === " " || k === "Enter") grid[cursor.y][cursor.x] = grid[cursor.y][cursor.x] ? 0 : 1;
        else return;
        e.preventDefault();
        draw();
      });

      var bar = $("[data-autotile-terrains]", host);
      D.autotiles.forEach(function (t, i) {
        var b = el("button", "btn small", t.label);
        b.type = "button";
        b.setAttribute("aria-pressed", i === 0 ? "true" : "false");
        b.addEventListener("click", function () {
          $$("button", bar).forEach(function (x) { x.setAttribute("aria-pressed", "false"); });
          b.setAttribute("aria-pressed", "true");
          terrain = t;
          if (sheetImg) sheetImg.src = BASE + t.image;
          loadImage(t.image).then(function (im) { img = im; draw(); });
        });
        bar.appendChild(b);
      });
      $("[data-autotile-clear]", host).addEventListener("click", function () { blank(); draw(); });
      $("[data-autotile-random]", host).addEventListener("click", shuffle);

      layout();
      spell();
      loadImage(terrain.image).then(function (im) { img = im; draw(); });
      var resizeTimer = null;
      window.addEventListener("resize", function () {
        window.clearTimeout(resizeTimer);
        resizeTimer = window.setTimeout(function () { if (layout()) spell(); }, 150);
      });
    });
  }

  /* ---------------------------------------------------------------- MODE 4: VFX */

  function fx() {
    var host = $("[data-fx]");
    if (host) whenNear(host, function () {
      var players = [];
      [["knight", "sprite"], ["solo", "standalone"]].forEach(function (pair) {
        var set = D.fx[pair[0]];
        set.kinds.forEach(function (kind) {
          var fig = el("figure", "screen fx-cell");
          var first = set.frames[set.animations[kind].frames[0]];
          var canvas = el("canvas", "pixel");
          canvas.width = first[2]; canvas.height = first[3];
          canvas.style.setProperty("--w", first[2]);
          canvas.style.setProperty("--h", first[3]);
          canvas.setAttribute("role", "img");
          canvas.setAttribute("aria-label", kind.replace(/_/g, " ") + " effect, " + pair[1]);
          fig.appendChild(canvas);
          fig.appendChild(el("figcaption", "px", kind.replace(/_/g, " ")));
          host.appendChild(fig);
          tagHost(fig, mediaState(set.media));
          var p = new Player(canvas, set, set.image);
          p.setAnimation(kind);
          if (!motion) { p.index = Math.floor(p.frames.length / 2); p.draw(); }
          players.push(p);
        });
      });
      var toggle = $("[data-fx-toggle]");
      var playing = true;
      function label() {
        var on = playing && motion;
        toggle.textContent = on ? "Pause effects" : "Play effects";
        toggle.setAttribute("aria-pressed", on ? "true" : "false");
      }
      toggle.addEventListener("click", function () {
        if (!motion) { setMotion(true); playing = true; } else { playing = !playing; }
        players.forEach(function (p) { p.playing = playing; });
        label();
      });
      motionListeners.push(label);
      label();
    });
  }

  /* ---------------------------------------------------------------- MODE 5: UI kit + bitmap font */

  function uikit() {
    var host = $("[data-ui]");
    if (host) whenNear(host, function () {
      var stage = $(".ui-stage", host);
      var dialog = $("[data-ui-dialog]", host);
      var textCanvas = $("[data-ui-text]", host);
      var input = $("[data-ui-input]", host);
      var width = $("[data-ui-width]", host);
      var health = $("[data-ui-health]", host);
      var button = $("[data-ui-button]", host);
      var disabled = $("[data-ui-button-disabled]", host);
      var bar = $("[data-ui-bar]", host);
      var fill = $("[data-ui-bar-fill]", host);
      var kit = D.ui[0];
      var font = null;
      var F = D.font;

      function scale() { return parseInt(getComputedStyle(stage).getPropertyValue("--s"), 10) || 2; }
      function nine(node, piece, repeat) {
        var m = piece.margins, s = scale();
        node.style.borderWidth = m.map(function (v) { return v * s + "px"; }).join(" ");
        node.style.borderImage = 'url("' + abs(piece.image) + '") ' + m.join(" ") + " fill / " + m.map(function (v) { return v * s + "px"; }).join(" ") + " " + (repeat || "stretch");
      }
      function advance(ch) { var g = F.glyphs[ch.charCodeAt(0)] || F.glyphs[63]; return g[6]; }
      function measure(text) { var w = 0; for (var i = 0; i < text.length; i++) w += advance(text[i]); return w; }
      function wrap(text, max) {                      /* by the font's own advances: it may be proportional */
        var lines = [], line = "";
        text.split(/\s+/).forEach(function (word) {
          while (measure(word) > max && word.length > 1) {      /* a word wider than the box: hard-break it */
            if (line) { lines.push(line); line = ""; }
            var n = 1;
            while (n < word.length && measure(word.slice(0, n + 1)) <= max) n++;
            lines.push(word.slice(0, n));
            word = word.slice(n);
          }
          var probe = line ? line + " " + word : word;
          if (line && measure(probe) > max) { lines.push(line); line = word; } else line = probe;
        });
        if (line) lines.push(line);
        return lines.length ? lines : [""];
      }
      function drawText(canvas, lines, color) {
        var w = 1, lh = F.line_height;
        lines.forEach(function (l) { var x = 0; for (var i = 0; i < l.length; i++) x += advance(l[i]); w = Math.max(w, x); });
        canvas.width = w; canvas.height = Math.max(1, lines.length * lh);
        canvas.style.setProperty("--w", canvas.width);
        canvas.style.setProperty("--h", canvas.height);
        var c = canvas.getContext("2d");
        c.imageSmoothingEnabled = false;
        if (!font) return;
        lines.forEach(function (l, row) {
          var x = 0;
          for (var i = 0; i < l.length; i++) {
            var g = F.glyphs[l.charCodeAt(i)] || F.glyphs[63];
            c.drawImage(font, g[0], g[1], g[2], g[3], x + g[4], row * lh + g[5], g[2], g[3]);
            x += g[6];
          }
        });
        if (color) { c.globalCompositeOperation = "source-in"; c.fillStyle = color; c.fillRect(0, 0, canvas.width, canvas.height); c.globalCompositeOperation = "source-over"; }
      }
      function lightest(colors) { return colors.slice().sort(function (a, b) { return luminance(b) - luminance(a); })[0]; }

      function render() {
        var s = scale(), p = kit.pieces, colors = paletteColors(kit.palette);
        var ink = lightest(colors);
        var d = p.dialog_box;
        var max = Math.floor((stage.clientWidth - 24) / s);
        var dw = Math.max(d.min_size[0] + 24, Math.min(+width.value, max));
        dialog.style.width = dw * s + "px";
        nine(dialog, d);
        var inner = dw - d.margins[1] - d.margins[3];
        drawText(textCanvas, wrap(input.value || " ", inner - 2), ink);
        textCanvas.style.margin = s + "px";

        nine(button, p.button_normal);
        button.style.width = 44 * s + "px";
        drawText($("canvas", button), ["START"], ink);
        nine(disabled, p.button_disabled);
        disabled.style.width = 44 * s + "px";
        drawText($("canvas", disabled), ["LOCKED"], ink);
        disabled.querySelector("canvas").style.opacity = ".55";
        button.onpointerenter = function () { nine(button, p.button_hover); };
        button.onpointerleave = function () { nine(button, p.button_normal); };
        button.onpointerdown = function () { nine(button, p.button_pressed); };
        button.onpointerup = function () { nine(button, p.button_hover); };
        button.onfocus = function () { nine(button, p.button_hover); };
        button.onblur = function () { nine(button, p.button_normal); };
        button.onkeydown = function (e) { if (e.key === " " || e.key === "Enter") nine(button, p.button_pressed); };
        button.onkeyup = function () { nine(button, p.button_hover); };
        [button, disabled].forEach(function (b) { b.style.height = 16 * s + "px"; b.style.display = "inline-grid"; b.style.placeItems = "center"; b.style.boxSizing = "border-box"; });

        var frame = p.health_bar_frame, fl = p.health_bar_fill, barW = 64;
        nine(bar, frame);
        bar.style.width = barW * s + "px"; bar.style.height = frame.size[1] * s + "px"; bar.style.boxSizing = "border-box";
        /* the fill piece covers the bar's full height, like a Godot ProgressBar fill stylebox */
        var fw = Math.round(barW * (+health.value) / 100);
        nine(fill, fl);
        fill.style.boxSizing = "border-box";
        fill.style.left = -frame.margins[3] * s + "px";
        fill.style.top = -frame.margins[0] * s + "px";
        fill.style.bottom = "auto";
        fill.style.height = frame.size[1] * s + "px";
        fill.style.width = Math.max(fw, fl.min_size[0]) * s + "px";
        fill.style.display = fw > 0 ? "block" : "none";
      }

      var styles = $("[data-ui-styles]", host);
      D.ui.forEach(function (k, i) {
        var b = el("button", "btn small", k.style);
        b.type = "button";
        b.setAttribute("aria-pressed", i === 0 ? "true" : "false");
        b.title = "palette: " + k.palette;
        b.addEventListener("click", function () {
          $$("button", styles).forEach(function (x) { x.setAttribute("aria-pressed", "false"); });
          b.setAttribute("aria-pressed", "true");
          kit = k;
          render();
        });
        styles.appendChild(b);
      });
      [input, width, health].forEach(function (node) { node.addEventListener("input", render); });
      window.addEventListener("resize", render);
      loadImage(F.data_url).then(function (img) { font = img; render(); });
      render();
    });
  }

  /* ---------------------------------------------------------------- MODE 6: tabs */

  function tabs() {
    $$("[data-tabs]").forEach(function (host) {
      var list = $$('[role="tab"]', host);
      function select(tab, focus) {
        list.forEach(function (t) {
          var on = t === tab;
          t.setAttribute("aria-selected", on ? "true" : "false");
          t.tabIndex = on ? 0 : -1;
          document.getElementById(t.getAttribute("aria-controls")).hidden = !on;
        });
        if (focus) tab.focus();
      }
      list.forEach(function (tab, i) {
        tab.addEventListener("click", function () { select(tab); });
        tab.addEventListener("keydown", function (e) {
          var next = e.key === "ArrowRight" ? list[(i + 1) % list.length]
            : e.key === "ArrowLeft" ? list[(i - 1 + list.length) % list.length]
            : e.key === "Home" ? list[0] : e.key === "End" ? list[list.length - 1] : null;
          if (next) { e.preventDefault(); select(next, true); }
        });
      });
    });
  }

  /* ---------------------------------------------------------------- motion switch */

  var motionListeners = [];
  function setMotion(on) {
    motion = on;
    theme.write("mode8-motion", on ? "on" : "off");
    root.classList.toggle("no-motion", !on);
    $$("[data-motion-toggle]").forEach(function (b) {
      b.setAttribute("aria-pressed", on ? "true" : "false");
      var state = b.querySelector("b");
      if (state) state.textContent = on ? "on" : "off";
    });
    motionListeners.forEach(function (fn) { fn(); });
  }
  function motionSwitch() {
    $$("[data-motion-toggle]").forEach(function (b) { b.addEventListener("click", function () { setMotion(!motion); }); });
    root.classList.toggle("no-motion", !motion);
    $$("[data-motion-toggle]").forEach(function (b) {
      b.setAttribute("aria-pressed", motion ? "true" : "false");
      var state = b.querySelector("b");
      if (state) state.textContent = motion ? "on" : "off";
    });
  }

  /* ---------------------------------------------------------------- go */

  function start() {
    stats();
    motionSwitch();
    terminals();
    fileLists();
    journal();
    icons();
    hero();
    palettes();
    draftToSprite();
    runSheets();
    terrainSets();
    animation();
    swap();
    autotile();
    fx();
    uikit();
    lighting();
    tabs();
    mediaTags();
    fitPixels();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
