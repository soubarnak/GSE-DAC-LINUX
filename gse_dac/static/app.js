const state = {
  hw: null,
  profiles: null,
  selectedEqHex: "0x9B",
  activeReverb: "off",
  dsp: null,
  mixer: null,
  clipLatched: false,
  draggingMixer: false,
};

const paramTimers = {};
let dspTimer = null;

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.remove("show"), 2600);
}

async function apiPost(url, body = {}) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return res.json();
}

function dbToPct(db) {
  return Math.max(0, Math.min(100, ((db + 60) / 60) * 100));
}

/* ==================== THEME (CARBON g100 / WHITE) ==================== */

function applyTheme(theme) {
  const t = theme === "white" ? "white" : "g100";
  document.documentElement.setAttribute("data-bb-theme", t);
  localStorage.setItem("bb_gs3_theme", t);
  const btn = document.getElementById("btn-theme-toggle");
  if (btn) btn.textContent = t === "g100" ? "Light Theme" : "Dark (g100)";
  drawHardwareEqCurves();
}

/* ==================== METERS & HEADER TELEMETRY ==================== */

function updateMeters(levels) {
  if (!levels) return;
  document.getElementById("meter-l").style.width = `${dbToPct(levels.left_rms_db)}%`;
  document.getElementById("meter-r").style.width = `${dbToPct(levels.right_rms_db)}%`;
  document.getElementById("peak-l").style.left = `${dbToPct(levels.left_peak_db)}%`;
  document.getElementById("peak-r").style.left = `${dbToPct(levels.right_peak_db)}%`;
  document.getElementById("db-lr").textContent =
    `${levels.left_rms_db.toFixed(1)} / ${levels.right_rms_db.toFixed(1)}`;
  if (levels.clip) state.clipLatched = true;
  document.getElementById("clip-badge").classList.toggle("hot", state.clipLatched);
}

function updateStreamUI(stream) {
  if (!stream || !stream.playback) return;
  const pb = stream.playback;
  const khz = ((pb.momentary_freq || 48000) / 1000).toFixed(1).replace(".0", "");
  document.getElementById("pill-rate").textContent = `${khz} kHz · ${pb.bits}b`;
}

function updateTelemetryPill(chip) {
  if (!chip) return;
  document.getElementById("pill-chip").textContent = `BP1048B2 · v${chip.sdk_version}`;
  document.getElementById("pill-cpu").textContent = `${chip.dsp_cpu_used_pct}%`;
}

/* ==================== PARAMETRIC EQ RESPONSE CURVE ==================== */

function evalEqDbAtFreq(eq, freq) {
  if (!eq || !eq.enabled) return 0;
  let total = Number(eq.pregain_db || 0);
  const logF = Math.log10(freq);
  (eq.bands || []).forEach((b) => {
    if (!b.enabled || !b.f0) return;
    const logF0 = Math.log10(Math.max(20, b.f0));
    const d = logF - logF0;
    const bw = Math.max(0.12, 0.7 / Math.max(0.3, b.q || 0.7));
    if (b.type === 0) {
      // PEQ bell approximation
      total += b.gain_db * Math.exp(-(d * d) / (2 * bw * bw));
    } else if (b.type === 1) {
      // LowShelf
      total += b.gain_db / (1 + Math.exp((d / 0.22) * 2.5));
    } else if (b.type === 2) {
      // HighShelf
      total += b.gain_db / (1 + Math.exp((-d / 0.22) * 2.5));
    } else if (b.type === 4) {
      // HighPass
      if (freq < b.f0) total -= Math.min(18, 12 * Math.log2(b.f0 / freq));
    } else if (b.type === 3) {
      // LowPass
      if (freq > b.f0) total -= Math.min(18, 12 * Math.log2(freq / b.f0));
    }
  });
  return Math.max(-15, Math.min(15, total));
}

