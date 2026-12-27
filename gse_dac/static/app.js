/* ==========================================================================
   Bongbetic GSE-DAC Studio Console — Tactile Rotary Knobs, Vertical Meters,
   Hover Descriptions, Limiter Presets, Simple / Advanced Modes
   ========================================================================== */

const state = {
  hw: null,
  profiles: null,
  selectedEqHex: "0x9B",
  selectedInputLimiterCmd: 0x99,
  activeReverb: "off",
  keymap: null,
  lastKeyTs: "",
  dsp: null,
  mixer: null,
  clipLatched: false,
  draggingMixer: false,
  hoverKnobEnabled: true,
  alsaWheelCapture: false,
  hoveredMeta: null,
  focusedMetric: null,
  pinnedMetric: null,
};

const OUTPUT_FX_CMDS = new Set([0x81, 0x8E, 0x8F, 0x91, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98]);
const OUTPUT_GAIN_CMDS = [0xA1, 0xAF, 0xAD, 0xAE, 0xB0, 0xAB, 0xAC];
const INPUT_GAIN_CMDS = [0xA2, 0xA3, 0xA4, 0xA5, 0xA6, 0xA7, 0xA8, 0xA9, 0xAA];

function busForCmd(cmd) {
  return OUTPUT_FX_CMDS.has(cmd) ? "output" : "input";
}

const liveControlRegistry = new Map();
let focusLeaveTimer = null;

const paramTimers = {};
let dspTimer = null;
let hwEqTimer = null;

/* ==================== RICH HOVER DESCRIPTIONS ==================== */

const PARAM_TIPS = {
  // Music FX
  intensity: "Controls how strongly this hardware DSP processor shapes your audio signal.",
  fc: "Crossover / cutoff frequency in Hz where the hardware filter begins acting.",
  f_cut: "High-frequency threshold above which the harmonic exciter adds crisp air and presence.",
  dry: "Level of the untouched original signal mixed back into the output.",
  wet: "Level of the processed effect signal mixed into the output.",
  // Noise Suppression
  threshold: "Level below which the noise gate reduces background hiss/fan noise. Raise slightly if room noise leaks through; lower if soft words clip.",
  ratio: "How strongly noise below the threshold is attenuated (e.g. 4:1 = gentle, 8:1+ = aggressive).",
  attack: "How quickly (ms) the noise gate clamps down once sound drops below the threshold.",
  release: "How smoothly (ms) the gate re-opens and fades back to full level. Too fast sounds choppy.",
  delta_f: "Subtle frequency shift (Hz) applied to the mic to prevent loudspeaker feedback/howling.",
  suppression_mode: "Howling detector aggressiveness mode (0=Off/Light, 1=Normal, 2=Strong).",
  level: "Live amplitude threshold readout for the hardware silence detector.",
  // Reverb & Echo
  dry_scale: "Original dry microphone level inside the room reverb mixer.",
  wet_scale: "Amount of simulated room reflection tail added to your voice.",
  width_scale: "Stereo spread of the reverb reflections from mono (0%) to wide (100%).",
  roomsize_scale: "Virtual acoustic room dimensions — higher values create longer, larger spaces.",
  damping_scale: "High-frequency absorption of the virtual room walls (higher = warmer, darker tail).",
  highcut_freq: "Removes harsh upper frequencies above this Hz before entering the plate reverb.",
  predelay: "Brief gap between your dry voice and the reverb tail, preserving vocal intelligibility.",
  diffusion: "Smoothness/density of early reflections (higher = silky plate, lower = distinct echoes).",
  decay: "Duration of the plate reverb tail before fading out.",
  highfreq_damping: "Frequency where high-end energy decays faster than low mids inside the plate.",
  wetdrymix: "Overall balance between dry vocal (0%) and lush plate reverb (100%).",
  erwet: "Volume of the initial early wall reflections that define the sense of space.",
  erfactor: "Scales the spacing and timing density of early room reflections.",
  erwidth: "Stereo width of the early reflections field.",
  ertolate: "Crossfade balance between early reflections and the smooth late reverb tail.",
  rt60: "Time in milliseconds for the hall reverb to decay by 60 dB (longer = cathedral space).",
  delay: "Delay time in milliseconds between the original signal and its reflection/echo.",
  width: "Stereo width of the late reverb tail.",
  wander: "Subtle pitch modulation inside the reverb tank to prevent metallic ringing.",
  spin: "Rate of chorus modulation moving inside the reverb tail.",
  inputlpf: "Low-pass filter smoothing the signal before it enters the reverb tank.",
  damplpf: "Controls how fast high frequencies fade inside the hall reverb tail.",
  basslpf: "Upper frequency boundary for the low-end reverb bass boost.",
  bassb: "Adds extra warmth and low-end fullness to the reverb decay.",
  outputlpf: "Final warmth filter on the wet reverb output.",
  attenuation: "Echo feedback amount — higher % produces more repeating echo trails.",
  // Limiter / DRC
  thresh_full: "Master ceiling in dB. Peaks above this level are caught by the hardware limiter to prevent 16-bit DAC clipping.",
  thresh_low: "Compression threshold in dB for bass frequencies below the crossover point.",
  thresh_high: "Compression threshold in dB for mid/high frequencies above the crossover point.",
  ratio_full: "Master limiting ratio. Use 4:1 for gentle glue, 10:1 for smooth mastering, or 60–100:1 for brickwall anti-clip.",
  ratio_low: "Compression ratio applied to the low-frequency band.",
  ratio_high: "Compression ratio applied to the mid/high-frequency band.",
  attack_full: "How fast (ms) the master limiter reacts to loud peaks. 2–5 ms catches fast transients before clipping.",
  attack_low: "Attack time (ms) for the bass compressor band.",
  attack_high: "Attack time (ms) for the mid/high compressor band.",
  release_full: "How smoothly (ms) loudness recovers after a peak drops back below threshold.",
  release_low: "Release time (ms) for the bass compressor band.",
  release_high: "Release time (ms) for the mid/high compressor band.",
  pregain_1: "Input drive multiplier into the hardware DRC (1.0x = unity).",
  pregain_2: "Secondary makeup gain multiplier after DRC compression (1.0x = unity).",
  mode: "DRC band architecture: 0 = full-band master limiter, 4 = full 3-band multiband split + master limiter.",
  // Voice & Chorus
  delay_length: "Chorus delay time in ms for thickening the stereo image.",
  mod_depth: "How deeply the chorus LFO sweeps the delayed pitch.",
  mod_rate: "Speed (Hz) of the chorus modulation wave.",
  feedback: "Internal recirculation amount inside the chorus delay line.",
  semitone: "Pitch transposition amount in semitones.",
  key: "Musical root note index used by hardware Auto-Tune.",
  snap_mode: "How aggressively Auto-Tune pulls vocals to the nearest note.",
  pitch_ratio: "Vocal pitch shift percentage (100% = normal, <100% = deeper, >100% = higher).",
  formant_ratio: "Vocal tract character shift (adjust independently from pitch for natural or stylized voices).",
  delay_samples: "Music path delay offset measured in audio samples (48 samples = 1 ms @ 48 kHz).",
};

const GAIN_TIPS = {
  "Music Out Gain": "Final hardware digital output gain for the Music playback bus before DAC conversion.",
  "Mic Bypass Gain": "Direct dry microphone monitoring level before effects.",
  "Mic Echo Gain": "Hardware send/return level for the Mic Echo engine.",
  "Mic Reverb Gain": "Hardware return level for the active Mic Reverb engine (Room / Plate / Pro Hall).",
  "Mic Out Gain": "Master output trim for the microphone bus.",
  "Rec Bypass Gain": "Dry microphone level routed to USB recording.",
  "Rec Effect Gain": "Wet reverb/echo level routed to USB recording.",
  "Rec Music Gain": "Music loopback level mixed into USB recording.",
  "Rec Effect Remind Gain": "Prompt/effect reminder mix into USB recording.",
  "Rec Out Gain": "Master output trim for the USB recording capture interface.",
  "Key Remind Gain": "Volume of hardware button-press confirmation tones.",
  "Effect Remind Gain": "Volume of hardware mode-switch reminder tones.",
  "I2S0 In Gain": "Hardware digital input trim for the internal I2S0 bus.",
  "I2S1 In Gain": "Hardware digital input trim for the internal I2S1 bus.",
  "USB In Gain": "Live USB Audio Class playback input gain (automatically tracks ALSA volume).",
  "SPDIF In Gain": "Hardware digital input trim for the SPDIF receiver.",
};

const FRIENDLY_NAMES = {
  "custom_max_silicon_studio.json": "Max Silicon",
  "custom_expanded_studio_master.json": "Studio Master",
  "custom_hall_reverb_vocal.json": "Hall Reverb",
  "custom_gaming_3d_fps.json": "Gaming 3D",
  "custom_audiophile_pure_flat.json": "Pure Flat",
  "factory_backup.json": "Factory Stock",
};

const MODULE_TIPS = {
  0x92: "Hardware stereo widening processor for headphones and desktop speakers.",
  0x93: "Harmonic sub-bass synthesizer that adds rich deep bass without booming the DAC.",
  0x94: "Classic BP10xx psychoacoustic virtual bass algorithm.",
  0x96: "Adds subtle high-frequency harmonics for extra clarity and sparkle on dull recordings.",
  0x81: "Downward expander on Music playback. Keep OFF for pure audiophile detail at low volumes.",
  0x82: "Real-time hardware downward expander/gate that silences room hiss and laptop fans between phrases.",
  0x83: "Shifts mic frequency slightly (1–10 Hz) to break acoustic feedback loops.",
  0x84: "Automatically detects and notches piercing microphone howling frequencies.",
  0x8D: "Hardware silence detector with live amplitude readout.",
  0x89: "Hardware delay/echo engine with adjustable LPF cutoff, feedback %, and delay ms.",
  0x91: "Stereo modulation chorus processor for thickening instrument or synth playback.",
  0x8F: "Phase-cancellation vocal cut filter for karaoke/instrumental listening.",
  0x95: "Sample-accurate hardware delay line on the music output bus.",
  0x97: "Inverts audio polarity by 180° for speaker phase alignment.",
  0x8E: "Shifts music playback pitch up or down without changing tempo.",
  0x86: "Real-time hardware pitch correction snapping mic vocals to a chosen key.",
  0x87: "Adjusts vocal pitch and formant character in real time.",
  0x88: "Enhanced dual-ratio pitch and formant voice changer.",
  0x85: "Simple semitone pitch shifter for microphone audio.",
};

/* ==================== SHARED HOVER TOOLTIP ENGINE ==================== */

