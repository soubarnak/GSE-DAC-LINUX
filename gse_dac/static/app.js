const state = {
  hw: null,
  selectedEqHex: "0x9B",
  dsp: null,
  mixer: null,
  device: null,
  stream: null,
  draggingMixer: false,
};

let dspTimer = null;
const paramTimers = {};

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

function updateMeters(levels) {
  if (!levels) return;
  document.getElementById("meter-l").style.width = `${dbToPct(levels.left_rms_db)}%`;
  document.getElementById("meter-r").style.width = `${dbToPct(levels.right_rms_db)}%`;
  document.getElementById("peak-l").style.left = `${dbToPct(levels.left_peak_db)}%`;
  document.getElementById("peak-r").style.left = `${dbToPct(levels.right_peak_db)}%`;
  document.getElementById("db-l").textContent = `${levels.left_rms_db.toFixed(1)} dB`;
  document.getElementById("db-r").textContent = `${levels.right_rms_db.toFixed(1)} dB`;
  document.getElementById("clip-badge").classList.toggle("hot", Boolean(levels.clip));
}

function updateStreamUI(stream) {
  if (!stream || !stream.playback) return;
  const pb = stream.playback;
  const freq = pb.momentary_freq ? `${pb.momentary_freq} Hz` : "48000 Hz";
  document.getElementById("pill-rate").textContent = `${freq} · ${pb.bits}b`;
  document.getElementById("pill-status").textContent = (pb.status || "IDLE").toUpperCase();
}

function updateTelemetryPill(chip) {
  if (!chip) return;
  document.getElementById("pill-chip").textContent = `${chip.vendor} ${chip.chip_id_hex} · SDK ${chip.sdk_version}`;
  document.getElementById("pill-cpu").textContent = `DSP CPU: ${chip.dsp_cpu_used_pct}% (${chip.dsp_cpu_free_pct}% free)`;
}

/* ==================== ON-CHIP MVSILICON HARDWARE DSP UI ==================== */

function renderHardwareDSP(hw) {
  state.hw = hw;
  const banner = document.getElementById("hw-unavailable");
  if (!hw || !hw.available) {
    banner.style.display = "block";
    document.getElementById("pill-chip").textContent = "MVSILICON IF4: LOCKED";
    return;
  }
  banner.style.display = "none";
  updateTelemetryPill(hw.chip);

  // Hardware Scene Presets
  const pBar = document.getElementById("hw-presets-bar");
  pBar.innerHTML = "";
  (hw.presets || []).forEach((name) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn-pill";
    btn.textContent = name;
    btn.addEventListener("click", async () => {
      const res = await apiPost("/api/hw-dsp/preset", { name });
      if (res.ok && res.hw_dsp) {
        renderHardwareDSP(res.hw_dsp);
        showToast(`Hardware DSP Scene: ${name}`);
      } else {
        showToast(`Error: ${res.error || "failed"}`);
      }
    });
    pBar.appendChild(btn);
  });

  // Group effects
  const groups = {
    noise: document.getElementById("fx-group-noise"),
    reverb: document.getElementById("fx-group-reverb"),
    music: document.getElementById("fx-group-music"),
    voice: document.getElementById("fx-group-voice"),
  };
  Object.values(groups).forEach((el) => { el.innerHTML = ""; });

  (hw.effects || []).forEach((fx) => {
    const host = groups[fx.group];
    if (!host) return;
    host.appendChild(buildFxCard(fx));
  });

  // Render DRCs (full 3-band hardware compressor parameter sliders!)
  const drcHost = document.getElementById("hw-drc-list");
  drcHost.innerHTML = "";
  (hw.drcs || []).forEach((drc) => {
    drcHost.appendChild(buildFxCard(drc));
  });

  // Render Silicon Codec Telemetry if present
  const codecBox = document.getElementById("hw-codec-telemetry");
  if (codecBox && hw.codec) {
    const c = hw.codec;
    const rows = [];
    if (c.dac0) rows.push(`<div><strong>DAC0 (0x09):</strong> ch_mask=0x${c.dac0.channels_mask.toString(16)} · vol=${c.dac0.vol_db} dB (raw ${c.dac0.vol_raw}) · muted=${c.dac0.muted}</div>`);
    if (c.adc0) rows.push(`<div><strong>ADC0 (0x04):</strong> ch_mask=0x${c.adc0.channels_mask.toString(16)} · DC-Blocker HPF=${c.adc0.hpf_dc_blocker ? "ON" : "OFF"} · muted=${c.adc0.muted}</div>`);
    if (c.agc0) rows.push(`<div><strong>AGC0 (0x05):</strong> Silicon AGC=${c.agc0.enabled ? "ON" : "OFF"}</div>`);
    codecBox.innerHTML = rows.join("") || "<div class='hint'>No codec register telemetry</div>";
  }

  // Render Hardware EQs selector & active EQ table
  renderHardwareEqSelector(hw.eqs || {});
  renderHardwareEqTable();

  // Render 16-Channel Internal Hardware Gain Matrix
  renderHardwareGains(hw.gains || []);
}