function drawEqCanvas(canvasId, eq) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;
  const isLight = document.documentElement.getAttribute("data-bb-theme") === "white";

  ctx.clearRect(0, 0, W, H);
  // Subtle grid
  ctx.strokeStyle = isLight ? "rgba(22,22,22,0.12)" : "rgba(244,244,244,0.10)";
  ctx.lineWidth = 1;
  [-12, -6, 0, 6, 12].forEach((db) => {
    const y = H / 2 - (db / 16) * (H / 2);
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(W, y);
    ctx.stroke();
  });

  // Zero line slightly stronger
  ctx.strokeStyle = isLight ? "rgba(22,22,22,0.28)" : "rgba(244,244,244,0.25)";
  ctx.beginPath();
  ctx.moveTo(0, H / 2);
  ctx.lineTo(W, H / 2);
  ctx.stroke();

  const pts = [];
  const N = 120;
  for (let i = 0; i <= N; i++) {
    const f = 20 * Math.pow(1000, i / N);
    const db = evalEqDbAtFreq(eq, f);
    const x = (i / N) * W;
    const y = H / 2 - (db / 16) * (H / 2);
    pts.push({ x, y });
  }

  // Crimson fill under curve
  ctx.beginPath();
  ctx.moveTo(0, H / 2);
  pts.forEach((p) => ctx.lineTo(p.x, p.y));
  ctx.lineTo(W, H / 2);
  ctx.closePath();
  ctx.fillStyle = eq && eq.enabled ? "rgba(219, 26, 28, 0.22)" : "rgba(141, 141, 141, 0.12)";
  ctx.fill();

  // Curve stroke
  ctx.beginPath();
  pts.forEach((p, idx) => (idx === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
  ctx.strokeStyle = eq && eq.enabled ? (isLight ? "#db1a1c" : "#ff3031") : "#8d8d8d";
  ctx.lineWidth = 2;
  ctx.stroke();
}

function drawHardwareEqCurves() {
  if (!state.hw || !state.hw.eqs) return;
  drawEqCanvas("mini-eq-canvas", state.hw.eqs["0x9B"]);
  drawEqCanvas("studio-eq-canvas", state.hw.eqs[state.selectedEqHex]);
}

/* ==================== HARDWARE PROFILES & AUTO-BOOT ==================== */

const FRIENDLY_NAMES = {
  "custom_expanded_studio_master.json": "Studio Master",
  "custom_hall_reverb_vocal.json": "Hall Reverb",
  "custom_gaming_3d_fps.json": "Gaming 3D",
  "custom_audiophile_pure_flat.json": "Pure Flat",
  "factory_backup.json": "Factory Stock",
};

function renderHardwareProfiles(pState) {
  if (!pState) return;
  state.profiles = pState;
  const items = pState.profiles || [];

  // 1. Quick 1-row deck pills (prioritize flagship custom profiles + factory)
  const quickBar = document.getElementById("quick-profile-pills");
  quickBar.innerHTML = "";
  const featuredOrder = [
    "custom_expanded_studio_master.json",
    "custom_hall_reverb_vocal.json",
    "custom_gaming_3d_fps.json",
    "custom_audiophile_pure_flat.json",
    "factory_backup.json",
  ];
  const byName = Object.fromEntries(items.map((p) => [p.filename, p]));
  const quickList = featuredOrder.map((fn) => byName[fn]).filter(Boolean);
  items.forEach((p) => {
    if (!featuredOrder.includes(p.filename) && quickList.length < 7) quickList.push(p);
  });

  quickList.forEach((p) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "bb-pill-btn" + (p.is_autoboot ? " active" : "");
    const label = FRIENDLY_NAMES[p.filename] || p.name;
    btn.innerHTML = `${p.is_autoboot ? '<span class="bb-autoboot-dot" title="Auto-Boot Profile"></span>' : ""}${label}`;
    btn.title = p.notes || p.filename;
    btn.addEventListener("click", () => flashProfileFile(p.filename, label));
    quickBar.appendChild(btn);
  });

  // 2. Full Profile Manager Drawer list
  const list = document.getElementById("hw-profile-list");
  list.innerHTML = "";
  if (items.length === 0) {
    list.innerHTML = `<div class="bb-help">No saved profiles yet.</div>`;
    return;
  }
  items.forEach((p) => {
    const row = document.createElement("div");
    row.className = "bb-profile-row" + (p.is_autoboot ? " is-ab" : "");
    row.innerHTML = `
      <div class="bb-inline" style="flex-wrap:wrap;">
        <strong>${p.filename}</strong>
        <span class="bb-mono bb-muted">${p.slot_count} slots · ${p.sha256}</span>
        ${p.is_factory ? '<span class="bb-tag-red">FACTORY</span>' : ""}
        ${p.is_autoboot ? '<span class="bb-tag-red">AUTO-BOOT</span>' : ""}
      </div>
      <div class="bb-inline">
        <button type="button" class="bb-btn bb-btn-primary bb-btn-xs btn-flash">Flash</button>
        <button type="button" class="bb-btn bb-btn-ghost bb-btn-xs btn-ab">${p.is_autoboot ? "Auto-Boot On" : "Set Auto-Boot"}</button>
        <a class="bb-btn bb-btn-ghost bb-btn-xs" href="/api/hw-dsp/profiles/download/${encodeURIComponent(p.filename)}">Download</a>
      </div>
    `;
    row.querySelector(".btn-flash").addEventListener("click", () => flashProfileFile(p.filename, p.filename));
    row.querySelector(".btn-ab").addEventListener("click", async () => {
      const res = await apiPost("/api/hw-dsp/autoboot", { filename: p.filename });
      if (res.ok && res.profiles_state) {
        renderHardwareProfiles(res.profiles_state);
        showToast(`Auto-Boot set to ${p.filename}`);
      } else {
        showToast(`Auto-Boot error: ${res.error}`);
      }
    });
    list.appendChild(row);
  });
}

async function flashProfileFile(filename, displayLabel) {
  showToast(`Flashing ${displayLabel} to BP1048B2...`);
  const res = await apiPost("/api/hw-dsp/flash", { filename });
  if (res.ok) {
    if (res.hw_dsp) renderHardwareDSP(res.hw_dsp);
    if (res.profiles_state) renderHardwareProfiles(res.profiles_state);
    showToast(`${displayLabel}: ${res.message}`);
  } else {
    showToast(`Flash failed: ${res.error || res.message}`);
  }
}

/* ==================== SIMPLIFIED HARDWARE DSP MODULES ==================== */