function initTooltipEngine() {
  const tip = document.getElementById("bb-tooltip");
  const tipTitle = document.getElementById("bb-tooltip-title");
  const tipBody = document.getElementById("bb-tooltip-body");

  let activeTarget = null;

  const positionTip = (el) => {
    const r = el.getBoundingClientRect();
    tip.classList.add("show");
    tip.setAttribute("aria-hidden", "false");
    const tw = tip.offsetWidth;
    const th = tip.offsetHeight;
    let left = r.left + r.width / 2 - tw / 2;
    let top = r.top - th - 10;
    if (top < 8) top = r.bottom + 10;
    left = Math.max(8, Math.min(window.innerWidth - tw - 8, left));
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  };

  document.addEventListener("pointerover", (e) => {
    const el = e.target.closest("[data-tip]");
    if (!el || el === activeTarget) return;
    activeTarget = el;
    tipTitle.textContent = el.dataset.tipTitle || "";
    tipBody.textContent = el.dataset.tip || "";
    positionTip(el);
  });

  document.addEventListener("pointerout", (e) => {
    if (!activeTarget) return;
    const to = e.relatedTarget;
    if (to && activeTarget.contains(to)) return;
    activeTarget = null;
    tip.classList.remove("show");
    tip.setAttribute("aria-hidden", "true");
  });

  document.addEventListener("focusin", (e) => {
    const el = e.target.closest("[data-tip]");
    if (!el) return;
    activeTarget = el;
    tipTitle.textContent = el.dataset.tipTitle || "";
    tipBody.textContent = el.dataset.tip || "";
    positionTip(el);
  });

  document.addEventListener("focusout", () => {
    activeTarget = null;
    tip.classList.remove("show");
    tip.setAttribute("aria-hidden", "true");
  });
}

/* ==================== HELPERS ==================== */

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

function formatKnobValue(v, unit, scale) {
  if (Math.abs(v) >= 1000 && (unit === "Hz" || unit === "ms" || unit === "smp")) {
    if (unit === "Hz") return `${(v / 1000).toFixed(1)}k`;
    return `${Math.round(v)}${unit === "ms" ? "ms" : ""}`;
  }
  const num = scale > 1 ? Number(v).toFixed(1) : Math.round(v);
  if (unit === "dB" || unit === "%" || unit === "x" || unit === ":1") return `${num}${unit}`;
  if (unit === "Hz" || unit === "ms") return `${num}${unit}`;
  return `${num}`;
}

/* ==================== THEME & SIMPLE/ADVANCED MODE ==================== */

function applyTheme(theme) {
  const t = theme === "white" ? "white" : "g100";
  document.documentElement.setAttribute("data-bb-theme", t);
  localStorage.setItem("bb_gs3_theme", t);
  const btn = document.getElementById("btn-theme-toggle");
  if (btn) btn.textContent = t === "g100" ? "Light Theme" : "Dark (g100)";
  drawHardwareEqCurves();
}

function applyUiMode(mode) {
  const m = mode === "advanced" ? "advanced" : "simple";
  document.documentElement.setAttribute("data-ui-mode", m);
  localStorage.setItem("bb_gs3_ui_mode", m);
  document.querySelectorAll(".bb-mode-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === m);
  });
  // If switching back to Simple while on an Advanced dock tab, switch dock back to EQ Studio
  if (m === "simple") {
    const activeTab = document.querySelector(".bb-dock-tab.active");
    if (activeTab && activeTab.classList.contains("adv-only")) {
      activateDock("eq-studio");
    }
  }
  // Re-render Pro Hall / Limiter knobs so Simple shows concise curated knobs & Advanced shows all
  if (state.hw && state.hw.available) {
    renderLimiterStrip();
    const fxByCmd = Object.fromEntries((state.hw.effects || []).map((e) => [e.cmd, e]));
    renderReverbDeck(fxByCmd);
  }
}

function applyBusView(view) {
  const v = view === "output" || view === "input" ? view : "all";
  document.documentElement.setAttribute("data-bus-view", v);
  localStorage.setItem("bb_gs3_bus_view", v);
  document.querySelectorAll("#bus-view-switch .bb-bus-filter-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.busView === v);
  });
  drawHardwareEqCurves();
}

/* ==================== VERTICAL LED VU & 24-SEG DSP METERS ==================== */

const VU_SEG_COUNT = 20;
const DSP_SEG_COUNT = 24;

function buildMeterSegments() {
  ["vu-leds-l", "vu-leds-r"].forEach((id) => {
    const el = document.getElementById(id);
    if (!el || el.childElementCount > 0) return;
    for (let i = 0; i < VU_SEG_COUNT; i++) {
      const s = document.createElement("div");
      s.className = "bb-vu-seg";
      el.appendChild(s);
    }
  });
  const dspBar = document.getElementById("dsp-led-bar");
  if (dspBar && dspBar.childElementCount === 0) {
    for (let i = 0; i < DSP_SEG_COUNT; i++) {
      const s = document.createElement("div");
      s.className = "bb-led-seg";
      dspBar.appendChild(s);
    }
  }
}

function updateVuColumn(ledsId, peakId, numId, rmsDb, peakDb) {
  const host = document.getElementById(ledsId);
  if (!host) return;
  const pct = dbToPct(rmsDb);
  const lit = Math.round((pct / 100) * VU_SEG_COUNT);
  const segs = host.children;
  for (let i = 0; i < segs.length; i++) {
    const s = segs[i];
    if (i < lit) {
      s.className = i >= 17 ? "bb-vu-seg on-hot" : i >= 13 ? "bb-vu-seg on-mid" : "bb-vu-seg on-low";
    } else {
      s.className = "bb-vu-seg";
    }
  }
  const peakEl = document.getElementById(peakId);
  if (peakEl) peakEl.style.bottom = `${Math.min(98, dbToPct(peakDb))}%`;
  const numEl = document.getElementById(numId);
  if (numEl) numEl.textContent = rmsDb <= -59.5 ? "-60" : rmsDb.toFixed(0);
}

function updateMeters(levels) {
  if (!levels) return;
  updateVuColumn("vu-leds-l", "peak-l", "db-l", levels.left_rms_db, levels.left_peak_db);
  updateVuColumn("vu-leds-r", "peak-r", "db-r", levels.right_rms_db, levels.right_peak_db);
  if (levels.clip) state.clipLatched = true;
  document.getElementById("clip-badge").classList.toggle("hot", state.clipLatched);
}

function updateDspUtilizationMeter(chip) {
  if (!chip) return;
  const pct = Math.max(0, Math.min(100, Number(chip.dsp_cpu_used_pct || 0)));
  const free = Math.max(0, 100 - pct);
  const usedMhz = chip.dsp_clock_used_mhz ?? Math.round((pct / 100) * 240);
  const maxMhz = chip.dsp_clock_max_mhz ?? 240;

  document.getElementById("dsp-cpu-pct").textContent = String(pct);
  document.getElementById("dsp-mhz").textContent = `${usedMhz} / ${maxMhz} MHz`;
  document.getElementById("dsp-free-pct").textContent = `${free}%`;
  document.getElementById("pill-chip").textContent = `${chip.vendor} BP1048B2 · SDK v${chip.sdk_version}`;

  if (typeof chip.active_module_count === "number") {
    document.getElementById("dsp-active-mods").textContent = `${chip.active_module_count} / 48`;
  }

  const badge = document.getElementById("dsp-zone-badge");
  if (pct >= 84) {
    badge.textContent = "NEAR CEILING";
    badge.className = "bb-zone-badge crit";
  } else if (pct >= 63) {
    badge.textContent = "HIGH LOAD";
    badge.className = "bb-zone-badge high";
  } else {
    badge.textContent = "OPTIMAL";
    badge.className = "bb-zone-badge";
  }

  const bar = document.getElementById("dsp-led-bar");
  bar.setAttribute("aria-valuenow", String(pct));
  const lit = Math.round((pct / 100) * DSP_SEG_COUNT);
  for (let i = 0; i < bar.children.length; i++) {
    const seg = bar.children[i];
    if (i < lit) {
      seg.className = i >= 20 ? "bb-led-seg on-red" : i >= 15 ? "bb-led-seg on-amber" : "bb-led-seg on-green";
    } else {
      seg.className = "bb-led-seg";
    }
  }
}

function updateOffloadUI(offload) {
  if (!offload) return;
  const pct = Math.max(0, Math.min(100, Number(offload.offload_pct || 0)));
  const pill = document.getElementById("offload-pct-pill");
  if (pill) {
    pill.textContent = offload.sw_active_modules === 0 && pct === 100
      ? "100% HARDWARE"
      : `${pct}% OFFLOADED`;
    pill.classList.toggle("mixed", offload.sw_active_modules > 0);
  }
  const fill = document.getElementById("offload-hw-fill");
  if (fill) fill.style.width = `${pct}%`;

  const ha = document.getElementById("offload-host-audio");
  if (ha) ha.textContent = `${Number(offload.host_audio_cpu_pct || 0).toFixed(1)}%`;
  const sc = document.getElementById("offload-sys-cpu");
  if (sc) sc.textContent = `${Number(offload.system_cpu_pct || 0).toFixed(1)}%`;
  const sv = document.getElementById("offload-saved");
  if (sv) sv.textContent = `~${Number(offload.est_core_saved_pct || 0).toFixed(1)}% core`;
}

function updateStreamUI(stream) {
  if (!stream || !stream.playback) return;
  const pb = stream.playback;
  const khz = ((pb.momentary_freq || 48000) / 1000).toFixed(1).replace(".0", "");
  document.getElementById("pill-rate").textContent = `${khz} kHz · ${pb.bits}b`;
}

/* ==================== SVG ROTARY KNOB COMPONENT ==================== */

const SVG_NS = "http://www.w3.org/2000/svg";

function polarToCartesian(cx, cy, r, deg) {
  const rad = ((deg - 90) * Math.PI) / 180.0;
  return { x: cx + r * Math.cos(rad), y: cy + r * Math.sin(rad) };
}

function describeArc(cx, cy, r, startDeg, endDeg) {
  const start = polarToCartesian(cx, cy, r, endDeg);
  const end = polarToCartesian(cx, cy, r, startDeg);
  const largeArc = endDeg - startDeg <= 180 ? "0" : "1";
  return `M ${start.x.toFixed(2)} ${start.y.toFixed(2)} A ${r} ${r} 0 ${largeArc} 0 ${end.x.toFixed(2)} ${end.y.toFixed(2)}`;
}