function buildFxCard(fx) {
  const card = document.createElement("div");
  card.className = "fx-item" + (fx.enabled ? " on" : "");

  const hdr = document.createElement("div");
  hdr.className = "fx-header";
  hdr.innerHTML = `
    <div class="fx-title">${fx.name} <span class="fx-cmd">${fx.cmd_hex}</span></div>
    <button type="button" class="switch-btn ${fx.enabled ? "on" : ""}">${fx.enabled ? "ON" : "OFF"}</button>
  `;
  const toggleBtn = hdr.querySelector(".switch-btn");
  card.appendChild(hdr);

  const paramsWrap = document.createElement("div");
  paramsWrap.className = "fx-params";
  paramsWrap.style.display = fx.enabled ? "grid" : "none";

  const nonEnableParams = (fx.params || []).slice(1);
  nonEnableParams.forEach((p) => {
    const pDiv = document.createElement("div");
    pDiv.className = "fx-param";
    const step = p.scale > 1 ? 0.5 : 1;
    const isBool = p.unit === "bool";

    if (isBool) {
      pDiv.innerHTML = `
        <label class="checkbox-label small">
          <input type="checkbox" ${p.value ? "checked" : ""} />
          ${p.label}
        </label>
      `;
      const cb = pDiv.querySelector("input");
      cb.addEventListener("change", () => {
        sendHwParam(fx.cmd, p.index, cb.checked ? 1 : 0);
      });
    } else {
      pDiv.innerHTML = `
        <div class="fx-param-top">
          <span>${p.label}</span>
          <span class="mono">${p.value}${p.unit ? " " + p.unit : ""}</span>
        </div>
        <input type="range" min="${p.min}" max="${p.max}" step="${step}" value="${p.value}" />
      `;
      const sl = pDiv.querySelector("input");
      const valSpan = pDiv.querySelector(".mono");
      sl.addEventListener("input", () => {
        const v = parseFloat(sl.value);
        valSpan.textContent = `${v}${p.unit ? " " + p.unit : ""}`;
        const key = `${fx.cmd}_${p.index}`;
        clearTimeout(paramTimers[key]);
        paramTimers[key] = setTimeout(() => sendHwParam(fx.cmd, p.index, v), 45);
      });
    }
    paramsWrap.appendChild(pDiv);
  });

  if (nonEnableParams.length > 0) {
    card.appendChild(paramsWrap);
  }

  toggleBtn.addEventListener("click", async () => {
    const next = !fx.enabled;
    const res = await apiPost("/api/hw-dsp/param", { cmd: fx.cmd, param_index: 0, value: next ? 1 : 0 });
    const updated = res.effect || res.drc;
    if (res.ok && (updated || typeof res.enabled === "boolean")) {
      fx.enabled = updated ? updated.enabled : Boolean(res.enabled);
      card.classList.toggle("on", fx.enabled);
      toggleBtn.classList.toggle("on", fx.enabled);
      toggleBtn.textContent = fx.enabled ? "ON" : "OFF";
      paramsWrap.style.display = fx.enabled ? "grid" : "none";
      showToast(`${fx.name}: ${fx.enabled ? "ON" : "OFF"} (Hardware)`);
    }
  });

  return card;
}

async function sendHwParam(cmd, paramIndex, value) {
  await apiPost("/api/hw-dsp/param", { cmd, param_index: paramIndex, value });
}