function buildModuleCard(mod, options = {}) {
  const { compactParams = null } = options;
  const card = document.createElement("div");
  card.className = "bb-module" + (mod.enabled ? " on" : "");

  const top = document.createElement("div");
  top.className = "bb-module-top";
  top.innerHTML = `
    <div class="bb-module-title">
      <span>${mod.name}</span>
      <span class="bb-mono bb-muted">${mod.cmd_hex}</span>
    </div>
    <button type="button" class="bb-toggle ${mod.enabled ? "on" : ""}" aria-pressed="${mod.enabled}">${mod.enabled ? "ON" : "OFF"}</button>
  `;
  const toggleBtn = top.querySelector(".bb-toggle");
  card.appendChild(top);

  const nonEnable = (mod.params || []).slice(1);
  const body = document.createElement("div");
  body.className = "bb-module-body";
  body.style.display = mod.enabled && nonEnable.length > 0 ? "grid" : "none";

  let showAll = !compactParams;
  const renderParams = () => {
    body.innerHTML = "";
    const visible = showAll
      ? nonEnable
      : nonEnable.filter((p) => compactParams.includes(p.key));
    visible.forEach((p) => {
      body.appendChild(buildParamControl(mod.cmd, p));
    });
    if (compactParams && nonEnable.length > compactParams.length) {
      const moreWrap = document.createElement("div");
      moreWrap.style.gridColumn = "1 / -1";
      const moreBtn = document.createElement("button");
      moreBtn.type = "button";
      moreBtn.className = "bb-btn bb-btn-ghost bb-btn-xs";
      moreBtn.textContent = showAll ? "Fewer Parameters ▴" : `All ${nonEnable.length} Parameters ▾`;
      moreBtn.addEventListener("click", () => {
        showAll = !showAll;
        renderParams();
      });
      moreWrap.appendChild(moreBtn);
      body.appendChild(moreWrap);
    }
  };
  renderParams();
  if (nonEnable.length > 0) card.appendChild(body);

  toggleBtn.addEventListener("click", async () => {
    const next = !mod.enabled;
    const res = await apiPost("/api/hw-dsp/param", { cmd: mod.cmd, param_index: 0, value: next ? 1 : 0 });
    const updated = res.effect || res.drc;
    if (res.ok && (updated || typeof res.enabled === "boolean")) {
      mod.enabled = updated ? updated.enabled : Boolean(res.enabled);
      card.classList.toggle("on", mod.enabled);
      toggleBtn.classList.toggle("on", mod.enabled);
      toggleBtn.setAttribute("aria-pressed", String(mod.enabled));
      toggleBtn.textContent = mod.enabled ? "ON" : "OFF";
      body.style.display = mod.enabled && nonEnable.length > 0 ? "grid" : "none";
      showToast(`${mod.name}: ${mod.enabled ? "ON" : "OFF"}`);
    }
  });

  return card;
}

function buildParamControl(cmd, p) {
  const div = document.createElement("div");
  div.className = "bb-param";
  const step = p.scale > 1 ? 0.1 : 1;
  if (p.unit === "bool") {
    div.innerHTML = `
      <label class="bb-check">
        <input type="checkbox" ${p.value ? "checked" : ""} />
        <span>${p.label}</span>
      </label>
    `;
    div.querySelector("input").addEventListener("change", (e) => {
      apiPost("/api/hw-dsp/param", { cmd, param_index: p.index, value: e.target.checked ? 1 : 0 });
    });
  } else {
    div.innerHTML = `
      <div class="bb-param-top">
        <span>${p.label}</span>
        <span class="bb-mono">${p.value}${p.unit ? " " + p.unit : ""}</span>
      </div>
      <input type="range" class="bb-slider" min="${p.min}" max="${p.max}" step="${step}" value="${p.value}" />
    `;
    const sl = div.querySelector("input");
    const valEl = div.querySelector(".bb-mono");
    sl.addEventListener("input", () => {
      const v = parseFloat(sl.value);
      valEl.textContent = `${v}${p.unit ? " " + p.unit : ""}`;
      const key = `${cmd}_${p.index}`;
      clearTimeout(paramTimers[key]);
      paramTimers[key] = setTimeout(() => {
        apiPost("/api/hw-dsp/param", { cmd, param_index: p.index, value: v });
      }, 45);
    });
  }
  return div;
}

function renderReverbDeck(fxByCmd) {
  const revIds = [0x8A, 0x8B, 0x8C];
  let active = "off";
  for (const id of revIds) {
    if (fxByCmd[id] && fxByCmd[id].enabled) {
      active = `0x${id.toString(16).toUpperCase()}`;
      break;
    }
  }
  state.activeReverb = active;

  document.querySelectorAll("#reverb-mode-tabs .bb-seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.reverb === active);
  });

  const body = document.getElementById("active-reverb-controls");
  body.innerHTML = "";
  if (active === "off") {
    body.innerHTML = `<div class="bb-help">Select Room, Plate, or Pro Hall to activate on-chip hardware reverb on the Mic bus.</div>`;
  } else {
    const cmd = parseInt(active, 16);
    const mod = fxByCmd[cmd];
    if (mod) {
      const grid = document.createElement("div");
      grid.className = "bb-module-body";
      grid.style.marginTop = "4px";
      grid.style.borderTop = "none";
      grid.style.paddingTop = "4px";
      (mod.params || []).slice(1).forEach((p) => grid.appendChild(buildParamControl(cmd, p)));
      body.appendChild(grid);
    }
  }

  // Mic Echo cleanly below reverb selector
  const echoHost = document.getElementById("mic-echo-host");
  echoHost.innerHTML = "";
  if (fxByCmd[0x89]) {
    echoHost.appendChild(buildModuleCard(fxByCmd[0x89]));
  }
}

async function selectReverbMode(mode) {
  const revIds = [0x8A, 0x8B, 0x8C];
  const targetCmd = mode === "off" ? null : parseInt(mode, 16);
  for (const id of revIds) {
    const val = id === targetCmd ? 1 : 0;
    const res = await apiPost("/api/hw-dsp/param", { cmd: id, param_index: 0, value: val });
    if (res.ok && res.effect && state.hw) {
      const idx = state.hw.effects.findIndex((e) => e.cmd === id);
      if (idx >= 0) state.hw.effects[idx] = res.effect;
    }
  }
  const fxByCmd = Object.fromEntries((state.hw.effects || []).map((e) => [e.cmd, e]));
  renderReverbDeck(fxByCmd);
  showToast(mode === "off" ? "Hardware Reverb: OFF" : `Hardware Reverb: ${fxByCmd[targetCmd]?.name}`);
}

