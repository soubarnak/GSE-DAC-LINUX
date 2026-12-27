const state = {
  dsp: null,
  mixer: null,
  device: null,
  stream: null,
  draggingMixer: false,
};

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

function updateMeters(levels) {
  if (!levels) return;
  document.getElementById("meter-l").style.width = `${dbToPct(levels.left_rms_db)}%`;
  document.getElementById("meter-r").style.width = `${dbToPct(levels.right_rms_db)}%`;
  document.getElementById("peak-l").style.left = `${dbToPct(levels.left_peak_db)}%`;
  document.getElementById("peak-r").style.left = `${dbToPct(levels.right_peak_db)}%`;
  document.getElementById("db-l").textContent = `${levels.left_rms_db.toFixed(1)} dB`;
  document.getElementById("db-r").textContent = `${levels.right_rms_db.toFixed(1)} dB`;
  const clip = document.getElementById("clip-badge");
  clip.classList.toggle("hot", Boolean(levels.clip));
}

function updateStreamUI(stream) {
  if (!stream || !stream.playback) return;
  const pb = stream.playback;
  const freq = pb.momentary_freq ? `${pb.momentary_freq} Hz` : "48000 Hz";
  document.getElementById("pill-rate").textContent = freq;
  document.getElementById("pill-format").textContent = `${pb.format} ${pb.channels}ch`;
  document.getElementById("pill-status").textContent = (pb.status || "IDLE").toUpperCase();
}

function updateMixerUI(mixer) {
  if (!mixer || state.draggingMixer) return;
  state.mixer = mixer;
  document.getElementById("vol-playback").value = mixer.playback_volume_pct;
  document.getElementById("val-playback").textContent = `${mixer.playback_volume_pct}%`;
  document.getElementById("hint-playback").textContent =
    `Raw ALSA: ${mixer.playback_volume} / ${mixer.playback_volume_max} (UAC descriptor: 0.00..3.90 dB)`;

  const btnMutePb = document.getElementById("btn-mute-playback");
  btnMutePb.classList.toggle("muted", mixer.playback_muted);
  btnMutePb.textContent = mixer.playback_muted ? "Muted" : "Mute";

  document.getElementById("vol-mic").value = mixer.mic_volume_pct;
  document.getElementById("val-mic").textContent = `${mixer.mic_volume_pct}%`;
  document.getElementById("hint-mic").textContent =
    `Raw ALSA: ${mixer.mic_volume} / ${mixer.mic_volume_max} (0.00..+15.60 dB stereo ADC)`;

  const btnMuteMic = document.getElementById("btn-mute-mic");
  btnMuteMic.classList.toggle("muted", mixer.mic_muted);
  btnMuteMic.textContent = mixer.mic_muted ? "Muted" : "Mute";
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
  const W = canvas.width;
  const H = canvas.height;
  ctx.clearRect(0, 0, W, H);

  // Grid lines (-12, -6, 0, +6, +12 dB)
  ctx.strokeStyle = "rgba(139, 155, 180, 0.16)";
  ctx.lineWidth = 1;
  [-12, -6, 0, 6, 12].forEach((db) => {
    const y = H / 2 - (db / 14) * (H / 2);
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(W, y);
    ctx.stroke();
    if (db === 0) {
      ctx.strokeStyle = "rgba(139, 155, 180, 0.35)";
      ctx.stroke();
      ctx.strokeStyle = "rgba(139, 155, 180, 0.16)";
    }
  });

  const gains = state.dsp.gains || Array(10).fill(0);
  const pts = gains.map((g, i) => {
    const x = (i / (gains.length - 1)) * (W - 44) + 22;
    const y = H / 2 - (g / 14) * (H / 2);
    return { x, y, g };
  });

  // Fill under curve
  const grad = ctx.createLinearGradient(0, 0, 0, H);
  grad.addColorStop(0, "rgba(56, 189, 248, 0.32)");
  grad.addColorStop(0.5, "rgba(56, 189, 248, 0.06)");
  grad.addColorStop(1, "rgba(34, 211, 238, 0.25)");

  ctx.beginPath();
  ctx.moveTo(pts[0].x, H / 2);
  ctx.lineTo(pts[0].x, pts[0].y);
  for (let i = 0; i < pts.length - 1; i++) {
    const xc = (pts[i].x + pts[i + 1].x) / 2;
    const yc = (pts[i].y + pts[i + 1].y) / 2;
    ctx.quadraticCurveTo(pts[i].x, pts[i].y, xc, yc);
  }
  ctx.lineTo(pts[pts.length - 1].x, pts[pts.length - 1].y);
  ctx.lineTo(pts[pts.length - 1].x, H / 2);
  ctx.closePath();
  ctx.fillStyle = grad;
  ctx.fill();

  // Stroke curve
  ctx.beginPath();
  ctx.moveTo(pts[0].x, pts[0].y);
  for (let i = 0; i < pts.length - 1; i++) {
    const xc = (pts[i].x + pts[i + 1].x) / 2;
    const yc = (pts[i].y + pts[i + 1].y) / 2;
    ctx.quadraticCurveTo(pts[i].x, pts[i].y, xc, yc);
  }
  ctx.lineTo(pts[pts.length - 1].x, pts[pts.length - 1].y);
  ctx.strokeStyle = state.dsp.enabled ? "#38bdf8" : "#64748b";
  ctx.lineWidth = 2.5;
  ctx.stroke();

  // Nodes
  pts.forEach((p) => {
    ctx.beginPath();
    ctx.arc(p.x, p.y, 4, 0, Math.PI * 2);
    ctx.fillStyle = state.dsp.enabled ? "#22d3ee" : "#94a3b8";
    ctx.fill();
  });
}