function renderHardwareEqSelector(eqs) {
  const bar = document.getElementById("hw-eq-selector");
  bar.innerHTML = "";
  Object.entries(eqs).forEach(([hex, eq]) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn-pill" + (state.selectedEqHex === hex ? " active" : "");
    btn.textContent = `${eq.name} (${eq.enabled ? "ON" : "OFF"})`;
    btn.addEventListener("click", () => {
      state.selectedEqHex = hex;
      renderHardwareEqSelector(eqs);
      renderHardwareEqTable();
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
      <td class="mono">#${b.index + 1}</td>
      <td><input type="checkbox" class="eq-en" ${b.enabled ? "checked" : ""} /></td>
      <td>
        <select class="eq-type">
          ${typeOpts.map(([v, lbl]) => `<option value="${v}" ${b.type === v ? "selected" : ""}>${lbl}</option>`).join("")}
        </select>
      </td>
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
  const rows = document.querySelectorAll("#hw-eq-tbody tr");
  const bands = [];
  rows.forEach((tr, idx) => {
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
    renderHardwareEqSelector(state.hw.eqs);
    renderHardwareEqTable();
    showToast(`Applied ${eq.name} directly to MVSILICON silicon!`);
  } else {
    showToast(`EQ Error: ${res.error || "failed"}`);
  }
}

function renderHardwareGains(gains) {
  const grid = document.getElementById("hw-gain-grid");
  grid.innerHTML = "";
  gains.forEach((g) => {
    const card = document.createElement("div");
    card.className = "gain-card";
    card.innerHTML = `
      <div class="gain-top">
        <span class="gain-name">${g.name}</span>
        <div class="control-right">
          <span class="mono">${g.gain_db >= 0 ? "+" : ""}${g.gain_db.toFixed(1)} dB</span>
          <button type="button" class="btn-mini ${g.muted ? "muted" : ""}">${g.muted ? "Muted" : "Mute"}</button>
        </div>
      </div>
      <input type="range" min="-40" max="12" step="0.5" value="${Math.max(-40, g.gain_db)}" />
    `;
    const sl = card.querySelector("input");
    const dbSpan = card.querySelector(".mono");
    const muteBtn = card.querySelector(".btn-mini");

    sl.addEventListener("input", () => {
      const db = parseFloat(sl.value);
      dbSpan.textContent = `${db >= 0 ? "+" : ""}${db.toFixed(1)} dB`;
      const key = `gain_${g.cmd}`;
      clearTimeout(paramTimers[key]);
      paramTimers[key] = setTimeout(() => apiPost("/api/hw-dsp/gain", { cmd: g.cmd, gain_db: db }), 45);
    });

    muteBtn.addEventListener("click", async () => {
      const next = !g.muted;
      const res = await apiPost("/api/hw-dsp/gain", { cmd: g.cmd, muted: next });
      if (res.ok && res.gain) {
        g.muted = res.gain.muted;
        muteBtn.classList.toggle("muted", g.muted);
        muteBtn.textContent = g.muted ? "Muted" : "Mute";
      }
    });

    grid.appendChild(card);
  });
}

/* ==================== ALSA MIXER, HID, OPTIONAL HOST DSP ==================== */

function updateMixerUI(mixer) {
  if (!mixer || state.draggingMixer) return;
  state.mixer = mixer;
  document.getElementById("vol-playback").value = mixer.playback_volume_pct;
  document.getElementById("val-playback").textContent = `${mixer.playback_volume_pct}%`;
  document.getElementById("hint-playback").textContent = `Raw ALSA: ${mixer.playback_volume} / ${mixer.playback_volume_max}`;

  const btnMutePb = document.getElementById("btn-mute-playback");
  btnMutePb.classList.toggle("muted", mixer.playback_muted);
  btnMutePb.textContent = mixer.playback_muted ? "Muted" : "Mute";

  document.getElementById("vol-mic").value = mixer.mic_volume_pct;
  document.getElementById("val-mic").textContent = `${mixer.mic_volume_pct}%`;
  document.getElementById("hint-mic").textContent = `Raw ALSA: ${mixer.mic_volume} / ${mixer.mic_volume_max} (+15.60 dB stereo ADC)`;

  const btnMuteMic = document.getElementById("btn-mute-mic");
  btnMuteMic.classList.toggle("muted", mixer.mic_muted);
  btnMuteMic.textContent = mixer.mic_muted ? "Muted" : "Mute";
}

function updateDeviceUI(device, hid, hw) {
  if (!device) return;
  document.getElementById("conn-dot").classList.toggle("online", Boolean(device.connected));
  const chipLabel = hw && hw.available ? hw.chip.chip_family : "MVSILICON DSP";
  document.getElementById("hw-subtitle").textContent = device.connected
    ? `${device.product} (${device.usb_vid}:${device.usb_pid}) · ${chipLabel} · Card ${device.card_index}`
    : "GS3 DAC (8888:1234) not detected — plug in device";

  const tbody = document.getElementById("usb-if-body");
  tbody.innerHTML = "";
  (device.interfaces || []).forEach((iface) => {
    const tr = document.createElement("tr");
    const isIf4 = iface.interface.endsWith(".4");
    tr.innerHTML = `
      <td>${iface.interface.split(":").pop()}</td>
      <td>${iface.class}/${iface.subclass}</td>
      <td>${iface.endpoints}</td>
      <td class="${isIf4 ? "unbound" : ""}">${isIf4 ? "ACPWorkbench HID (Active)" : iface.driver}</td>
    `;
    tbody.appendChild(tr);
  });

  if (hid) {
    document.getElementById("hid-status").textContent = hid.active ? `HID: ${hid.device_path}` : "HID: Inactive";
    renderHidEvents(hid.events);
  }
}

function renderHidEvents(events) {
  if (!events || events.length === 0) return;
  const box = document.getElementById("hid-log");
  box.innerHTML = "";
  [...events].reverse().forEach((ev) => {
    const row = document.createElement("div");
    row.className = "hid-row";
    row.innerHTML = `<span>${ev.ts}</span><strong>${ev.key}</strong><span>${ev.state}</span>`;
    box.appendChild(row);
  });
}

function widthLabel(w) {
  if (w === 0) return "0% (Mono)";
  if (w < 95) return `${w}% (Crossfeed)`;
  if (w <= 105) return `${w}% (Stereo)`;
  return `${w}% (Wide)`;
}

function balanceLabel(b) {
  if (Math.abs(b) < 0.02) return "Center";
  const pct = Math.round(Math.abs(b) * 100);
  return b < 0 ? `L +${pct}%` : `R +${pct}%`;
}

function drawEqCurve() {
  const canvas = document.getElementById("eq-canvas");
  if (!canvas || !state.dsp) return;
  const ctx = canvas.getContext("2d");
  const W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  ctx.strokeStyle = "rgba(139, 155, 180, 0.18)";
  [-12, -6, 0, 6, 12].forEach((db) => {
    const y = H / 2 - (db / 14) * (H / 2);
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke();
  });
  const gains = state.dsp.gains || Array(10).fill(0);
  const pts = gains.map((g, i) => ({ x: (i / (gains.length - 1)) * (W - 44) + 22, y: H / 2 - (g / 14) * (H / 2) }));
  ctx.beginPath();
  ctx.moveTo(pts[0].x, pts[0].y);
  for (let i = 0; i < pts.length - 1; i++) {
    ctx.quadraticCurveTo(pts[i].x, pts[i].y, (pts[i].x + pts[i + 1].x) / 2, (pts[i].y + pts[i + 1].y) / 2);
  }
  ctx.lineTo(pts[pts.length - 1].x, pts[pts.length - 1].y);
  ctx.strokeStyle = state.dsp.enabled ? "#38bdf8" : "#64748b";
  ctx.lineWidth = 2.5;
  ctx.stroke();
}

function updateDspUI(dsp) {
  if (!dsp) return;
  state.dsp = dsp;
  const btn = document.getElementById("btn-dsp-toggle");
  btn.classList.toggle("active", Boolean(dsp.enabled));
  document.getElementById("dsp-toggle-label").textContent = dsp.enabled ? "HOST DSP: ACTIVE" : "HOST DSP: BYPASS";
  document.getElementById("dsp-preamp").value = dsp.preamp_db;
  document.getElementById("val-preamp").textContent = `${dsp.preamp_db > 0 ? "+" : ""}${dsp.preamp_db.toFixed(1)} dB`;
  document.getElementById("dsp-headroom").checked = Boolean(dsp.auto_headroom);
  document.getElementById("dsp-width").value = dsp.width_pct;
  document.getElementById("val-width").textContent = widthLabel(dsp.width_pct);
  document.getElementById("dsp-balance").value = Math.round(dsp.balance * 100);
  document.getElementById("val-balance").textContent = balanceLabel(dsp.balance);
  document.getElementById("dsp-swap").checked = Boolean(dsp.swap_lr);
  if (dsp.matrix) {
    document.getElementById("matrix-readout").textContent =
      `L[${dsp.matrix.LL.toFixed(2)}, ${dsp.matrix.RL.toFixed(2)}] R[${dsp.matrix.LR.toFixed(2)}, ${dsp.matrix.RR.toFixed(2)}]`;
  }

  const container = document.getElementById("eq-sliders");
  if (container.childElementCount === 0) {
    dsp.bands.forEach((band, idx) => {
      const wrap = document.createElement("div");
      wrap.className = "eq-band";
      wrap.innerHTML = `
        <div class="eq-band-db" id="eq-db-${idx}">0.0</div>
        <div class="eq-band-slider-wrap"><input type="range" id="eq-sl-${idx}" min="-12" max="12" step="0.5" value="0" /></div>
        <div class="eq-band-freq">${band.label}</div>
      `;
      container.appendChild(wrap);
      wrap.querySelector("input").addEventListener("input", (e) => {
        const val = parseFloat(e.target.value);
        state.dsp.gains[idx] = val;
        document.getElementById(`eq-db-${idx}`).textContent = `${val > 0 ? "+" : ""}${val.toFixed(1)}`;
        drawEqCurve();
        scheduleDspPush();
      });
    });
  }
  dsp.gains.forEach((g, idx) => {
    const sl = document.getElementById(`eq-sl-${idx}`);
    if (sl) sl.value = g;
    const lbl = document.getElementById(`eq-db-${idx}`);
    if (lbl) lbl.textContent = `${g > 0 ? "+" : ""}${Number(g).toFixed(1)}`;
  });

  const bar = document.getElementById("presets-bar");
  bar.innerHTML = "";
  (dsp.presets || []).forEach((name) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "btn-pill" + (dsp.active_preset === name ? " active" : "");
    b.textContent = name;
    b.addEventListener("click", async () => {
      const res = await apiPost("/api/dsp/preset", { name });
      if (res.dsp) updateDspUI(res.dsp);
      showToast(`Host preset: ${name}`);
    });
    bar.appendChild(b);
  });
  drawEqCurve();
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
        `L[${res.dsp.matrix.LL.toFixed(2)}, ${res.dsp.matrix.RL.toFixed(2)}] R[${res.dsp.matrix.LR.toFixed(2)}, ${res.dsp.matrix.RR.toFixed(2)}]`;
    }
  }, 55);
}