function updateKnobFocusUI() {
  const btn = document.getElementById("btn-hover-knob-toggle");
  if (btn) {
    btn.textContent = state.hoverKnobEnabled ? "Hover Knob: ON" : "Hover Knob: OFF";
    btn.setAttribute("aria-pressed", String(state.hoverKnobEnabled));
    btn.classList.toggle("is-muted", !state.hoverKnobEnabled);
  }
  const pill = document.getElementById("knob-focus-pill");
  const txt = document.getElementById("knob-focus-text");
  const unpin = document.getElementById("btn-unpin-knob");
  const active = state.pinnedMetric || state.focusedMetric;
  if (!pill || !txt || !unpin) return;
  pill.classList.toggle("active", Boolean(state.hoverKnobEnabled && active));
  pill.classList.toggle("pinned", Boolean(state.pinnedMetric));
  pill.dataset.bus = state.hoverKnobEnabled && active && active.bus ? active.bus : "";
  unpin.style.display = state.pinnedMetric ? "inline-block" : "none";
  if (!state.hoverKnobEnabled || !active) {
    txt.textContent = "KNOB → System Vol";
  } else {
    const valStr = typeof active.value === "number" ? ` ${Number(active.value).toFixed(active.step < 1 ? 1 : 0)}${active.unit || ""}` : "";
    const pinPrefix = state.pinnedMetric ? "📌 " : "";
    txt.textContent = `${pinPrefix}KNOB → ${active.label}${valStr}`;
  }
}

function sendKnobFocusTarget(target) {
  apiPost("/api/knob-focus", { target: target || null }).catch(() => {});
}

function clearFocusClasses() {
  document.querySelectorAll(".knob-focused, .knob-pinned").forEach((el) => {
    el.classList.remove("knob-focused", "knob-pinned");
  });
}

function setPinnedMetric(meta, el) {
  clearFocusClasses();
  state.pinnedMetric = meta ? { ...meta } : null;
  if (state.pinnedMetric && el) el.classList.add("knob-pinned");
  if (state.hoverKnobEnabled) {
    sendKnobFocusTarget(state.pinnedMetric || state.focusedMetric);
  }
  updateKnobFocusUI();
  if (state.pinnedMetric) showToast(`Pinned physical knob → ${state.pinnedMetric.label} (Esc to unpin)`);
  else showToast("Unpinned physical knob");
}

function bindHoverFocus(el, focusMeta, setValueFn) {
  if (!el || !focusMeta || !focusMeta.key) return;
  liveControlRegistry.set(focusMeta.key, { el, meta: focusMeta, setValue: setValueFn });

  el.addEventListener("pointerenter", () => {
    clearTimeout(focusLeaveTimer);
    state.hoveredMeta = focusMeta;
    if (!state.hoverKnobEnabled || state.pinnedMetric) return;
    clearFocusClasses();
    el.classList.add("knob-focused");
    state.focusedMetric = { ...focusMeta };
    sendKnobFocusTarget(state.focusedMetric);
    updateKnobFocusUI();
  });

  el.addEventListener("pointerleave", () => {
    if (state.hoveredMeta && state.hoveredMeta.key === focusMeta.key) {
      state.hoveredMeta = null;
    }
    if (state.pinnedMetric) return;
    el.classList.remove("knob-focused");
    clearTimeout(focusLeaveTimer);
    focusLeaveTimer = setTimeout(() => {
      if (state.pinnedMetric) return;
      if (state.focusedMetric && state.focusedMetric.key === focusMeta.key) {
        state.focusedMetric = null;
        sendKnobFocusTarget(null);
        updateKnobFocusUI();
      }
    }, 180);
  });

  el.addEventListener("auxclick", (e) => {
    if (e.button !== 1) return;
    e.preventDefault();
    if (state.pinnedMetric && state.pinnedMetric.key === focusMeta.key) {
      setPinnedMetric(null, el);
    } else {
      setPinnedMetric(focusMeta, el);
    }
  });
}

function handleKnobUpdate(upd) {
  if (!upd || !upd.key) return;
  if (upd.chip) updateDspUtilizationMeter(upd.chip);
  if (upd.offload) updateOffloadUI(upd.offload);
  const entry = liveControlRegistry.get(upd.key);
  if (entry) {
    entry.meta.value = upd.value;
    if (typeof entry.setValue === "function") entry.setValue(upd.value);
  }
  if (state.focusedMetric && state.focusedMetric.key === upd.key) {
    state.focusedMetric.value = upd.value;
  }
  if (state.pinnedMetric && state.pinnedMetric.key === upd.key) {
    state.pinnedMetric.value = upd.value;
  }
  updateKnobFocusUI();
}

function createKnob({ label, value, min, max, step = 1, unit = "", scale = 1, defaultValue = value, tipTitle = label, tip = "", focusMeta = null, onChange }) {
  const wrap = document.createElement("div");
  wrap.className = "bb-knob";
  wrap.tabIndex = 0;
  wrap.setAttribute("role", "slider");
  wrap.setAttribute("aria-label", label);
  wrap.setAttribute("aria-valuemin", String(min));
  wrap.setAttribute("aria-valuemax", String(max));
  wrap.dataset.tipTitle = tipTitle;
  wrap.dataset.tip = tip || `${label} (${min} to ${max}${unit ? " " + unit : ""}). Drag vertically (Shift for fine), scroll wheel, or double-click to reset.`;

  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 60 60");

  const track = document.createElementNS(SVG_NS, "path");
  track.setAttribute("d", describeArc(30, 30, 22, -135, 135));
  track.setAttribute("fill", "none");
  track.setAttribute("stroke", "var(--bb-border-subtle)");
  track.setAttribute("stroke-width", "4");
  track.setAttribute("stroke-linecap", "round");

  const activeArc = document.createElementNS(SVG_NS, "path");
  activeArc.setAttribute("fill", "none");
  activeArc.setAttribute("stroke", "var(--bb-bus-accent, var(--bb-border-interactive))");
  activeArc.setAttribute("stroke-width", "4");
  activeArc.setAttribute("stroke-linecap", "round");

  const body = document.createElementNS(SVG_NS, "circle");
  body.setAttribute("cx", "30");
  body.setAttribute("cy", "30");
  body.setAttribute("r", "15");
  body.setAttribute("fill", "var(--bb-bg)");
  body.setAttribute("stroke", "var(--bb-border-strong)");
  body.setAttribute("stroke-width", "1.2");

  const pointer = document.createElementNS(SVG_NS, "line");
  pointer.setAttribute("x1", "30");
  pointer.setAttribute("y1", "30");
  pointer.setAttribute("stroke", "var(--bb-text-primary)");
  pointer.setAttribute("stroke-width", "2.2");
  pointer.setAttribute("stroke-linecap", "round");

  svg.append(track, activeArc, body, pointer);

  const lbl = document.createElement("div");
  lbl.className = "bb-knob-lbl";
  lbl.textContent = label;

  const valEl = document.createElement("div");
  valEl.className = "bb-knob-val";

  wrap.append(svg, valEl, lbl);

  let current = Number(value);

  const paint = () => {
    const clamped = Math.max(min, Math.min(max, current));
    current = clamped;
    const norm = max === min ? 0 : (clamped - min) / (max - min);
    const angle = -135 + norm * 270;
    if (angle <= -134.5) {
      activeArc.setAttribute("d", "");
    } else {
      activeArc.setAttribute("d", describeArc(30, 30, 22, -135, angle));
    }
    const pEnd = polarToCartesian(30, 30, 12.5, angle);
    pointer.setAttribute("x2", pEnd.x.toFixed(2));
    pointer.setAttribute("y2", pEnd.y.toFixed(2));
    valEl.textContent = formatKnobValue(clamped, unit, scale);
    wrap.setAttribute("aria-valuenow", String(clamped));
  };

  const emit = () => {
    const rounded = Math.round(current / step) * step;
    current = Math.max(min, Math.min(max, Number(rounded.toFixed(2))));
    paint();
    if (onChange) onChange(current);
  };

  // Vertical pointer drag
  wrap.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    wrap.setPointerCapture(e.pointerId);
    wrap.classList.add("dragging");
    const startY = e.clientY;
    const startVal = current;
    const range = max - min;

    const onMove = (me) => {
      const sensitivity = me.shiftKey ? 480 : 140;
      const dy = startY - me.clientY;
      current = Math.max(min, Math.min(max, startVal + (dy / sensitivity) * range));
      paint();
      if (onChange) {
        const rounded = Number((Math.round(current / step) * step).toFixed(2));
        onChange(rounded);
      }
    };
    const onUp = () => {
      wrap.classList.remove("dragging");
      wrap.removeEventListener("pointermove", onMove);
      wrap.removeEventListener("pointerup", onUp);
      wrap.removeEventListener("pointercancel", onUp);
    };
    wrap.addEventListener("pointermove", onMove);
    wrap.addEventListener("pointerup", onUp);
    wrap.addEventListener("pointercancel", onUp);
  });

  // Mouse wheel fine adjust
  wrap.addEventListener("wheel", (e) => {
    e.preventDefault();
    const dir = e.deltaY < 0 ? 1 : -1;
    const mult = e.shiftKey ? 1 : Math.max(1, Math.round((max - min) / (step * 40)));
    current += dir * step * mult;
    emit();
  }, { passive: false });

  // Double-click reset
  wrap.addEventListener("dblclick", () => {
    current = defaultValue;
    emit();
  });

  // Keyboard arrows
  wrap.addEventListener("keydown", (e) => {
    if (e.key === "ArrowUp" || e.key === "ArrowRight") {
      e.preventDefault();
      current += step * (e.shiftKey ? 1 : 5);
      emit();
    } else if (e.key === "ArrowDown" || e.key === "ArrowLeft") {
      e.preventDefault();
      current -= step * (e.shiftKey ? 1 : 5);
      emit();
    }
  });

  const setValueExternal = (val) => {
    current = Number(val);
    paint();
    if (focusMeta) focusMeta.value = current;
  };
  wrap._setValue = setValueExternal;

  if (focusMeta) {
    focusMeta.value = Number(value);
    bindHoverFocus(wrap, focusMeta, setValueExternal);
  }

  paint();
  return wrap;
}

function sendHwParamDebounced(cmd, paramIndex, value) {
  const key = `${cmd}_${paramIndex}`;
  clearTimeout(paramTimers[key]);
  paramTimers[key] = setTimeout(async () => {
    const res = await apiPost("/api/hw-dsp/param", { cmd, param_index: paramIndex, value });
    if (res.chip) updateDspUtilizationMeter(res.chip);
    if (res.offload) updateOffloadUI(res.offload);
  }, 45);
}

/* ==================== PARAMETRIC EQ RESPONSE CURVES ==================== */

function evalEqDbAtFreq(eq, freq) {
  if (!eq || !eq.enabled) return 0;
  let total = Number(eq.pregain_db || 0);
  const logF = Math.log10(freq);
  (eq.bands || []).forEach((b) => {
    if (!b.enabled || !b.f0) return;
    const logF0 = Math.log10(Math.max(20, b.f0));
    const d = logF - logF0;
    const bw = Math.max(0.12, 0.7 / Math.max(0.3, b.q || 0.7));
    if (b.type === 0) total += b.gain_db * Math.exp(-(d * d) / (2 * bw * bw));
    else if (b.type === 1) total += b.gain_db / (1 + Math.exp((d / 0.22) * 2.5));
    else if (b.type === 2) total += b.gain_db / (1 + Math.exp((-d / 0.22) * 2.5));
    else if (b.type === 4 && freq < b.f0) total -= Math.min(18, 12 * Math.log2(b.f0 / freq));
    else if (b.type === 3 && freq > b.f0) total -= Math.min(18, 12 * Math.log2(freq / b.f0));
  });
  return Math.max(-15, Math.min(15, total));
}