function renderEqSliders(dsp) {
  const container = document.getElementById("eq-sliders");
  if (container.childElementCount === 0) {
    dsp.bands.forEach((band, idx) => {
      const wrap = document.createElement("div");
      wrap.className = "eq-band";
      wrap.innerHTML = `
        <div class="eq-band-db" id="eq-db-${idx}">0.0</div>
        <div class="eq-band-slider-wrap">
          <input type="range" id="eq-sl-${idx}" min="-12" max="12" step="0.5" value="0" />
        </div>
        <div class="eq-band-freq">${band.label}</div>
      `;
      container.appendChild(wrap);
      const sl = wrap.querySelector("input");
      sl.addEventListener("input", () => {
        const val = parseFloat(sl.value);
        state.dsp.gains[idx] = val;
        document.getElementById(`eq-db-${idx}`).textContent = `${val > 0 ? "+" : ""}${val.toFixed(1)}`;
        drawEqCurve();
        scheduleDspPush();
      });
    });
  }

  dsp.gains.forEach((g, idx) => {
    const sl = document.getElementById(`eq-sl-${idx}`);
    const lbl = document.getElementById(`eq-db-${idx}`);
    if (sl) sl.value = g;
    if (lbl) lbl.textContent = `${g > 0 ? "+" : ""}${Number(g).toFixed(1)}`;
  });
}

function renderPresets(dsp) {
  const bar = document.getElementById("presets-bar");
  bar.innerHTML = "";
  (dsp.presets || []).forEach((name) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn-pill" + (dsp.active_preset === name ? " active" : "");
    btn.textContent = name;
    const desc = dsp.preset_details?.[name]?.description;
    if (desc) btn.title = desc;
    btn.addEventListener("click", async () => {
      const res = await apiPost("/api/dsp/preset", { name });
      if (res.dsp) updateDspUI(res.dsp);
      showToast(`Preset applied: ${name}`);
    });
    bar.appendChild(btn);
  });
}