function renderHardwareProfiles(pState) {
  const list = document.getElementById("hw-profile-list");
  if (!list || !pState) return;
  list.innerHTML = "";
  const items = pState.profiles || [];
  if (items.length === 0) {
    list.innerHTML = `<div class="hint">No saved hardware profiles yet. Click "Backup Live Chip State" to save your factory backup.</div>`;
    return;
  }
  items.forEach((p) => {
    const row = document.createElement("div");
    row.className = "profile-row" + (p.is_autoboot ? " autoboot" : "");
    row.innerHTML = `
      <div class="profile-meta">
        <strong>${p.filename}</strong>
        <span class="mono small">${p.slot_count} slots · sha:${p.sha256}</span>
        ${p.is_factory ? '<span class="tag">FACTORY BACKUP</span>' : ""}
        ${p.is_autoboot ? '<span class="badge-hw">AUTO-BOOT ON PLUG-IN</span>' : ""}
      </div>
      <div class="profile-actions">
        <button type="button" class="btn-mini primary btn-prof-flash">Flash to Chip</button>
        <button type="button" class="btn-mini btn-prof-autoboot">${p.is_autoboot ? "Auto-Boot Active" : "Set Auto-Boot"}</button>
        <a class="btn-mini" style="text-decoration:none;" href="/api/hw-dsp/profiles/download/${encodeURIComponent(p.filename)}">Download</a>
      </div>
    `;
    row.querySelector(".btn-prof-flash").addEventListener("click", async () => {
      const res = await apiPost("/api/hw-dsp/flash", { filename: p.filename });
      if (res.ok) {
        if (res.hw_dsp) renderHardwareDSP(res.hw_dsp);
        if (res.profiles_state) renderHardwareProfiles(res.profiles_state);
        showToast(res.message || `Flashed ${p.filename}`);
      } else {
        showToast(`Flash failed: ${res.error || res.message}`);
      }
    });
    row.querySelector(".btn-prof-autoboot").addEventListener("click", async () => {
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

function bindEvents() {
  // Brick-proof Backup / Flash / Restore / Auto-Boot
  document.getElementById("btn-hw-backup").addEventListener("click", async () => {
    const inp = document.getElementById("hw-backup-name");
    const res = await apiPost("/api/hw-dsp/backup", { name: inp.value.trim() });
    if (res.ok) {
      inp.value = "";
      if (res.profiles_state) renderHardwareProfiles(res.profiles_state);
      showToast(`Saved verified backup: ${res.filename}`);
    } else {
      showToast(`Backup failed: ${res.error}`);
    }
  });

  document.getElementById("btn-hw-restore-factory").addEventListener("click", async () => {
    const res = await apiPost("/api/hw-dsp/flash", { filename: "factory_backup.json" });
    if (res.ok) {
      if (res.hw_dsp) renderHardwareDSP(res.hw_dsp);
      if (res.profiles_state) renderHardwareProfiles(res.profiles_state);
      showToast(`Factory restored: ${res.message}`);
    } else {
      showToast(`Restore failed: ${res.error}`);
    }
  });

  document.getElementById("btn-hw-autoboot-off").addEventListener("click", async () => {
    const res = await apiPost("/api/hw-dsp/autoboot", { filename: "off" });
    if (res.ok && res.profiles_state) {
      renderHardwareProfiles(res.profiles_state);
      showToast("Auto-boot disabled");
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
        showToast(`Upload flash rejected: ${res.error || res.message}`);
      }
    } catch (err) {
      showToast(`Invalid JSON file: ${err}`);
    }
  });
  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });

  // Hardware EQ apply + pregain label
  document.getElementById("hw-eq-pregain").addEventListener("input", (e) => {
    document.getElementById("val-hw-eq-pregain").textContent = `${parseFloat(e.target.value).toFixed(2)} dB`;
  });
  document.getElementById("btn-hw-eq-apply").addEventListener("click", applyCurrentHardwareEq);

  // ALSA mixer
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

  // Diagnostics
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
    showToast(next ? "Optional Host PipeWire DSP ENABLED" : "Host DSP Bypassed (Pure Hardware Path)");
  });
  const widthSl = document.getElementById("dsp-width");
  widthSl.addEventListener("input", () => {
    state.dsp.width_pct = Number(widthSl.value);
    document.getElementById("val-width").textContent = widthLabel(state.dsp.width_pct);
    scheduleDspPush();
  });
  document.querySelectorAll(".quick-pills .btn-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      widthSl.value = btn.dataset.width;
      state.dsp.width_pct = Number(btn.dataset.width);
      document.getElementById("val-width").textContent = widthLabel(state.dsp.width_pct);
      scheduleDspPush();
    });
  });
  document.getElementById("dsp-balance").addEventListener("input", (e) => {
    state.dsp.balance = Number(e.target.value) / 100;
    document.getElementById("val-balance").textContent = balanceLabel(state.dsp.balance);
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
  document.getElementById("btn-save-preset").addEventListener("click", async () => {
    const inp = document.getElementById("preset-name-input");
    const name = inp.value.trim();
    if (!name) return;
    const res = await apiPost("/api/dsp/preset/save", { name });
    if (res.dsp) updateDspUI(res.dsp);
    inp.value = "";
  });
}

async function init() {
  bindEvents();
  const res = await fetch("/api/state");
  const data = await res.json();
  updateDeviceUI(data.device, data.hid, data.hw_dsp);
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