function drawEqCanvas(canvasId, eq, bus = "output") {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;
  const isLight = document.documentElement.getAttribute("data-bb-theme") === "white";

  ctx.clearRect(0, 0, W, H);
  ctx.strokeStyle = isLight ? "rgba(22,22,22,0.12)" : "rgba(244,244,244,0.10)";
  ctx.lineWidth = 1;
  [-12, -6, 0, 6, 12].forEach((db) => {
    const y = H / 2 - (db / 16) * (H / 2);
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(W, y);
    ctx.stroke();
  });
  ctx.strokeStyle = isLight ? "rgba(22,22,22,0.28)" : "rgba(244,244,244,0.24)";
  ctx.beginPath();
  ctx.moveTo(0, H / 2);
  ctx.lineTo(W, H / 2);
  ctx.stroke();

  const pts = [];
  const N = 120;
  for (let i = 0; i <= N; i++) {
    const f = 20 * Math.pow(1000, i / N);
    pts.push({ x: (i / N) * W, y: H / 2 - (evalEqDbAtFreq(eq, f) / 16) * (H / 2) });
  }
  const strokeColor = bus === "input"
    ? (isLight ? "#ba4e00" : "#ff832b")
    : (isLight ? "#00539a" : "#33b1ff");
  const fillColor = bus === "input"
    ? (isLight ? "rgba(212, 91, 0, 0.18)" : "rgba(255, 131, 43, 0.22)")
    : (isLight ? "rgba(15, 98, 254, 0.16)" : "rgba(51, 177, 255, 0.20)");

  ctx.beginPath();
  ctx.moveTo(0, H / 2);
  pts.forEach((p) => ctx.lineTo(p.x, p.y));
  ctx.lineTo(W, H / 2);
  ctx.closePath();
  ctx.fillStyle = eq && eq.enabled ? fillColor : "rgba(141, 141, 141, 0.12)";
  ctx.fill();

  ctx.beginPath();
  pts.forEach((p, idx) => (idx === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
  ctx.strokeStyle = eq && eq.enabled ? strokeColor : "#8d8d8d";
  ctx.lineWidth = 2;
  ctx.stroke();
}

function drawHardwareEqCurves() {
  if (!state.hw || !state.hw.eqs) return;
  drawEqCanvas("mini-eq-canvas", state.hw.eqs["0x9B"], "output");
  const studioBus = state.selectedEqHex === "0x9B" ? "output" : "input";
  drawEqCanvas("studio-eq-canvas", state.hw.eqs[state.selectedEqHex], studioBus);
}

/* ==================== HARDWARE PROFILES & AUTO-BOOT ==================== */

function renderHardwareProfiles(pState) {
  if (!pState) return;
  state.profiles = pState;
  const items = pState.profiles || [];
  const byName = Object.fromEntries(items.map((p) => [p.filename, p]));

  const order = [
    "custom_max_silicon_studio.json",
    "custom_expanded_studio_master.json",
    "custom_hall_reverb_vocal.json",
    "custom_gaming_3d_fps.json",
    "custom_audiophile_pure_flat.json",
    "factory_backup.json",
  ];
  const quickBar = document.getElementById("quick-profile-pills");
  quickBar.innerHTML = "";
  const quickList = order.map((fn) => byName[fn]).filter(Boolean);
  items.forEach((p) => {
    if (p.filename === "live_session.json") return;
    if (!order.includes(p.filename) && quickList.length < 8) quickList.push(p);
  });

  quickList.forEach((p) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "bb-pill-btn" + (p.is_autoboot ? " active" : "");
    const label = FRIENDLY_NAMES[p.filename] || p.name;
    btn.innerHTML = `${p.is_autoboot ? '<span class="bb-autoboot-dot"></span>' : ""}${label}`;
    btn.dataset.tipTitle = `${label} (${p.filename})`;
    btn.dataset.tip = p.notes || "Click to flash this SHA-256 verified profile directly to BP1048B2 SRAM.";
    btn.addEventListener("click", () => flashProfileFile(p.filename, label));
    quickBar.appendChild(btn);
  });

  const list = document.getElementById("hw-profile-list");
  list.innerHTML = "";
  items.forEach((p) => {
    const row = document.createElement("div");
    row.className = "bb-profile-row" + (p.is_autoboot ? " is-ab" : "");
    row.innerHTML = `
      <div class="bb-inline" style="flex-wrap:wrap;">
        <strong>${p.filename}</strong>
        <span class="bb-mono bb-muted">${p.slot_count} slots · ${p.sha256}</span>
        ${p.filename === "live_session.json" ? '<span class="bb-tag-red">LIVE SESSION</span>' : ""}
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
      }
    });
    list.appendChild(row);
  });
}

function updateLivePersistUI(lp) {
  if (!lp) return;
  const pill = document.getElementById("live-persist-status");
  const btn = document.getElementById("btn-auto-persist");
  if (btn) {
    btn.classList.toggle("on", Boolean(lp.enabled));
    btn.setAttribute("aria-pressed", String(Boolean(lp.enabled)));
    btn.textContent = lp.enabled ? "AUTO" : "OFF";
  }
  if (!pill) return;
  pill.className = "bb-mono bb-live-persist-pill";
  if (!lp.enabled) {
    pill.textContent = "AUTO-SAVE OFF";
  } else if (lp.state === "pending" || lp.state === "saving") {
    pill.classList.add("saving");
    pill.textContent = lp.state === "pending" ? "PENDING SAVE..." : "SAVING TO DISK...";
  } else if (lp.state === "saved") {
    pill.classList.add("saved");
    pill.textContent = `SAVED ${lp.last_saved_at} (AUTO-BOOT)`;
  } else if (lp.state === "error") {
    pill.classList.add("error");
    pill.textContent = "AUTO-SAVE ERROR";
  } else {
    pill.textContent = "AUTO-SAVE ON · READY";
  }
}

function scheduleHardwareEqApply() {
  clearTimeout(hwEqTimer);
  hwEqTimer = setTimeout(() => applyCurrentHardwareEq(true), 90);
}

async function flashProfileFile(filename, displayLabel) {
  showToast(`Flashing ${displayLabel} to BP1048B2...`);
  const res = await apiPost("/api/hw-dsp/flash", { filename });
  if (res.ok) {
    if (res.hw_dsp) renderHardwareDSP(res.hw_dsp);
    if (res.offload) updateOffloadUI(res.offload);
    if (res.profiles_state) renderHardwareProfiles(res.profiles_state);
    showToast(`${displayLabel}: ${res.message}`);
  } else {
    showToast(`Flash failed: ${res.error || res.message}`);
  }
}

/* ==================== SPLIT OUTPUT & INPUT LIMITER CARDS ==================== */

function renderLimiterCard(drc, { toggleId, presetBarId, knobsHostId, advHostId, bus }) {
  if (!drc) return;
  const tBtn = document.getElementById(toggleId);
  if (tBtn) {
    tBtn.classList.toggle("on", Boolean(drc.enabled));
    tBtn.setAttribute("aria-pressed", String(Boolean(drc.enabled)));
    tBtn.textContent = drc.enabled ? "ON" : "OFF";
  }

  const pBar = document.getElementById(presetBarId);
  if (pBar) {
    pBar.innerHTML = "";
    const presets = state.hw.limiter_presets || {};
    Object.entries(presets).forEach(([name, desc]) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "bb-pill-btn";
      btn.textContent = name.replace(" (Bypass)", "").replace(" (3-Band)", "");
      btn.dataset.tipTitle = `Limiter Preset: ${name}`;
      btn.dataset.tip = desc;
      btn.addEventListener("click", async () => {
        const res = await apiPost("/api/hw-dsp/limiter-preset", { cmd: drc.cmd, name });
        if (res.ok && res.drc) {
          const idx = state.hw.drcs.findIndex((x) => x.cmd === drc.cmd);
          if (idx >= 0) state.hw.drcs[idx] = res.drc;
          if (res.chip) updateDspUtilizationMeter(res.chip);
          if (res.offload) updateOffloadUI(res.offload);
          renderLimiterStrip();
          showToast(`${drc.name}: ${name}`);
        }
      });
      pBar.appendChild(btn);
    });
  }

  const byKey = Object.fromEntries((drc.params || []).map((p) => [p.key, p]));
  const mainHost = document.getElementById(knobsHostId);
  if (mainHost) {
    mainHost.innerHTML = "";
    ["thresh_full", "ratio_full", "attack_full", "release_full", "fc", "pregain_1"].forEach((k) => {
      const p = byKey[k];
      if (!p) return;
      mainHost.appendChild(
        createKnob({
          label: p.label.replace("Full ", ""),
          value: p.value,
          min: p.min,
          max: p.max,
          step: p.scale > 1 ? (k === "pregain_1" ? 0.05 : 0.5) : 1,
          unit: p.unit,
          scale: p.scale,
          tipTitle: `${drc.name} — ${p.label}`,
          tip: PARAM_TIPS[k] || "",
          focusMeta: {
            key: `hw_param:${drc.cmd}:${p.index}`,
            kind: "hw_param",
            bus,
            cmd: drc.cmd,
            param_index: p.index,
            label: `${drc.name.split(" ")[0]} ${p.label.replace("Full ", "")}`,
            value: p.value,
            min: p.min,
            max: p.max,
            step: p.scale > 1 ? (k === "pregain_1" ? 0.05 : 0.5) : 1,
            unit: p.unit,
            scale: p.scale,
          },
          onChange: (val) => sendHwParamDebounced(drc.cmd, p.index, val),
        })
      );
    });
  }

  const advHost = document.getElementById(advHostId);
  if (advHost) {
    advHost.innerHTML = "";
    [
      "mode", "thresh_low", "ratio_low", "attack_low", "release_low",
      "thresh_high", "ratio_high", "attack_high", "release_high", "pregain_2",
    ].forEach((k) => {
      const p = byKey[k];
      if (!p) return;
      advHost.appendChild(
        createKnob({
          label: p.label,
          value: p.value,
          min: p.min,
          max: p.max,
          step: p.scale > 1 ? (k === "pregain_2" ? 0.05 : 0.5) : 1,
          unit: p.unit,
          scale: p.scale,
          tipTitle: `${drc.name} — ${p.label}`,
          tip: PARAM_TIPS[k] || "",
          focusMeta: {
            key: `hw_param:${drc.cmd}:${p.index}`,
            kind: "hw_param",
            bus,
            cmd: drc.cmd,
            param_index: p.index,
            label: `${drc.name.split(" ")[0]} ${p.label}`,
            value: p.value,
            min: p.min,
            max: p.max,
            step: p.scale > 1 ? (k === "pregain_2" ? 0.05 : 0.5) : 1,
            unit: p.unit,
            scale: p.scale,
          },
          onChange: (val) => sendHwParamDebounced(drc.cmd, p.index, val),
        })
      );
    });
  }
}

function renderLimiterStrip() {
  if (!state.hw || !state.hw.drcs) return;
  const outDrc = state.hw.drcs.find((d) => d.cmd === 0x98);
  renderLimiterCard(outDrc, {
    toggleId: "btn-out-limiter-toggle",
    presetBarId: "out-limiter-preset-bar",
    knobsHostId: "out-limiter-knobs",
    advHostId: "out-limiter-adv",
    bus: "output",
  });

  const inDrc = state.hw.drcs.find((d) => d.cmd === state.selectedInputLimiterCmd)
    || state.hw.drcs.find((d) => d.cmd === 0x99);
  if (inDrc) {
    const hexEl = document.getElementById("in-limiter-hex");
    if (hexEl) hexEl.textContent = inDrc.cmd_hex;
    document.querySelectorAll("#in-limiter-target-tabs .bb-seg-btn").forEach((b) => {
      b.classList.toggle("active", parseInt(b.dataset.drc, 16) === inDrc.cmd);
    });
    renderLimiterCard(inDrc, {
      toggleId: "btn-in-limiter-toggle",
      presetBarId: "in-limiter-preset-bar",
      knobsHostId: "in-limiter-knobs",
      advHostId: "in-limiter-adv",
      bus: "input",
    });
  }
}

/* ==================== HARDWARE DSP ROTARY KNOB MODULES ==================== */

function buildKnobModule(mod) {
  const card = document.createElement("div");
  card.className = "bb-module" + (mod.enabled ? " on" : "");

  const top = document.createElement("div");
  top.className = "bb-module-top";
  top.innerHTML = `
    <div class="bb-module-title" data-tip-title="${mod.name} (${mod.cmd_hex})" data-tip="${MODULE_TIPS[mod.cmd] || 'On-chip BP1048B2 hardware audio processor.'}">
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
  body.style.display = mod.enabled && nonEnable.length > 0 ? "block" : "none";

  const bools = nonEnable.filter((p) => p.unit === "bool");
  const nums = nonEnable.filter((p) => p.unit !== "bool");

  if (bools.length > 0) {
    const bRow = document.createElement("div");
    bRow.className = "bb-bool-row";
    bools.forEach((p) => {
      const lbl = document.createElement("label");
      lbl.className = "bb-check";
      lbl.dataset.tipTitle = `${mod.name} — ${p.label}`;
      lbl.dataset.tip = PARAM_TIPS[p.key] || "";
      lbl.innerHTML = `<input type="checkbox" ${p.value ? "checked" : ""} /><span>${p.label}</span>`;
      lbl.querySelector("input").addEventListener("change", (e) => {
        sendHwParamDebounced(mod.cmd, p.index, e.target.checked ? 1 : 0);
      });
      bRow.appendChild(lbl);
    });
    body.appendChild(bRow);
  }

  if (nums.length > 0) {
    const kGrid = document.createElement("div");
    kGrid.className = "bb-knob-grid";
    nums.forEach((p) => {
      kGrid.appendChild(
        createKnob({
          label: p.label,
          value: p.value,
          min: p.min,
          max: p.max,
          step: p.scale > 1 ? 0.5 : 1,
          unit: p.unit,
          scale: p.scale,
          tipTitle: `${mod.name} — ${p.label}`,
          tip: PARAM_TIPS[p.key] || "",
          focusMeta: {
            key: `hw_param:${mod.cmd}:${p.index}`,
            kind: "hw_param",
            bus: busForCmd(mod.cmd),
            cmd: mod.cmd,
            param_index: p.index,
            label: `${mod.name} ${p.label}`,
            value: p.value,
            min: p.min,
            max: p.max,
            step: p.scale > 1 ? 0.5 : 1,
            unit: p.unit,
            scale: p.scale,
          },
          onChange: (val) => sendHwParamDebounced(mod.cmd, p.index, val),
        })
      );
    });
    body.appendChild(kGrid);
  }

  if (nonEnable.length > 0) card.appendChild(body);

  toggleBtn.addEventListener("click", async () => {
    const next = !mod.enabled;
    const res = await apiPost("/api/hw-dsp/param", { cmd: mod.cmd, param_index: 0, value: next ? 1 : 0 });
    if (res.ok && res.effect) {
      mod.enabled = res.effect.enabled;
      card.classList.toggle("on", mod.enabled);
      toggleBtn.classList.toggle("on", mod.enabled);
      toggleBtn.setAttribute("aria-pressed", String(mod.enabled));
      toggleBtn.textContent = mod.enabled ? "ON" : "OFF";
      body.style.display = mod.enabled && nonEnable.length > 0 ? "block" : "none";
      if (res.chip) updateDspUtilizationMeter(res.chip);
      showToast(`${mod.name}: ${mod.enabled ? "ON" : "OFF"}`);
    }
  });

  return card;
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

  // Sync Headphone Monitor (0xA4) & USB Mic Capture (0xA7) reverb bus buttons
  const gainsByCmd = Object.fromEntries(((state.hw && state.hw.gains) || []).map((g) => [g.cmd, g]));
  const monBtn = document.getElementById("btn-rev-mon-bus");
  if (monBtn && gainsByCmd[0xA4]) {
    const m = Boolean(gainsByCmd[0xA4].muted);
    monBtn.classList.toggle("is-muted", m);
    monBtn.textContent = `Headphone Monitor (0xA4): ${m ? "MUTED" : "ON"}`;
  }
  const usbBtn = document.getElementById("btn-rev-usb-bus");
  if (usbBtn && gainsByCmd[0xA7]) {
    const m = Boolean(gainsByCmd[0xA7].muted);
    usbBtn.classList.toggle("is-muted", m);
    usbBtn.textContent = `USB Mic Capture (0xA7): ${m ? "MUTED" : "ON"}`;
  }

  const body = document.getElementById("active-reverb-controls");
  body.innerHTML = "";
  const isAdv = document.documentElement.getAttribute("data-ui-mode") === "advanced";

  if (active === "off") {
    body.innerHTML = `<div class="bb-help">Select Room, Plate, or Pro Hall to engage 100% hardware reverb on the microphone path.</div>`;
  } else {
    const cmd = parseInt(active, 16);
    const mod = fxByCmd[cmd];
    if (mod) {
      const nonEnable = (mod.params || []).slice(1);
      const bools = nonEnable.filter((p) => p.unit === "bool");
      let nums = nonEnable.filter((p) => p.unit !== "bool");
      // In Simple mode, show the 6 most musical knobs for Pro Hall
      if (!isAdv && cmd === 0x8C) {
        const keep = ["dry", "wet", "rt60", "delay", "width", "damplpf"];
        nums = nums.filter((p) => keep.includes(p.key));
      }
      if (bools.length > 0 && isAdv) {
        const bRow = document.createElement("div");
        bRow.className = "bb-bool-row";
        bools.forEach((p) => {
          const lbl = document.createElement("label");
          lbl.className = "bb-check";
          lbl.innerHTML = `<input type="checkbox" ${p.value ? "checked" : ""} /><span>${p.label}</span>`;
          lbl.querySelector("input").addEventListener("change", (e) => {
            sendHwParamDebounced(cmd, p.index, e.target.checked ? 1 : 0);
          });
          bRow.appendChild(lbl);
        });
        body.appendChild(bRow);
      }
      const kGrid = document.createElement("div");
      kGrid.className = "bb-knob-grid";
      nums.forEach((p) => {
        kGrid.appendChild(
          createKnob({
            label: p.label,
            value: p.value,
            min: p.min,
            max: p.max,
            step: p.scale > 1 ? 0.5 : 1,
            unit: p.unit,
            scale: p.scale,
            tipTitle: `${mod.name} — ${p.label}`,
            tip: PARAM_TIPS[p.key] || "",
            focusMeta: {
              key: `hw_param:${cmd}:${p.index}`,
              kind: "hw_param",
              bus: "input",
              cmd,
              param_index: p.index,
              label: `${mod.name} ${p.label}`,
              value: p.value,
              min: p.min,
              max: p.max,
              step: p.scale > 1 ? 0.5 : 1,
              unit: p.unit,
              scale: p.scale,
            },
            onChange: (val) => sendHwParamDebounced(cmd, p.index, val),
          })
        );
      });
      body.appendChild(kGrid);
    }
  }

  const echoHost = document.getElementById("mic-echo-host");
  echoHost.innerHTML = "";
  if (fxByCmd[0x89]) echoHost.appendChild(buildKnobModule(fxByCmd[0x89]));
}

async function selectReverbMode(mode) {
  const res = await apiPost("/api/hw-dsp/reverb-mode", { mode });
  if (res.hw_dsp) renderHardwareDSP(res.hw_dsp);
  if (res.offload) updateOffloadUI(res.offload);
  if (res.ok && res.hw_dsp) {
    const fxByCmd = Object.fromEntries((res.hw_dsp.effects || []).map((e) => [e.cmd, e]));
    const targetCmd = mode === "off" ? null : parseInt(mode, 16);
    showToast(mode === "off" ? "Hardware Reverb: OFF" : `Hardware Reverb: ${fxByCmd[targetCmd]?.name} (0xA4 & 0xA7 active)`);
  } else {
    showToast(res.error || "Reverb switch failed");
  }
}

function renderMicNoisePresets() {
  const bar = document.getElementById("mic-noise-presets");
  if (!bar || !state.hw) return;
  bar.innerHTML = "";
  const presets = state.hw.noise_presets || {};
  Object.entries(presets).forEach(([name, desc]) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "bb-btn bb-btn-ghost bb-btn-xs";
    btn.textContent = name.split(" (")[0];
    btn.dataset.tipTitle = `Mic Noise Gate: ${name}`;
    btn.dataset.tip = desc;
    btn.addEventListener("click", async () => {
      const res = await apiPost("/api/hw-dsp/noise-preset", { cmd: 0x82, name });
      if (res.ok && res.effect) {
        const idx = state.hw.effects.findIndex((e) => e.cmd === 0x82);
        if (idx >= 0) state.hw.effects[idx] = res.effect;
        if (res.chip) updateDspUtilizationMeter(res.chip);
        if (res.offload) updateOffloadUI(res.offload);
        renderHardwareDSP(state.hw);
        showToast(`Mic Noise Gate: ${name}`);
      }
    });
    bar.appendChild(btn);
  });
}

function renderHardwareDSP(hw) {
  state.hw = hw;
  const banner = document.getElementById("hw-unavailable");
  if (!hw || !hw.available) {
    banner.style.display = "block";
    return;
  }
  banner.style.display = "none";
  updateDspUtilizationMeter(hw.chip);

  const fxByCmd = Object.fromEntries((hw.effects || []).map((e) => [e.cmd, e]));

  // Limiter Strip
  renderLimiterStrip();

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

  // Left: Primary Music FX
  const musicPrimary = document.getElementById("music-primary-fx");
  musicPrimary.innerHTML = "";
  [0x92, 0x93, 0x96, 0x81].forEach((cmd) => {
    if (fxByCmd[cmd]) musicPrimary.appendChild(buildKnobModule(fxByCmd[cmd]));
  });

  // Left: Extra Music FX (Advanced)
  const musicExtra = document.getElementById("music-extra-fx");
  musicExtra.innerHTML = "";
  [0x94, 0x91, 0x8F, 0x95, 0x97, 0x8E].forEach((cmd) => {
    if (fxByCmd[cmd]) musicExtra.appendChild(buildKnobModule(fxByCmd[cmd]));
  });

  // Right: Noise Cancellation & Feedback
  renderMicNoisePresets();
  const micNoise = document.getElementById("mic-noise-fx");
  micNoise.innerHTML = "";
  [0x82, 0x84, 0x83, 0x8D].forEach((cmd) => {
    if (fxByCmd[cmd]) micNoise.appendChild(buildKnobModule(fxByCmd[cmd]));
  });

  // Right: Unified Reverb Deck
  renderReverbDeck(fxByCmd);

  // Right: Voice FX (Advanced)
  const micVoice = document.getElementById("mic-voice-fx");
  micVoice.innerHTML = "";
  [0x86, 0x87, 0x88, 0x85].forEach((cmd) => {
    if (fxByCmd[cmd]) micVoice.appendChild(buildKnobModule(fxByCmd[cmd]));
  });

  // Dock 1: EQ Studio (10 Vertical Faders + Table)
  renderHardwareEqSelector(hw.eqs || {});
  renderHardwareEqControls();
  drawHardwareEqCurves();

  // Dock 2: 16-Channel Vertical Hardware Mixer
  renderHardwareGains(hw.gains || []);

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

/* ==================== 6-ENGINE EQ STUDIO (10 VERTICAL FADERS) ==================== */

function renderHardwareEqSelector(eqs) {
  const bar = document.getElementById("hw-eq-selector");
  bar.innerHTML = "";
  const entries = Object.entries(eqs);
  const outEntries = entries.filter(([hex]) => hex === "0x9B");
  const inEntries = entries.filter(([hex]) => hex !== "0x9B");

  const makeBtn = ([hex, eq], bus) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "bb-pill-btn" + (state.selectedEqHex === hex ? " active" : "");
    btn.dataset.bus = bus;
    btn.innerHTML = `<span class="bb-bus-dot"></span>${eq.name} (${eq.enabled ? "ON" : "OFF"})`;
    btn.addEventListener("click", () => {
      state.selectedEqHex = hex;
      renderHardwareEqSelector(eqs);
      renderHardwareEqControls();
      drawHardwareEqCurves();
    });
    return btn;
  };

  outEntries.forEach((e) => bar.appendChild(makeBtn(e, "output")));
  if (outEntries.length && inEntries.length) {
    const sep = document.createElement("span");
    sep.className = "bb-eq-bus-sep";
    sep.setAttribute("aria-hidden", "true");
    bar.appendChild(sep);
  }
  inEntries.forEach((e) => bar.appendChild(makeBtn(e, "input")));

  const dockEl = document.getElementById("dock-eq-studio");
  if (dockEl) dockEl.dataset.bus = state.selectedEqHex === "0x9B" ? "output" : "input";
}

function renderHardwareEqControls() {
  if (!state.hw || !state.hw.eqs) return;
  const eq = state.hw.eqs[state.selectedEqHex];
  if (!eq) return;

  document.getElementById("hw-eq-enable").checked = Boolean(eq.enabled);
  document.getElementById("hw-eq-pregain").value = eq.pregain_db;
  document.getElementById("val-hw-eq-pregain").textContent = `${eq.pregain_db.toFixed(2)} dB`;

  // 10 Vertical Faders
  const vfHost = document.getElementById("hw-eq-vfaders");
  vfHost.innerHTML = "";
  eq.bands.forEach((b, idx) => {
    const col = document.createElement("div");
    col.className = "bb-eq-vfader-col";
    col.dataset.tipTitle = `Band #${idx + 1} (${b.f0} Hz · ${b.type_name})`;
    col.dataset.tip = "Drag vertically to boost or cut this hardware EQ band (±15 dB). Click Apply to Silicon to flash to BP1048B2.";
    const fLabel = b.f0 >= 1000 ? `${(b.f0 / 1000).toFixed(b.f0 % 1000 === 0 ? 0 : 1)}k` : `${b.f0}`;
    col.innerHTML = `
      <span class="bb-mono" id="vf-g-${idx}">${b.gain_db > 0 ? "+" : ""}${b.gain_db.toFixed(1)}</span>
      <input type="range" id="vf-sl-${idx}" min="-15" max="15" step="0.5" value="${b.gain_db}" />
      <span class="bb-mono bb-muted">${fLabel}</span>
    `;
    const sl = col.querySelector("input");
    const lblEl = col.querySelector(`#vf-g-${idx}`);
    sl.addEventListener("input", (e) => {
      const g = parseFloat(e.target.value);
      b.gain_db = g;
      b.enabled = true;
      lblEl.textContent = `${g > 0 ? "+" : ""}${g.toFixed(1)}`;
      const tableRow = document.querySelectorAll("#hw-eq-tbody tr")[idx];
      if (tableRow) {
        tableRow.querySelector(".eq-en").checked = true;
        tableRow.querySelector(".eq-g").value = g;
      }
      drawHardwareEqCurves();
      scheduleHardwareEqApply();
    });
    bindHoverFocus(
      col,
      {
        key: `hw_eq_band:${eq.cmd}:${idx}`,
        kind: "hw_eq_band",
        bus: eq.cmd === 0x9B ? "output" : "input",
        cmd: eq.cmd,
        band_index: idx,
        label: `${eq.name} ${fLabel}Hz`,
        value: b.gain_db,
        min: -15,
        max: 15,
        step: 0.5,
        unit: "dB",
      },
      (val) => {
        const g = Number(val);
        b.gain_db = g;
        b.enabled = true;
        sl.value = g;
        lblEl.textContent = `${g > 0 ? "+" : ""}${g.toFixed(1)}`;
        const tableRow = document.querySelectorAll("#hw-eq-tbody tr")[idx];
        if (tableRow) {
          tableRow.querySelector(".eq-en").checked = true;
          tableRow.querySelector(".eq-g").value = g;
        }
        drawHardwareEqCurves();
      }
    );
    vfHost.appendChild(col);
  });

  // Parametric Table (Advanced mode)
  const tbody = document.getElementById("hw-eq-tbody");
  tbody.innerHTML = "";
  const typeOpts = [[0, "PEQ"], [1, "LowShelf"], [2, "HighShelf"], [3, "LowPass"], [4, "HighPass"], [5, "BandPass"]];
  eq.bands.forEach((b, idx) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="bb-mono">#${b.index + 1}</td>
      <td><input type="checkbox" class="eq-en" ${b.enabled ? "checked" : ""} /></td>
      <td><select class="eq-type">${typeOpts.map(([v, l]) => `<option value="${v}" ${b.type === v ? "selected" : ""}>${l}</option>`).join("")}</select></td>
      <td><input type="number" class="eq-f0" min="20" max="20000" step="10" value="${b.f0}" /></td>
      <td><input type="number" class="eq-q" min="0.3" max="16" step="0.1" value="${b.q}" /></td>
      <td><input type="number" class="eq-g" min="-15" max="15" step="0.5" value="${b.gain_db}" /></td>
    `;
    tr.querySelector(".eq-g").addEventListener("input", (e) => {
      const g = parseFloat(e.target.value) || 0;
      b.gain_db = g;
      const sl = document.getElementById(`vf-sl-${idx}`);
      const lbl = document.getElementById(`vf-g-${idx}`);
      if (sl) sl.value = g;
      if (lbl) lbl.textContent = `${g > 0 ? "+" : ""}${g.toFixed(1)}`;
      drawHardwareEqCurves();
      scheduleHardwareEqApply();
    });
    tr.querySelector(".eq-en").addEventListener("change", () => scheduleHardwareEqApply());
    tr.querySelector(".eq-type").addEventListener("change", () => scheduleHardwareEqApply());
    tr.querySelector(".eq-f0").addEventListener("change", () => scheduleHardwareEqApply());
    tr.querySelector(".eq-q").addEventListener("change", () => scheduleHardwareEqApply());
    tbody.appendChild(tr);
  });
}

async function applyCurrentHardwareEq(quiet = false) {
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
    if (res.chip) updateDspUtilizationMeter(res.chip);
    if (res.offload) updateOffloadUI(res.offload);
    if (quiet) {
      drawHardwareEqCurves();
      if (state.selectedEqHex === "0x9B") {
        const eqCard = document.getElementById("music-eq-card");
        const eqBtn = document.getElementById("btn-toggle-music-eq");
        if (eqCard) eqCard.classList.toggle("on", Boolean(res.eq.enabled));
        if (eqBtn) {
          eqBtn.classList.toggle("on", Boolean(res.eq.enabled));
          eqBtn.textContent = res.eq.enabled ? "ON" : "OFF";
        }
        const activeBands = (res.eq.bands || []).filter((b) => b.enabled).length;
        const metaEl = document.getElementById("music-eq-meta");
        if (metaEl) metaEl.textContent = `0x9B · ${activeBands}/10 bands`;
      }
    } else {
      renderHardwareDSP(state.hw);
      showToast(`Applied ${eq.name} to BP1048B2 silicon`);
    }
  } else if (!quiet) {
    showToast(`EQ Error: ${res.error || "failed"}`);
  }
}

/* ==================== 16-CHANNEL VERTICAL HARDWARE MIXER ==================== */

function renderHardwareGains(gains) {
  const outGrid = document.getElementById("hw-gain-grid-output");
  const inGrid = document.getElementById("hw-gain-grid-input");
  if (!outGrid || !inGrid) return;
  outGrid.innerHTML = "";
  inGrid.innerHTML = "";

  const byCmd = Object.fromEntries(gains.map((g) => [g.cmd, g]));
  const buildStrip = (g, bus) => {
    const strip = document.createElement("div");
    strip.className = "bb-vmix-strip";
    strip.dataset.tipTitle = `${g.name} (${g.cmd_hex} · ${bus.toUpperCase()})`;
    strip.dataset.tip = GAIN_TIPS[g.name] || "Internal Q4.12 hardware bus gain control.";
    strip.innerHTML = `
      <span class="bb-mono" style="font-size:10.5px;">${g.gain_db >= 0 ? "+" : ""}${g.gain_db.toFixed(1)}</span>
      <input type="range" min="-40" max="12" step="0.5" value="${Math.max(-40, g.gain_db)}" aria-label="${g.name}" />
      <span class="bb-vmix-name">${g.name.replace(" Gain", "")}</span>
      <button type="button" class="bb-btn bb-btn-ghost bb-btn-xs ${g.muted ? "is-muted" : ""}">${g.muted ? "M" : "ON"}</button>
    `;
    const sl = strip.querySelector("input");
    const dbEl = strip.querySelector(".bb-mono");
    const muteBtn = strip.querySelector("button");

    sl.addEventListener("input", () => {
      const db = parseFloat(sl.value);
      dbEl.textContent = `${db >= 0 ? "+" : ""}${db.toFixed(1)}`;
      const key = `gain_${g.cmd}`;
      clearTimeout(paramTimers[key]);
      paramTimers[key] = setTimeout(() => apiPost("/api/hw-dsp/gain", { cmd: g.cmd, gain_db: db }), 45);
    });
    muteBtn.addEventListener("click", async () => {
      const res = await apiPost("/api/hw-dsp/gain", { cmd: g.cmd, muted: !g.muted });
      if (res.ok && res.gain) {
        g.muted = res.gain.muted;
        muteBtn.classList.toggle("is-muted", g.muted);
        muteBtn.textContent = g.muted ? "M" : "ON";
      }
    });
    bindHoverFocus(
      strip,
      {
        key: `hw_gain:${g.cmd}`,
        kind: "hw_gain",
        bus,
        cmd: g.cmd,
        label: g.name,
        value: g.gain_db,
        min: -40,
        max: 12,
        step: 0.5,
        unit: "dB",
      },
      (val) => {
        const db = Number(val);
        g.gain_db = db;
        sl.value = Math.max(-40, db);
        dbEl.textContent = `${db >= 0 ? "+" : ""}${db.toFixed(1)}`;
      }
    );
    return strip;
  };

  OUTPUT_GAIN_CMDS.forEach((cmd) => { if (byCmd[cmd]) outGrid.appendChild(buildStrip(byCmd[cmd], "output")); });
  INPUT_GAIN_CMDS.forEach((cmd) => { if (byCmd[cmd]) inGrid.appendChild(buildStrip(byCmd[cmd], "input")); });
}

/* ==================== HARDWARE KEY REMAPPER ==================== */

function renderKeymap(km) {
  if (!km) return;
  state.keymap = km;
  if (typeof km.hover_knob_enabled === "boolean") state.hoverKnobEnabled = km.hover_knob_enabled;
  if (typeof km.alsa_wheel_capture === "boolean") state.alsaWheelCapture = km.alsa_wheel_capture;
  const chkWheel = document.getElementById("chk-alsa-wheel");
  if (chkWheel) chkWheel.checked = state.alsaWheelCapture;
  updateKnobFocusUI();

  const enBtn = document.getElementById("btn-km-enable");
  if (enBtn) {
    enBtn.classList.toggle("on", Boolean(km.enabled));
    enBtn.setAttribute("aria-pressed", String(Boolean(km.enabled)));
    enBtn.textContent = km.enabled ? (km.grabbed ? "INTERCEPTING" : "ON") : "OFF";
  }

  const dot = document.getElementById("km-dot");
  if (dot) dot.classList.toggle("online", Boolean(km.active));

  const grid = document.getElementById("km-grid");
  if (!grid) return;
  grid.innerHTML = "";

  // Group actions for clean <optgroup> dropdowns
  const groups = {};
  (km.actions || []).forEach((a) => {
    if (!groups[a.group]) groups[a.group] = [];
    groups[a.group].push(a);
  });

  const mappings = km.mappings || {};
  (km.keys || []).forEach((k) => {
    const current = mappings[k.key] || "passthrough";
    const card = document.createElement("div");
    card.className = "bb-keymap-card" + (current !== "passthrough" ? " is-remapped" : "");
    card.dataset.keyName = k.key;
    card.dataset.tipTitle = `${k.label} (${k.key})`;
    card.dataset.tip = `${k.desc} — Linux evdev code ${k.code}. Choose a new action below or press Test to fire it immediately.`;

    const optionsHtml = Object.entries(groups)
      .map(
        ([gName, list]) =>
          `<optgroup label="${gName}">${list
            .map((a) => `<option value="${a.id}" ${a.id === current ? "selected" : ""}>${a.label}</option>`)
            .join("")}</optgroup>`
      )
      .join("");

    card.innerHTML = `
      <div class="bb-keymap-head">
        <div>
          <span class="bb-keymap-name">${k.label}</span>
          <span class="bb-mono bb-muted" style="margin-left:6px;">${k.key} · ${k.code}</span>
        </div>
        ${current !== "passthrough" ? '<span class="bb-tag-red">REMAPPED</span>' : '<span class="bb-mono bb-muted">DEFAULT</span>'}
      </div>
      <div class="bb-keymap-row">
        <select class="bb-select" aria-label="Action for ${k.label}">${optionsHtml}</select>
        <button type="button" class="bb-btn bb-btn-secondary bb-btn-sm btn-km-test">Test</button>
      </div>
    `;

    const sel = card.querySelector("select");
    sel.addEventListener("change", async () => {
      const action = sel.value;
      const res = await apiPost("/api/keymap", { mappings: { [k.key]: action } });
      if (res.ok && res.keymap) {
        renderKeymap(res.keymap);
        showToast(`Mapped ${k.label} → ${sel.options[sel.selectedIndex].text}`);
      }
    });

    card.querySelector(".btn-km-test").addEventListener("click", async () => {
      const res = await apiPost("/api/keymap/test", { action: sel.value });
      if (res.ok) {
        if (res.hw_dsp) renderHardwareDSP(res.hw_dsp);
        if (res.mixer) updateMixerUI(res.mixer);
        if (res.profiles_state) renderHardwareProfiles(res.profiles_state);
        showToast(res.message || `Tested ${k.label} action`);
      } else {
        showToast(`Test error: ${res.error}`);
      }
    });

    grid.appendChild(card);
  });

  if (km.last_key) highlightPressedKey(km.last_key);
}

function highlightPressedKey(lk) {
  if (!lk || !lk.key) return;
  const sig = `${lk.ts}_${lk.key}_${lk.code}`;
  const txt = document.getElementById("km-last-key-text");
  if (txt) txt.textContent = `LAST: ${lk.key} (${lk.ts})`;
  if (sig === state.lastKeyTs) return;
  state.lastKeyTs = sig;
  const card = document.querySelector(`.bb-keymap-card[data-key-name="${lk.key}"]`);
  if (card) {
    card.classList.add("just-pressed");
    setTimeout(() => card.classList.remove("just-pressed"), 550);
  }
}

/* ==================== ALSA, DEVICE, HID & HOST DSP ==================== */

function updateMixerUI(mixer) {
  if (!mixer || state.draggingMixer) return;
  state.mixer = mixer;
  document.getElementById("vol-playback").value = mixer.playback_volume_pct;
  document.getElementById("val-playback").textContent = `${mixer.playback_volume_pct}%`;
  const btnPb = document.getElementById("btn-mute-playback");
  btnPb.classList.toggle("is-muted", mixer.playback_muted);
  btnPb.textContent = mixer.playback_muted ? "MUTED" : "MUTE";

  document.getElementById("vol-mic").value = mixer.mic_volume_pct;
  document.getElementById("val-mic").textContent = `${mixer.mic_volume_pct}%`;
  const btnMic = document.getElementById("btn-mute-mic");
  btnMic.classList.toggle("is-muted", mixer.mic_muted);
  btnMic.textContent = mixer.mic_muted ? "MUTED" : "MUTE";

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

function activateDock(dockId) {
  document.querySelectorAll(".bb-dock-tab").forEach((b) => b.classList.toggle("active", b.dataset.dock === dockId));
  document.querySelectorAll(".bb-dock-panel").forEach((p) => p.classList.toggle("active", p.id === `dock-${dockId}`));
  if (dockId === "eq-studio") drawHardwareEqCurves();
}

function openEqInDock(eqHex) {
  state.selectedEqHex = eqHex;
  activateDock("eq-studio");
  if (state.hw && state.hw.eqs) {
    renderHardwareEqSelector(state.hw.eqs);
    renderHardwareEqControls();
    drawHardwareEqCurves();
  }
  document.getElementById("console-dock").scrollIntoView({ behavior: "smooth", block: "start" });
}

/* ==================== EVENT BINDINGS ==================== */

function bindEvents() {
  document.getElementById("btn-theme-toggle").addEventListener("click", () => {
    applyTheme(document.documentElement.getAttribute("data-bb-theme") === "g100" ? "white" : "g100");
  });

  document.querySelectorAll(".bb-mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyUiMode(btn.dataset.mode));
  });

  document.querySelectorAll("#bus-view-switch .bb-bus-filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyBusView(btn.dataset.busView));
  });

  document.getElementById("clip-badge").addEventListener("click", () => {
    state.clipLatched = false;
    document.getElementById("clip-badge").classList.remove("hot");
  });

  // Output Limiter (0x98) toggle
  document.getElementById("btn-out-limiter-toggle").addEventListener("click", async () => {
    const drc = (state.hw?.drcs || []).find((d) => d.cmd === 0x98);
    if (!drc) return;
    const res = await apiPost("/api/hw-dsp/param", { cmd: 0x98, param_index: 0, value: drc.enabled ? 0 : 1 });
    if (res.ok && res.drc) {
      const idx = state.hw.drcs.findIndex((x) => x.cmd === 0x98);
      if (idx >= 0) state.hw.drcs[idx] = res.drc;
      if (res.chip) updateDspUtilizationMeter(res.chip);
      renderLimiterStrip();
      showToast(`Output Limiter (0x98): ${res.drc.enabled ? "ON" : "OFF"}`);
    }
  });

  // Input Limiter (0x99 Mic / 0x9A Rec) target tabs & toggle
  document.querySelectorAll("#in-limiter-target-tabs .bb-seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.selectedInputLimiterCmd = parseInt(btn.dataset.drc, 16);
      renderLimiterStrip();
    });
  });

  document.getElementById("btn-in-limiter-toggle").addEventListener("click", async () => {
    const drc = (state.hw?.drcs || []).find((d) => d.cmd === state.selectedInputLimiterCmd);
    if (!drc) return;
    const res = await apiPost("/api/hw-dsp/param", { cmd: drc.cmd, param_index: 0, value: drc.enabled ? 0 : 1 });
    if (res.ok && res.drc) {
      const idx = state.hw.drcs.findIndex((x) => x.cmd === drc.cmd);
      if (idx >= 0) state.hw.drcs[idx] = res.drc;
      if (res.chip) updateDspUtilizationMeter(res.chip);
      renderLimiterStrip();
      showToast(`${drc.name}: ${res.drc.enabled ? "ON" : "OFF"}`);
    }
  });

  // Profile Manager Drawer
  document.getElementById("btn-toggle-profile-mgr").addEventListener("click", () => {
    const d = document.getElementById("profile-mgr-drawer");
    d.style.display = d.style.display === "none" ? "block" : "none";
  });
  document.getElementById("btn-quick-backup").addEventListener("click", async () => {
    const res = await apiPost("/api/hw-dsp/backup", { name: "" });
    if (res.ok) {
      if (res.profiles_state) renderHardwareProfiles(res.profiles_state);
      showToast(`Verified backup saved: ${res.filename}`);
    }
  });
  document.getElementById("btn-hw-backup").addEventListener("click", async () => {
    const inp = document.getElementById("hw-backup-name");
    const res = await apiPost("/api/hw-dsp/backup", { name: inp.value.trim() });
    if (res.ok) {
      inp.value = "";
      if (res.profiles_state) renderHardwareProfiles(res.profiles_state);
      showToast(`Saved profile: ${res.filename}`);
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

  // EQ quick toggle & jumps
  document.getElementById("btn-toggle-music-eq").addEventListener("click", async () => {
    const eq = state.hw?.eqs?.["0x9B"];
    if (!eq) return;
    const res = await apiPost("/api/hw-dsp/eq", { cmd: 0x9B, enabled: !eq.enabled });
    if (res.ok && res.eq) {
      state.hw.eqs["0x9B"] = res.eq;
      if (res.chip) updateDspUtilizationMeter(res.chip);
      renderHardwareDSP(state.hw);
      showToast(`Music Out EQ: ${res.eq.enabled ? "ON" : "OFF"}`);
    }
  });
  document.getElementById("btn-open-music-eq").addEventListener("click", () => openEqInDock("0x9B"));
  document.querySelectorAll("[data-jump-eq]").forEach((btn) => {
    btn.addEventListener("click", () => openEqInDock(btn.dataset.jumpEq));
  });

  // Reverb tabs & bus mute toggles
  document.querySelectorAll("#reverb-mode-tabs .bb-seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => selectReverbMode(btn.dataset.reverb));
  });
  const bindRevBus = (elId, cmd, label) => {
    const el = document.getElementById(elId);
    if (!el) return;
    el.addEventListener("click", async () => {
      const g = ((state.hw && state.hw.gains) || []).find((x) => x.cmd === cmd);
      if (!g) return;
      const res = await apiPost("/api/hw-dsp/gain", { cmd, muted: !g.muted });
      if (res.ok && res.gain) {
        g.muted = res.gain.muted;
        const fxByCmd = Object.fromEntries((state.hw.effects || []).map((e) => [e.cmd, e]));
        renderReverbDeck(fxByCmd);
        showToast(`${label}: ${g.muted ? "MUTED" : "ON"}`);
      }
    });
  };
  bindRevBus("btn-rev-mon-bus", 0xA4, "Headphone Monitor Reverb Bus (0xA4)");
  bindRevBus("btn-rev-usb-bus", 0xA7, "USB Mic Capture Effect Bus (0xA7)");

  // Dock tabs
  document.querySelectorAll(".bb-dock-tab").forEach((tab) => {
    tab.addEventListener("click", () => activateDock(tab.dataset.dock));
  });

  // Hover-to-Focus Physical Knob controls
  document.getElementById("btn-hover-knob-toggle").addEventListener("click", async () => {
    const next = !state.hoverKnobEnabled;
    state.hoverKnobEnabled = next;
    if (!next) {
      state.focusedMetric = null;
      state.pinnedMetric = null;
      clearFocusClasses();
    }
    updateKnobFocusUI();
    const res = await apiPost("/api/knob-focus", { enabled: next, target: next ? (state.pinnedMetric || state.focusedMetric) : null });
    if (res.ok && res.keymap) renderKeymap(res.keymap);
    showToast(`Hover Knob Control: ${next ? "ON" : "OFF"}`);
  });

  document.getElementById("btn-unpin-knob").addEventListener("click", () => {
    setPinnedMetric(null, null);
  });

  document.getElementById("chk-alsa-wheel").addEventListener("change", async (e) => {
    const checked = e.target.checked;
    state.alsaWheelCapture = checked;
    const res = await apiPost("/api/knob-focus", { alsa_wheel: checked });
    if (res.ok && res.keymap) renderKeymap(res.keymap);
    showToast(`ALSA Wheel Capture: ${checked ? "ON" : "OFF"}`);
  });

  // Keyboard P to pin/unpin hovered metric, Esc to unpin
  document.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
    if (e.key === "Escape" && state.pinnedMetric) {
      setPinnedMetric(null, null);
    } else if ((e.key === "p" || e.key === "P") && state.hoverKnobEnabled) {
      if (state.pinnedMetric && (!state.hoveredMeta || state.hoveredMeta.key === state.pinnedMetric.key)) {
        setPinnedMetric(null, null);
      } else if (state.hoveredMeta) {
        const entry = liveControlRegistry.get(state.hoveredMeta.key);
        setPinnedMetric(state.hoveredMeta, entry ? entry.el : null);
      }
    }
  });

  // Bind hover-focus to EQ Pre-Gain & Vertical Mic Gain
  const preBox = document.querySelector(".bb-pregain-inline");
  if (preBox) {
    bindHoverFocus(
      preBox,
      {
        key: "hw_eq_pregain",
        kind: "hw_eq_pregain",
        bus: "output",
        cmd: 0x9B,
        label: "EQ Pre-Gain",
        value: 0,
        min: -18,
        max: 12,
        step: 0.5,
        unit: "dB",
      },
      (val) => {
        const eq = state.hw?.eqs?.[state.selectedEqHex];
        if (eq) eq.pregain_db = Number(val);
        document.getElementById("hw-eq-pregain").value = Number(val);
        document.getElementById("val-hw-eq-pregain").textContent = `${Number(val).toFixed(2)} dB`;
        drawHardwareEqCurves();
      }
    );
    preBox.addEventListener("pointerenter", () => {
      const eq = state.hw?.eqs?.[state.selectedEqHex];
      const entry = liveControlRegistry.get("hw_eq_pregain");
      if (eq && entry) {
        entry.meta.cmd = eq.cmd;
        entry.meta.bus = eq.cmd === 0x9B ? "output" : "input";
        entry.meta.value = Number(eq.pregain_db || 0);
        entry.meta.label = `${eq.name} Pre-Gain`;
      }
    });
  }

  const micStrip = document.getElementById("vol-mic")?.closest(".bb-vfader-strip");
  if (micStrip) {
    bindHoverFocus(
      micStrip,
      {
        key: "alsa_mic",
        kind: "alsa_mic",
        bus: "input",
        label: "Mic Input Gain",
        value: 100,
        min: 0,
        max: 100,
        step: 2,
        unit: "%",
      },
      (val) => {
        const pct = Math.round(Number(val));
        document.getElementById("vol-mic").value = pct;
        document.getElementById("val-mic").textContent = `${pct}%`;
      }
    );
  }

  // Key Remapper global controls
  document.getElementById("btn-km-enable").addEventListener("click", async () => {
    const next = !(state.keymap && state.keymap.enabled);
    const res = await apiPost("/api/keymap", { enabled: next });
    if (res.ok && res.keymap) {
      renderKeymap(res.keymap);
      showToast(`Hardware Key Remapper: ${next ? "ON" : "OFF"}`);
    }
  });
  document.getElementById("btn-km-reset").addEventListener("click", async () => {
    const res = await apiPost("/api/keymap/reset", {});
    if (res.ok && res.keymap) {
      renderKeymap(res.keymap);
      showToast("All hardware keys reset to Default OS Pass-through");
    }
  });

  // Live Auto-Persist controls
  document.getElementById("btn-auto-persist").addEventListener("click", async () => {
    const cur = document.getElementById("btn-auto-persist").getAttribute("aria-pressed") === "true";
    const res = await apiPost("/api/hw-dsp/auto-persist", { enabled: !cur });
    if (res.ok && res.live_persist) {
      updateLivePersistUI(res.live_persist);
      showToast(`Live Auto-Save: ${!cur ? "ON" : "OFF"}`);
    }
  });
  document.getElementById("btn-save-live-now").addEventListener("click", async () => {
    const res = await apiPost("/api/hw-dsp/auto-persist", { save_now: true });
    if (res.live_persist) updateLivePersistUI(res.live_persist);
    if (res.profiles_state) renderHardwareProfiles(res.profiles_state);
    showToast(res.ok ? "Saved live chip state as auto-boot" : "Failed to save live state");
  });

  // EQ Studio apply + live pregain + live enable
  document.getElementById("hw-eq-enable").addEventListener("change", () => scheduleHardwareEqApply());
  document.getElementById("hw-eq-pregain").addEventListener("input", (e) => {
    document.getElementById("val-hw-eq-pregain").textContent = `${parseFloat(e.target.value).toFixed(2)} dB`;
    const eq = state.hw?.eqs?.[state.selectedEqHex];
    if (eq) {
      eq.pregain_db = parseFloat(e.target.value);
      drawHardwareEqCurves();
      scheduleHardwareEqApply();
    }
  });
  document.getElementById("btn-hw-eq-apply").addEventListener("click", () => applyCurrentHardwareEq(false));

  // Vertical ALSA faders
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
    if (res.offload) updateOffloadUI(res.offload);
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
  buildMeterSegments();
  initTooltipEngine();
  applyTheme(localStorage.getItem("bb_gs3_theme") || "g100");
  applyUiMode(localStorage.getItem("bb_gs3_ui_mode") || "simple");
  applyBusView(localStorage.getItem("bb_gs3_bus_view") || "all");
  bindEvents();

  const res = await fetch("/api/state");
  const data = await res.json();
  updateDeviceUI(data.device, data.hid);
  updateStreamUI(data.stream);
  updateMixerUI(data.mixer);
  renderHardwareDSP(data.hw_dsp);
  renderHardwareProfiles(data.hw_profiles);
  updateLivePersistUI(data.live_persist);
  renderKeymap(data.keymap);
  updateDspUI(data.dsp);
  updateOffloadUI(data.offload);
  updateMeters(data.levels);

  const es = new EventSource("/api/events");
  es.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.levels) updateMeters(msg.levels);
    if (msg.stream) updateStreamUI(msg.stream);
    if (msg.mixer) updateMixerUI(msg.mixer);
    if (msg.hid_events && msg.hid_events.length) renderHidEvents(msg.hid_events);
    if (msg.last_key) highlightPressedKey(msg.last_key);
    if (msg.knob_update) handleKnobUpdate(msg.knob_update);
    if (msg.live_persist) updateLivePersistUI(msg.live_persist);
    if (msg.hw_telemetry && msg.hw_telemetry.available) updateDspUtilizationMeter(msg.hw_telemetry.chip);
    if (msg.offload) updateOffloadUI(msg.offload);
    if (msg.tone) {
      document.getElementById("tone-status").textContent = msg.tone.running ? `PLAYING ${msg.tone.mode}` : "READY";
    }
  };
}

init();