function updateDspUI(dsp) {
  if (!dsp) return;
  state.dsp = dsp;
  const btn = document.getElementById("btn-dsp-toggle");
  btn.classList.toggle("active", Boolean(dsp.enabled));
  document.getElementById("dsp-toggle-label").textContent = dsp.enabled
    ? "DSP: ACTIVE"
    : "DSP: BYPASS";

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

  renderEqSliders(dsp);
  renderPresets(dsp);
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
    if (res.dsp) {
      state.dsp = res.dsp;
      if (res.dsp.matrix) {
        document.getElementById("matrix-readout").textContent =
          `L[${res.dsp.matrix.LL.toFixed(2)}, ${res.dsp.matrix.RL.toFixed(2)}] R[${res.dsp.matrix.LR.toFixed(2)}, ${res.dsp.matrix.RR.toFixed(2)}]`;
      }
    }
  }, 55);
}

function updateDeviceUI(device, hid) {
  if (!device) return;
  const dot = document.getElementById("conn-dot");
  dot.classList.toggle("online", Boolean(device.connected));
  document.getElementById("hw-subtitle").textContent = device.connected
    ? `${device.product} (${device.usb_vid}:${device.usb_pid}) · SSS1629A5-class · Card ${device.card_index} · USB ${device.bcd_usb} (${device.speed} Mbps)`
    : "GS3 DAC (8888:1234) not detected — plug in device";

  const tbody = document.getElementById("usb-if-body");
  tbody.innerHTML = "";
  (device.interfaces || []).forEach((iface) => {
    const tr = document.createElement("tr");
    const isUnbound = iface.driver === "unbound";
    tr.innerHTML = `
      <td>${iface.interface.split(":").pop()}</td>
      <td>${iface.class}/${iface.subclass}</td>
      <td>${iface.endpoints}</td>
      <td class="${isUnbound ? "unbound" : ""}">${iface.driver}</td>
    `;
    tbody.appendChild(tr);
  });

  if (hid) {
    document.getElementById("hid-status").textContent = hid.active
      ? `HID: ${hid.device_path}`
      : "HID: Inactive";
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

function bindEvents() {
  document.getElementById("btn-dsp-toggle").addEventListener("click", async () => {
    const next = !(state.dsp && state.dsp.enabled);
    const res = await apiPost("/api/dsp/toggle", { enabled: next });
    if (res.dsp) updateDspUI(res.dsp);
    if (res.ok) {
      showToast(next ? "GS3 Studio DSP Engine ENABLED" : "DSP Bypassed (Direct GS3 Hardware)");
    } else {
      showToast(`DSP Error: ${res.error || "failed"}`);
    }
  });

  // Playback volume
  const volPb = document.getElementById("vol-playback");
  volPb.addEventListener("pointerdown", () => { state.draggingMixer = true; });
  volPb.addEventListener("pointerup", () => { state.draggingMixer = false; });
  volPb.addEventListener("input", async () => {
    document.getElementById("val-playback").textContent = `${volPb.value}%`;
    const res = await apiPost("/api/mixer", { playback_volume_pct: Number(volPb.value) });
    if (res.mixer) {
      state.draggingMixer = false;
      updateMixerUI(res.mixer);
    }
  });

  document.getElementById("btn-mute-playback").addEventListener("click", async () => {
    const next = !(state.mixer && state.mixer.playback_muted);
    const res = await apiPost("/api/mixer", { playback_muted: next });
    if (res.mixer) updateMixerUI(res.mixer);
  });

  // Mic volume
  const volMic = document.getElementById("vol-mic");
  volMic.addEventListener("pointerdown", () => { state.draggingMixer = true; });
  volMic.addEventListener("pointerup", () => { state.draggingMixer = false; });
  volMic.addEventListener("input", async () => {
    document.getElementById("val-mic").textContent = `${volMic.value}%`;
    const res = await apiPost("/api/mixer", { mic_volume_pct: Number(volMic.value) });
    if (res.mixer) {
      state.draggingMixer = false;
      updateMixerUI(res.mixer);
    }
  });

  document.getElementById("btn-mute-mic").addEventListener("click", async () => {
    const next = !(state.mixer && state.mixer.mic_muted);
    const res = await apiPost("/api/mixer", { mic_muted: next });
    if (res.mixer) updateMixerUI(res.mixer);
  });

  // Sample rate buttons
  document.querySelectorAll("#rate-buttons button").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const rate = Number(btn.dataset.rate);
      const res = await apiPost("/api/sample-rate", { rate });
      document.querySelectorAll("#rate-buttons button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      showToast(res.message || `Sample rate set to ${rate}`);
    });
  });

  // Spatial controls
  const widthSl = document.getElementById("dsp-width");
  widthSl.addEventListener("input", () => {
    const w = Number(widthSl.value);
    state.dsp.width_pct = w;
    document.getElementById("val-width").textContent = widthLabel(w);
    scheduleDspPush();
  });

  document.querySelectorAll(".quick-pills .btn-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      const w = Number(btn.dataset.width);
      widthSl.value = w;
      state.dsp.width_pct = w;
      document.getElementById("val-width").textContent = widthLabel(w);
      scheduleDspPush();
    });
  });

  const balSl = document.getElementById("dsp-balance");
  balSl.addEventListener("input", () => {
    const b = Number(balSl.value) / 100;
    state.dsp.balance = b;
    document.getElementById("val-balance").textContent = balanceLabel(b);
    scheduleDspPush();
  });

  document.getElementById("dsp-swap").addEventListener("change", (e) => {
    state.dsp.swap_lr = e.target.checked;
    scheduleDspPush();
  });

  // Preamp + Headroom + Flat
  const preSl = document.getElementById("dsp-preamp");
  preSl.addEventListener("input", () => {
    const v = parseFloat(preSl.value);
    state.dsp.preamp_db = v;
    document.getElementById("val-preamp").textContent = `${v > 0 ? "+" : ""}${v.toFixed(1)} dB`;
    scheduleDspPush();
  });

  document.getElementById("dsp-headroom").addEventListener("change", (e) => {
    state.dsp.auto_headroom = e.target.checked;
    scheduleDspPush();
  });

  document.getElementById("btn-eq-flat").addEventListener("click", async () => {
    const res = await apiPost("/api/dsp/preset", { name: "Flat" });
    if (res.dsp) updateDspUI(res.dsp);
    showToast("EQ reset to Flat");
  });

  document.getElementById("btn-save-preset").addEventListener("click", async () => {
    const inp = document.getElementById("preset-name-input");
    const name = inp.value.trim();
    if (!name) return showToast("Enter a preset name first");
    const res = await apiPost("/api/dsp/preset/save", { name });
    if (res.dsp) updateDspUI(res.dsp);
    inp.value = "";
    showToast(`Saved preset: ${name}`);
  });

  // Diagnostics / Test tones
  const toneFreq = document.getElementById("tone-freq");
  toneFreq.addEventListener("input", () => {
    document.getElementById("val-tone-freq").textContent = `${toneFreq.value} Hz`;
  });

  document.querySelectorAll(".btn-test").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const mode = btn.dataset.mode;
      const channel = btn.dataset.channel;
      const freq = Number(toneFreq.value);
      const duration = mode === "sweep" ? 5.0 : 2.5;
      await apiPost("/api/test/play", { mode, channel, freq, duration, volume: 0.2 });
      showToast(`Playing ${mode} (${channel})`);
    });
  });

  document.getElementById("btn-tone-stop").addEventListener("click", async () => {
    await apiPost("/api/test/stop");
    showToast("Stopped test signal");
  });
}

async function init() {
  bindEvents();
  const res = await fetch("/api/state");
  const data = await res.json();
  updateDeviceUI(data.device, data.hid);
  updateStreamUI(data.stream);
  updateMixerUI(data.mixer);
  updateDspUI(data.dsp);
  updateMeters(data.levels);

  const es = new EventSource("/api/events");
  es.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.levels) updateMeters(msg.levels);
    if (msg.stream) updateStreamUI(msg.stream);
    if (msg.mixer) updateMixerUI(msg.mixer);
    if (msg.hid_events && msg.hid_events.length) renderHidEvents(msg.hid_events);
    if (msg.tone) {
      document.getElementById("tone-status").textContent = msg.tone.running
        ? `PLAYING ${msg.tone.mode}`
        : "READY";
    }
  };
}

init();