function renderHardwareDSP(hw) {
  state.hw = hw;
  const banner = document.getElementById("hw-unavailable");
  if (!hw || !hw.available) {
    banner.style.display = "block";
    return;
  }
  banner.style.display = "none";
  updateTelemetryPill(hw.chip);

  const fxByCmd = Object.fromEntries((hw.effects || []).map((e) => [e.cmd, e]));
  const drcByCmd = Object.fromEntries((hw.drcs || []).map((d) => [d.cmd, d]));

  // Music EQ Summary Card
  const musicEq = hw.eqs?.["0x9B"];
  if (musicEq) {
    const eqCard = document.getElementById("music-eq-card");
    const eqBtn = document.getElementById("btn-toggle-music-eq");
    eqCard.classList.toggle("on", Boolean(musicEq.enabled));
    eqBtn.classList.toggle("on", Boolean(musicEq.enabled));
    eqBtn.textContent = musicEq.enabled ? "ON" : "OFF";
    const activeBands = (musicEq.bands || []).filter((b) => b.enabled).length;
    document.getElementById("music-eq-meta").textContent = `0x9B · ${activeBands}/10 bands`;
  }

  // Left Column: Primary Music FX
  const musicPrimary = document.getElementById("music-primary-fx");
  musicPrimary.innerHTML = "";
  [0x92, 0x93, 0x96, 0x81].forEach((cmd) => {
    if (fxByCmd[cmd]) musicPrimary.appendChild(buildModuleCard(fxByCmd[cmd]));
  });

  // Left Column: Music 3-Band DRC (compact key params + expandable all 17!)
  const musicDrcHost = document.getElementById("music-drc-host");
  musicDrcHost.innerHTML = "";
  if (drcByCmd[0x98]) {
    musicDrcHost.appendChild(
      buildModuleCard(drcByCmd[0x98], { compactParams: ["thresh_full", "ratio_full", "attack_full", "release_full"] })
    );
  }

  // Left Column: Extra Music FX Accordion
  const musicExtra = document.getElementById("music-extra-fx");
  musicExtra.innerHTML = "";
  [0x94, 0x8F, 0x91, 0x95, 0x97, 0x8E].forEach((cmd) => {
    if (fxByCmd[cmd]) musicExtra.appendChild(buildModuleCard(fxByCmd[cmd]));
  });

  // Right Column: Noise Cancellation & Anti-Feedback
  const micNoise = document.getElementById("mic-noise-fx");
  micNoise.innerHTML = "";
  [0x82, 0x84, 0x83, 0x8D].forEach((cmd) => {
    if (fxByCmd[cmd]) micNoise.appendChild(buildModuleCard(fxByCmd[cmd]));
  });

  // Right Column: Unified Reverb & Echo Deck
  renderReverbDeck(fxByCmd);

  // Right Column: Mic 3-Band DRC
  const micDrcHost = document.getElementById("mic-drc-host");
  micDrcHost.innerHTML = "";
  if (drcByCmd[0x99]) {
    micDrcHost.appendChild(
      buildModuleCard(drcByCmd[0x99], { compactParams: ["thresh_full", "ratio_full", "attack_full", "release_full"] })
    );
  }

  // Right Column: Voice & Pitch FX Accordion
  const micVoice = document.getElementById("mic-voice-fx");
  micVoice.innerHTML = "";
  [0x86, 0x87, 0x88, 0x85].forEach((cmd) => {
    if (fxByCmd[cmd]) micVoice.appendChild(buildModuleCard(fxByCmd[cmd]));
  });

  // Dock 1: Parametric EQ Studio
  renderHardwareEqSelector(hw.eqs || {});
  renderHardwareEqTable();
  drawHardwareEqCurves();

  // Dock 2: 16-Ch Internal Hardware Mixer + Rec DRC
  renderHardwareGains(hw.gains || []);
  const recDrcHost = document.getElementById("rec-drc-host");
  recDrcHost.innerHTML = "";
  if (drcByCmd[0x9A]) {
    recDrcHost.appendChild(
      buildModuleCard(drcByCmd[0x9A], { compactParams: ["thresh_full", "ratio_full", "attack_full", "release_full"] })
    );
  }

  // Dock 3: Silicon Codecs
  const codecBox = document.getElementById("hw-codec-telemetry");
  if (codecBox && hw.codec) {
    const c = hw.codec;
    const rows = [];
    if (c.dac0) rows.push(`<div>DAC0 (0x09): mask=0x${c.dac0.channels_mask.toString(16)} · vol=${c.dac0.vol_db} dB · muted=${c.dac0.muted}</div>`);
    if (c.adc0) rows.push(`<div>ADC0 (0x04): mask=0x${c.adc0.channels_mask.toString(16)} · DC-HPF=${c.adc0.hpf_dc_blocker ? "ON" : "OFF"} · muted=${c.adc0.muted}</div>`);
    if (c.agc0) rows.push(`<div>AGC0 (0x05): Silicon AGC=${c.agc0.enabled ? "ON" : "OFF"}</div>`);
    codecBox.innerHTML = rows.join("");
  }
}

/* ==================== PARAMETRIC EQ STUDIO (6 ENGINES) ==================== */

function renderHardwareEqSelector(eqs) {
  const bar = document.getElementById("hw-eq-selector");
  bar.innerHTML = "";
  Object.entries(eqs).forEach(([hex, eq]) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "bb-pill-btn" + (state.selectedEqHex === hex ? " active" : "");
    btn.textContent = `${eq.name} (${eq.enabled ? "ON" : "OFF"})`;
    btn.addEventListener("click", () => {
      state.selectedEqHex = hex;
      renderHardwareEqSelector(eqs);
      renderHardwareEqTable();
      drawHardwareEqCurves();
    });
    bar.appendChild(btn);
  });
}

