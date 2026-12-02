/* Renders the 6-model x 3-brief comparison grids and scoreboard on models.html. */
(function () {
  "use strict";
  const data = window.M8_BENCH;
  if (!data) return;

  const esc = (s) => String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  const fmt = (s) => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>");

  const badge = (status, label) =>
    `<span class="badge ${esc(status)}">${esc(label)}</span>`;

  // 1. Scoreboard
  const tbody = document.querySelector("[data-scoreboard]");
  if (tbody) {
    tbody.innerHTML = data.models.map((m) => `
      <tr>
        <td><span class="m-name">${esc(m.name)}</span><span class="m-tier">${esc(m.tier)} &middot; ${esc(m.harness)}</span></td>
        <td>${badge(m.b1.status, m.b1.status_label)}</td>
        <td>${badge(m.b2.status, m.b2.status_label)}</td>
        <td>${badge(m.b3.status, m.b3.status_label)}</td>
        <td class="m-take">${fmt(m.summary)}</td>
      </tr>
    `).join("");
  }

  // 2. Brief 1 — Cyberpunk Ronin Sprite + Walk GIF
  let b1Mode = "sprite";
  const b1Grid = document.querySelector("[data-brief1]");
  function renderB1() {
    if (!b1Grid) return;
    b1Grid.innerHTML = data.models.map((m) => {
      const b = m.b1;
      const showGif = b1Mode === "gif" && b.gif;
      const imgHtml = showGif
        ? `<img class="pixel gif-img" src="${esc(b.gif)}" alt="${esc(m.name)} animated cyberpunk ronin walk cycle">`
        : `<img class="pixel sprite-img" src="${esc(b.sprite)}" width="64" height="72" alt="${esc(m.name)} cyberpunk ronin sprite">`;
      const noGifNote = (b1Mode === "gif" && !b.gif)
        ? `<span class="badge fail" style="position:absolute;bottom:8px;right:8px;">No GIF exported</span>`
        : "";
      return `
        <article class="bcard">
          <header class="bcard-head">
            <div><h3>${esc(m.name)}</h3><span class="bcard-sub">${esc(m.tier)}</span></div>
            ${badge(b.status, b.status_label)}
          </header>
          <div class="bcard-stage">${imgHtml}${noGifNote}</div>
          <div class="bcard-body">
            <div class="bcard-meta">
              <span>Archetype: <b>${esc(b.archetype)}</b></span>
              <span>Colors: <b>${esc(b.colors)}</b>/16</span>
              <span>Quality: <b>${b.quality_score.toFixed(2)}</b>/10</span>
              <span>GIF: <b>${b.gif ? "Yes" : "No"}</b></span>
            </div>
            <p class="bcard-verdict">${fmt(b.verdict)}</p>
            <p class="bcard-lint">${fmt(b.lint_note)}</p>
            <details class="bcard-details">
              <summary>Exact prompt &amp; recipe</summary>
              <div class="prompt-box"><span class="prompt-label">mode8 gen prompt (seed 7101, --draft ${esc(b.archetype)})</span>${esc(b.prompt)}</div>
            </details>
          </div>
        </article>`;
    }).join("");
  }
  renderB1();

  document.querySelectorAll("[data-b1-view]").forEach((btn) => {
    btn.addEventListener("click", () => {
      b1Mode = btn.getAttribute("data-b1-view");
      document.querySelectorAll("[data-b1-view]").forEach((b) =>
        b.setAttribute("aria-pressed", String(b === btn)));
      renderB1();
    });
  });

  // 3. Brief 2 — PC-98 Visual Novel Cutscene
  const b2Grid = document.querySelector("[data-brief2]");
  if (b2Grid) {
    b2Grid.innerHTML = data.models.map((m) => {
      const b = m.b2;
      const stageHtml = b.scene
        ? `<img class="pixel scene-img" src="${esc(b.scene)}" width="256" height="160" alt="${esc(m.name)} PC-98 visual novel cutscene">`
        : `<div class="b2-partial">
             <figure><img class="pixel" src="${esc(b.backdrop)}" width="256" height="160" alt="${esc(m.name)} backdrop"><figcaption>backdrop.png (PASS)</figcaption></figure>
             <figure><img class="pixel" src="${esc(b.bust)}" width="128" height="160" alt="${esc(m.name)} bust"><figcaption>bust.png (PASS)</figcaption></figure>
           </div>`;
      return `
        <article class="bcard">
          <header class="bcard-head">
            <div><h3>${esc(m.name)}</h3><span class="bcard-sub">${esc(m.tier)}</span></div>
            ${badge(b.status, b.status_label)}
          </header>
          <div class="bcard-stage scene-stage">${stageHtml}</div>
          <div class="bcard-body">
            <div class="bcard-meta">
              <span>Canvas: <b>${b.scene ? "256×160 final" : "No composite"}</b></span>
              <span>Palette: <b>pc98_16</b> (${esc(b.colors)}/16)</span>
            </div>
            <p class="bcard-verdict">${fmt(b.verdict)}</p>
            <p class="bcard-lint">${fmt(b.lint_note)}</p>
            <details class="bcard-details">
              <summary>Exact prompts &amp; dialogue</summary>
              <div class="prompt-box"><span class="prompt-label">Backdrop prompt (--art-type pc98, seed 7201)</span>${esc(b.backdrop_prompt)}<span class="prompt-label">Bust prompt (--art-type vn_bust, seed 7202)</span>${esc(b.bust_prompt)}<span class="prompt-label">Dialogue</span>${esc((b.dialogue || []).join("\n"))}</div>
            </details>
          </div>
        </article>`;
    }).join("");
  }

  // 4. Brief 3 — CPU-only Isometric Tactics Diorama
  const b3Grid = document.querySelector("[data-brief3]");
  if (b3Grid) {
    b3Grid.innerHTML = data.models.map((m) => {
      const b = m.b3;
      const overlay = b.is_pieces_sheet
        ? `<span class="badge partial" style="position:absolute;bottom:8px;right:8px;">7 raw pieces · no composite</span>`
        : "";
      return `
        <article class="bcard">
          <header class="bcard-head">
            <div><h3>${esc(m.name)}</h3><span class="bcard-sub">${esc(m.tier)}</span></div>
            ${badge(b.status, b.status_label)}
          </header>
          <div class="bcard-stage scene-stage">
            <img class="pixel scene-img" src="${esc(b.tactics)}" width="256" height="160" alt="${esc(m.name)} isometric tactics diorama">
            ${overlay}
          </div>
          <div class="bcard-body">
            <div class="bcard-meta">
              <span>Canvas: <b>256×160</b></span>
              <span>Palette: <b>isometric_terracotta</b> (${esc(b.colors)}/24)</span>
            </div>
            <p class="bcard-verdict">${fmt(b.verdict)}</p>
            <p class="bcard-lint">${fmt(b.lint_note)}</p>
          </div>
        </article>`;
    }).join("");
  }

  // Theme & CRT toggles (mirrors site.js lightweight controls)
  const crtBtn = document.querySelector("[data-crt-toggle]");
  if (crtBtn) {
    crtBtn.addEventListener("click", () => {
      const on = document.documentElement.classList.toggle("crt");
      crtBtn.setAttribute("aria-pressed", String(on));
      crtBtn.querySelector("b").textContent = on ? "on" : "off";
    });
  }
})();