function renderHardwareEqTable() {
  if (!state.hw || !state.hw.eqs) return;
  const eq = state.hw.eqs[state.selectedEqHex];
  if (!eq) return;

  document.getElementById("hw-eq-enable").checked = Boolean(eq.enabled);
  document.getElementById("hw-eq-pregain").value = eq.pregain_db;
  document.getElementById("val-hw-eq-pregain").textContent = `${eq.pregain_db.toFixed(2)} dB`;

  const tbody = document.getElementById("hw-eq-tbody");
  tbody.innerHTML = "";
  const typeOpts = [
    [0, "PEQ"],
    [1, "LowShelf"],
    [2, "HighShelf"],
    [3, "LowPass"],
    [4, "HighPass"],
    [5, "BandPass"],
  ];

  eq.bands.forEach((b) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="bb-mono">#${b.index + 1}</td>
      <td><input type="checkbox" class="eq-en" ${b.enabled ? "checked" : ""} /></td>
      <td><select class="eq-type">${typeOpts.map(([v, l]) => `<option value="${v}" ${b.type === v ? "selected" : ""}>${l}</option>`).join("")}</select></td>
      <td><input type="number" class="eq-f0" min="20" max="20000" step="10" value="${b.f0}" /></td>
      <td><input type="number" class="eq-q" min="0.3" max="16" step="0.1" value="${b.q}" /></td>
      <td><input type="number" class="eq-g" min="-15" max="15" step="0.5" value="${b.gain_db}" /></td>
    `;
    tbody.appendChild(tr);
  });
}

async function applyCurrentHardwareEq() {
  if (!state.hw || !state.hw.eqs) return;
  const eq = state.hw.eqs[state.selectedEqHex];
  if (!eq) return;
  const enabled = document.getElementById("hw-eq-enable").checked;
  const pregain_db = parseFloat(document.getElementById("hw-eq-pregain").value);
  const bands = [];
  document.querySelectorAll("#hw-eq-tbody tr").forEach((tr, idx) => {
    bands.push({
      index: idx,
      enabled: tr.querySelector(".eq-en").checked,
      type: Number(tr.querySelector(".eq-type").value),
      f0: Number(tr.querySelector(".eq-f0").value),
      q: Number(tr.querySelector(".eq-q").value),
      gain_db: Number(tr.querySelector(".eq-g").value),
    });
  });
  const res = await apiPost("/api/hw-dsp/eq", { cmd: eq.cmd, enabled, pregain_db, bands });
  if (res.ok && res.eq) {
    state.hw.eqs[state.selectedEqHex] = res.eq;
    renderHardwareDSP(state.hw);
    showToast(`Applied ${eq.name} to BP1048B2 silicon`);
  } else {
    showToast(`EQ Error: ${res.error || "failed"}`);
  }
}

/* ==================== 16-CH MIXER, ALSA, HID & HOST DSP ==================== */

function renderHardwareGains(gains) {
  const grid = document.getElementById("hw-gain-grid");
  grid.innerHTML = "";
  gains.forEach((g) => {
    const tile = document.createElement("div");
    tile.className = "bb-gain-tile";
    tile.innerHTML = `
      <div class="bb-field-head" style="margin-bottom:6px;">
        <span style="font-size:12px; font-weight:500;">${g.name}</span>
        <div class="bb-inline">
          <span class="bb-mono">${g.gain_db >= 0 ? "+" : ""}${g.gain_db.toFixed(1)} dB</span>
          <button type="button" class="bb-btn bb-btn-ghost bb-btn-xs ${g.muted ? "is-muted" : ""}">${g.muted ? "Muted" : "Mute"}</button>
        </div>
      </div>
      <input type="range" class="bb-slider" min="-40" max="12" step="0.5" value="${Math.max(-40, g.gain_db)}" />
    `;
    const sl = tile.querySelector("input");
    const dbEl = tile.querySelector(".bb-mono");
    const muteBtn = tile.querySelector("button");

    sl.addEventListener("input", () => {
      const db = parseFloat(sl.value);
      dbEl.textContent = `${db >= 0 ? "+" : ""}${db.toFixed(1)} dB`;
      const key = `gain_${g.cmd}`;
      clearTimeout(paramTimers[key]);
      paramTimers[key] = setTimeout(() => apiPost("/api/hw-dsp/gain", { cmd: g.cmd, gain_db: db }), 45);
    });

    muteBtn.addEventListener("click", async () => {
      const res = await apiPost("/api/hw-dsp/gain", { cmd: g.cmd, muted: !g.muted });
      if (res.ok && res.gain) {
        g.muted = res.gain.muted;
        muteBtn.classList.toggle("is-muted", g.muted);
        muteBtn.textContent = g.muted ? "Muted" : "Mute";
      }
    });
    grid.appendChild(tile);
  });
}

function updateMixerUI(mixer) {
  if (!mixer || state.draggingMixer) return;
  state.mixer = mixer;
  document.getElementById("vol-playback").value = mixer.playback_volume_pct;
  document.getElementById("val-playback").textContent = `${mixer.playback_volume_pct}%`;
  const btnPb = document.getElementById("btn-mute-playback");
  btnPb.classList.toggle("is-muted", mixer.playback_muted);
  btnPb.textContent = mixer.playback_muted ? "Muted" : "Mute";

  document.getElementById("vol-mic").value = mixer.mic_volume_pct;
  document.getElementById("val-mic").textContent = `${mixer.mic_volume_pct}%`;
  const btnMic = document.getElementById("btn-mute-mic");
  btnMic.classList.toggle("is-muted", mixer.mic_muted);
  btnMic.textContent = mixer.mic_muted ? "Muted" : "Mute";

  const rawHint = document.getElementById("hint-alsa-raw");
  if (rawHint) {
    rawHint.textContent = `ALSA UAC: Playback ${mixer.playback_volume}/${mixer.playback_volume_max} · Mic ${mixer.mic_volume}/${mixer.mic_volume_max}`;
  }
}

function updateDeviceUI(device, hid) {
  if (!device) return;
  document.getElementById("conn-dot").classList.toggle("online", Boolean(device.connected));
  document.getElementById("status-text").textContent = device.connected
    ? `ONLINE · CARD ${device.card_index}`
    : "OFFLINE";

  const tbody = document.getElementById("usb-if-body");
  tbody.innerHTML = "";
  (device.interfaces || []).forEach((iface) => {
    const tr = document.createElement("tr");
    const isIf4 = iface.interface.endsWith(".4");
    tr.innerHTML = `
      <td>${iface.interface.split(":").pop()}</td>
      <td>${iface.class}/${iface.subclass}</td>
      <td>${iface.endpoints}</td>
      <td>${isIf4 ? "ACPWorkbench HID" : iface.driver}</td>
    `;
    tbody.appendChild(tr);
  });

  if (hid) {
    document.getElementById("hid-status").textContent = hid.active ? hid.device_path : "Inactive";
    renderHidEvents(hid.events);
  }
}

function renderHidEvents(events) {
  if (!events || events.length === 0) return;
  const box = document.getElementById("hid-log");
  box.innerHTML = "";
  [...events].reverse().forEach((ev) => {
    const row = document.createElement("div");
    row.className = "bb-hid-row";
    row.innerHTML = `<span>${ev.ts}</span><strong>${ev.key}</strong><span>${ev.state}</span>`;
    box.appendChild(row);
  });
}

function updateDspUI(dsp) {
  if (!dsp) return;
  state.dsp = dsp;
  const btn = document.getElementById("btn-dsp-toggle");
  btn.classList.toggle("on", Boolean(dsp.enabled));
  btn.textContent = dsp.enabled ? "ACTIVE" : "BYPASS";
  document.getElementById("dsp-preamp").value = dsp.preamp_db;
  document.getElementById("val-preamp").textContent = `${dsp.preamp_db > 0 ? "+" : ""}${dsp.preamp_db.toFixed(1)} dB`;
  document.getElementById("dsp-headroom").checked = Boolean(dsp.auto_headroom);
  document.getElementById("dsp-width").value = dsp.width_pct;
  document.getElementById("val-width").textContent = `${dsp.width_pct}%`;
  document.getElementById("dsp-balance").value = Math.round(dsp.balance * 100);
  document.getElementById("val-balance").textContent =
    Math.abs(dsp.balance) < 0.02 ? "Center" : dsp.balance < 0 ? `L +${Math.round(-dsp.balance * 100)}%` : `R +${Math.round(dsp.balance * 100)}%`;
  document.getElementById("dsp-swap").checked = Boolean(dsp.swap_lr);
  if (dsp.matrix) {
    document.getElementById("matrix-readout").textContent =
      `L[${dsp.matrix.LL.toFixed(2)},${dsp.matrix.RL.toFixed(2)}] R[${dsp.matrix.LR.toFixed(2)},${dsp.matrix.RR.toFixed(2)}]`;
  }

  const container = document.getElementById("eq-sliders");
  if (container.childElementCount === 0) {
    dsp.bands.forEach((band, idx) => {
      const wrap = document.createElement("div");
      wrap.className = "bb-host-band";
      wrap.innerHTML = `
        <span class="bb-mono" id="eq-db-${idx}">0</span>
        <input type="range" id="eq-sl-${idx}" min="-12" max="12" step="0.5" value="0" />
        <span class="bb-mono bb-muted">${band.label.replace(" Hz", "").replace(" kHz", "k")}</span>
      `;
      container.appendChild(wrap);
      wrap.querySelector("input").addEventListener("input", (e) => {
        const val = parseFloat(e.target.value);
        state.dsp.gains[idx] = val;
        document.getElementById(`eq-db-${idx}`).textContent = val.toFixed(0);
        scheduleDspPush();
      });
    });
  }
  dsp.gains.forEach((g, idx) => {
    const sl = document.getElementById(`eq-sl-${idx}`);
    if (sl) sl.value = g;
    const lbl = document.getElementById(`eq-db-${idx}`);
    if (lbl) lbl.textContent = Number(g).toFixed(0);
  });

  const bar = document.getElementById("presets-bar");
  bar.innerHTML = "";
  (dsp.presets || []).forEach((name) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "bb-pill-btn" + (dsp.active_preset === name ? " active" : "");
    b.textContent = name;
    b.addEventListener("click", async () => {
      const res = await apiPost("/api/dsp/preset", { name });
      if (res.dsp) updateDspUI(res.dsp);
    });
    bar.appendChild(b);
  });
}

function scheduleDspPush() {
  clearTimeout(dspTimer);
  dspTimer = setTimeout(async () => {
    const res = await apiPost("/api/dsp/update", {
      gains: state.dsp.gains,
      preamp_db: state.dsp.preamp_db,
      auto_headroom: state.dsp.auto_headroom,
      width_pct: state.dsp.width_pct,
      balance: state.dsp.balance,
      swap_lr: state.dsp.swap_lr,
    });
    if (res.dsp && res.dsp.matrix) {
      document.getElementById("matrix-readout").textContent =
        `L[${res.dsp.matrix.LL.toFixed(2)},${res.dsp.matrix.RL.toFixed(2)}] R[${res.dsp.matrix.LR.toFixed(2)},${res.dsp.matrix.RR.toFixed(2)}]`;
    }
  }, 55);
}

function openEqInDock(eqHex) {
  state.selectedEqHex = eqHex;
  document.querySelectorAll(".bb-dock-tab").forEach((b) => b.classList.toggle("active", b.dataset.dock === "eq-studio"));
  document.querySelectorAll(".bb-dock-panel").forEach((p) => p.classList.toggle("active", p.id === "dock-eq-studio"));
  if (state.hw && state.hw.eqs) {
    renderHardwareEqSelector(state.hw.eqs);
    renderHardwareEqTable();
    drawHardwareEqCurves();
  }
  document.getElementById("console-dock").scrollIntoView({ behavior: "smooth", block: "start" });
}

/* ==================== EVENT BINDINGS ==================== */

function bindEvents() {
  // Theme Toggle
  document.getElementById("btn-theme-toggle").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-bb-theme");
    applyTheme(cur === "g100" ? "white" : "g100");
  });

  // Clip latch reset
  document.getElementById("clip-badge").addEventListener("click", () => {
    state.clipLatched = false;
    document.getElementById("clip-badge").classList.remove("hot");
  });

  // Profile manager drawer toggle
  document.getElementById("btn-toggle-profile-mgr").addEventListener("click", () => {
    const d = document.getElementById("profile-mgr-drawer");
    const open = d.style.display === "none";
    d.style.display = open ? "block" : "none";
  });

  // Quick backup + Named backup + Restore + Auto-boot off + Upload
  document.getElementById("btn-quick-backup").addEventListener("click", async () => {
    const res = await apiPost("/api/hw-dsp/backup", { name: "" });
    if (res.ok) {
      if (res.profiles_state) renderHardwareProfiles(res.profiles_state);
      showToast(`Verified backup saved: ${res.filename}`);
    } else {
      showToast(`Backup failed: ${res.error}`);
    }
  });

  document.getElementById("btn-hw-backup").addEventListener("click", async () => {
    const inp = document.getElementById("hw-backup-name");
    const res = await apiPost("/api/hw-dsp/backup", { name: inp.value.trim() });
    if (res.ok) {
      inp.value = "";
      if (res.profiles_state) renderHardwareProfiles(res.profiles_state);
      showToast(`Saved verified profile: ${res.filename}`);
    } else {
      showToast(`Backup failed: ${res.error}`);
    }
  });

  document.getElementById("btn-hw-restore-factory").addEventListener("click", () => {
    flashProfileFile("factory_backup.json", "Factory Stock");
  });

  document.getElementById("btn-hw-autoboot-off").addEventListener("click", async () => {
    const res = await apiPost("/api/hw-dsp/autoboot", { filename: "off" });
    if (res.ok && res.profiles_state) {
      renderHardwareProfiles(res.profiles_state);
      showToast("Auto-Boot disabled");
    }
  });

  document.getElementById("input-hw-upload").addEventListener("change", async (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = "";
    if (!file) return;
    try {
      const profile = JSON.parse(await file.text());
      const res = await apiPost("/api/hw-dsp/flash", { profile });
      if (res.ok) {
        if (res.hw_dsp) renderHardwareDSP(res.hw_dsp);
        if (res.profiles_state) renderHardwareProfiles(res.profiles_state);
        showToast(`Uploaded & flashed: ${res.message}`);
      } else {
        showToast(`Upload rejected: ${res.error || res.message}`);
      }
    } catch (err) {
      showToast(`Invalid JSON: ${err}`);
    }
  });

  // Music EQ quick toggle & jump buttons
  document.getElementById("btn-toggle-music-eq").addEventListener("click", async () => {
    const eq = state.hw?.eqs?.["0x9B"];
    if (!eq) return;
    const res = await apiPost("/api/hw-dsp/eq", { cmd: 0x9B, enabled: !eq.enabled });
    if (res.ok && res.eq) {
      state.hw.eqs["0x9B"] = res.eq;
      renderHardwareDSP(state.hw);
      showToast(`Music Out EQ: ${res.eq.enabled ? "ON" : "OFF"}`);
    }
  });

  document.getElementById("btn-open-music-eq").addEventListener("click", () => openEqInDock("0x9B"));
  document.querySelectorAll("[data-jump-eq]").forEach((btn) => {
    btn.addEventListener("click", () => openEqInDock(btn.dataset.jumpEq));
  });

  // Unified Reverb selector
  document.querySelectorAll("#reverb-mode-tabs .bb-seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => selectReverbMode(btn.dataset.reverb));
  });

  // Console Dock tabs
  document.querySelectorAll(".bb-dock-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".bb-dock-tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".bb-dock-panel").forEach((p) => p.classList.remove("active"));
      tab.classList.add("active");
      document.getElementById(`dock-${tab.dataset.dock}`).classList.add("active");
      if (tab.dataset.dock === "eq-studio") drawHardwareEqCurves();
    });
  });

  // EQ Studio apply + pregain
  document.getElementById("hw-eq-pregain").addEventListener("input", (e) => {
    document.getElementById("val-hw-eq-pregain").textContent = `${parseFloat(e.target.value).toFixed(2)} dB`;
  });
  document.getElementById("btn-hw-eq-apply").addEventListener("click", applyCurrentHardwareEq);

  // ALSA Master Volume & Mic Gain
  const volPb = document.getElementById("vol-playback");
  volPb.addEventListener("pointerdown", () => { state.draggingMixer = true; });
  volPb.addEventListener("pointerup", () => { state.draggingMixer = false; });
  volPb.addEventListener("input", async () => {
    document.getElementById("val-playback").textContent = `${volPb.value}%`;
    const res = await apiPost("/api/mixer", { playback_volume_pct: Number(volPb.value) });
    if (res.mixer) { state.draggingMixer = false; updateMixerUI(res.mixer); }
  });
  document.getElementById("btn-mute-playback").addEventListener("click", async () => {
    const res = await apiPost("/api/mixer", { playback_muted: !(state.mixer && state.mixer.playback_muted) });
    if (res.mixer) updateMixerUI(res.mixer);
  });

  const volMic = document.getElementById("vol-mic");
  volMic.addEventListener("pointerdown", () => { state.draggingMixer = true; });
  volMic.addEventListener("pointerup", () => { state.draggingMixer = false; });
  volMic.addEventListener("input", async () => {
    document.getElementById("val-mic").textContent = `${volMic.value}%`;
    const res = await apiPost("/api/mixer", { mic_volume_pct: Number(volMic.value) });
    if (res.mixer) { state.draggingMixer = false; updateMixerUI(res.mixer); }
  });
  document.getElementById("btn-mute-mic").addEventListener("click", async () => {
    const res = await apiPost("/api/mixer", { mic_muted: !(state.mixer && state.mixer.mic_muted) });
    if (res.mixer) updateMixerUI(res.mixer);
  });

  document.querySelectorAll("#rate-buttons button").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const rate = Number(btn.dataset.rate);
      const res = await apiPost("/api/sample-rate", { rate });
      document.querySelectorAll("#rate-buttons button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      showToast(res.message || `Sample rate set to ${rate}`);
    });
  });

  // Diagnostics Test Generator
  const toneFreq = document.getElementById("tone-freq");
  toneFreq.addEventListener("input", () => { document.getElementById("val-tone-freq").textContent = `${toneFreq.value} Hz`; });
  document.querySelectorAll(".btn-test").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await apiPost("/api/test/play", {
        mode: btn.dataset.mode,
        channel: btn.dataset.channel,
        freq: Number(toneFreq.value),
        duration: btn.dataset.mode === "sweep" ? 5.0 : 2.5,
        volume: 0.2,
      });
      showToast(`Playing ${btn.dataset.mode} (${btn.dataset.channel})`);
    });
  });
  document.getElementById("btn-tone-stop").addEventListener("click", async () => {
    await apiPost("/api/test/stop");
    showToast("Stopped test signal");
  });

  // Optional Host PipeWire DSP
  document.getElementById("btn-dsp-toggle").addEventListener("click", async () => {
    const next = !(state.dsp && state.dsp.enabled);
    const res = await apiPost("/api/dsp/toggle", { enabled: next });
    if (res.dsp) updateDspUI(res.dsp);
    showToast(next ? "Optional Host PipeWire DSP: ACTIVE" : "Host PipeWire DSP: BYPASS");
  });
  const widthSl = document.getElementById("dsp-width");
  widthSl.addEventListener("input", () => {
    state.dsp.width_pct = Number(widthSl.value);
    document.getElementById("val-width").textContent = `${state.dsp.width_pct}%`;
    scheduleDspPush();
  });
  document.querySelectorAll(".host-width-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      widthSl.value = btn.dataset.width;
      state.dsp.width_pct = Number(btn.dataset.width);
      document.getElementById("val-width").textContent = `${state.dsp.width_pct}%`;
      scheduleDspPush();
    });
  });
  document.getElementById("dsp-balance").addEventListener("input", (e) => {
    state.dsp.balance = Number(e.target.value) / 100;
    document.getElementById("val-balance").textContent =
      Math.abs(state.dsp.balance) < 0.02 ? "Center" : state.dsp.balance < 0 ? `L +${Math.round(-state.dsp.balance * 100)}%` : `R +${Math.round(state.dsp.balance * 100)}%`;
    scheduleDspPush();
  });
  document.getElementById("dsp-swap").addEventListener("change", (e) => { state.dsp.swap_lr = e.target.checked; scheduleDspPush(); });
  document.getElementById("dsp-preamp").addEventListener("input", (e) => {
    state.dsp.preamp_db = parseFloat(e.target.value);
    document.getElementById("val-preamp").textContent = `${state.dsp.preamp_db > 0 ? "+" : ""}${state.dsp.preamp_db.toFixed(1)} dB`;
    scheduleDspPush();
  });
  document.getElementById("dsp-headroom").addEventListener("change", (e) => { state.dsp.auto_headroom = e.target.checked; scheduleDspPush(); });
  document.getElementById("btn-eq-flat").addEventListener("click", async () => {
    const res = await apiPost("/api/dsp/preset", { name: "Flat" });
    if (res.dsp) updateDspUI(res.dsp);
  });
}

async function init() {
  applyTheme(localStorage.getItem("bb_gs3_theme") || "g100");
  bindEvents();

  const res = await fetch("/api/state");
  const data = await res.json();
  updateDeviceUI(data.device, data.hid);
  updateStreamUI(data.stream);
  updateMixerUI(data.mixer);
  renderHardwareDSP(data.hw_dsp);
  renderHardwareProfiles(data.hw_profiles);
  updateDspUI(data.dsp);
  updateMeters(data.levels);

  const es = new EventSource("/api/events");
  es.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.levels) updateMeters(msg.levels);
    if (msg.stream) updateStreamUI(msg.stream);
    if (msg.mixer) updateMixerUI(msg.mixer);
    if (msg.hid_events && msg.hid_events.length) renderHidEvents(msg.hid_events);
    if (msg.hw_telemetry && msg.hw_telemetry.available) updateTelemetryPill(msg.hw_telemetry.chip);
    if (msg.tone) {
      document.getElementById("tone-status").textContent = msg.tone.running ? `PLAYING ${msg.tone.mode}` : "READY";
    }
  };
}

init();
