"""Real-time PipeWire 32-bit float DSP engine for the GS3 USB DAC.

Provides capabilities far beyond the stock SSS1629A5 hardware:
- 10-band stereo parametric/graphic EQ (32 Hz - 16 kHz, +/-12 dB)
- Master preamp (-18 dB to +12 dB) with auto-headroom option
- Stereo soundstage matrix: Mono (0%), Headphone Crossfeed (55-80%), Normal Stereo (100%),
  Mid/Side Soundstage Widener (101-160%), L/R Balance, and Channel Swap
- Live zero-dropout parameter updates via `pw-cli set-param`
- Instant hardware bypass switching
"""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .hardware import DEFAULT_SINK_NAME, get_pipewire_gs3_nodes

EQ_BANDS: list[dict[str, Any]] = [
    {"index": 0, "freq": 32.0, "label": "32 Hz", "type": "bq_lowshelf", "q": 0.71},
    {"index": 1, "freq": 64.0, "label": "64 Hz", "type": "bq_peaking", "q": 1.41},
    {"index": 2, "freq": 125.0, "label": "125 Hz", "type": "bq_peaking", "q": 1.41},
    {"index": 3, "freq": 250.0, "label": "250 Hz", "type": "bq_peaking", "q": 1.41},
    {"index": 4, "freq": 500.0, "label": "500 Hz", "type": "bq_peaking", "q": 1.41},
    {"index": 5, "freq": 1000.0, "label": "1 kHz", "type": "bq_peaking", "q": 1.41},
    {"index": 6, "freq": 2000.0, "label": "2 kHz", "type": "bq_peaking", "q": 1.41},
    {"index": 7, "freq": 4000.0, "label": "4 kHz", "type": "bq_peaking", "q": 1.41},
    {"index": 8, "freq": 8000.0, "label": "8 kHz", "type": "bq_peaking", "q": 1.41},
    {"index": 9, "freq": 16000.0, "label": "16 kHz", "type": "bq_highshelf", "q": 0.71},
]

BUILTIN_PRESETS: dict[str, dict[str, Any]] = {
    "Flat": {
        "gains": [0.0] * 10,
        "preamp_db": 0.0,
        "width_pct": 100,
        "balance": 0.0,
        "swap_lr": False,
        "description": "Transparent reference response",
    },
    "Bass Boost": {
        "gains": [5.5, 4.5, 2.5, 0.5, 0.0, 0.0, 0.5, 1.0, 1.0, 0.5],
        "preamp_db": -3.5,
        "width_pct": 105,
        "balance": 0.0,
        "swap_lr": False,
        "description": "Deep sub-bass & punchy mid-bass without muddiness",
    },
    "Gaming / FPS": {
        "gains": [-2.0, -1.0, 0.0, 1.5, 2.0, 3.0, 4.5, 5.0, 3.0, 1.0],
        "preamp_db": -3.0,
        "width_pct": 135,
        "balance": 0.0,
        "swap_lr": False,
        "description": "Enhanced footsteps, positional cues & wide soundstage",
    },
    "Vocal Clarity": {
        "gains": [-1.5, -1.0, -0.5, 0.5, 2.0, 3.5, 3.5, 2.0, 1.0, 0.5],
        "preamp_db": -2.0,
        "width_pct": 95,
        "balance": 0.0,
        "swap_lr": False,
        "description": "Crisp dialogue, podcasts, and acoustic vocals",
    },
    "Warm Audiophile": {
        "gains": [2.0, 2.5, 1.5, 1.0, 0.0, -0.5, 0.0, 1.0, 1.5, 2.0],
        "preamp_db": -1.5,
        "width_pct": 78,
        "balance": 0.0,
        "swap_lr": False,
        "description": "Gentle headphone crossfeed with lush, fatigue-free warmth",
    },
    "Cinema Wide": {
        "gains": [4.0, 3.5, 1.5, 0.0, -1.0, 1.0, 2.5, 2.5, 3.0, 2.5],
        "preamp_db": -3.0,
        "width_pct": 145,
        "balance": 0.0,
        "swap_lr": False,
        "description": "Expansive theatrical soundstage and cinematic rumble",
    },
    "Studio Crossfeed": {
        "gains": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        "preamp_db": 0.0,
        "width_pct": 70,
        "balance": 0.0,
        "swap_lr": False,
        "description": "Natural speaker-like crossfeed for long headphone sessions",
    },
}


class PipeWireDSPEngine:
    """Manages a dedicated PipeWire filter-chain process targeting the GS3 DAC."""

    def __init__(self, presets_file: Path, target_sink: str = DEFAULT_SINK_NAME) -> None:
        self.presets_file = presets_file
        self.target_sink = target_sink
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._conf_path: Path | None = None

        self.enabled: bool = False
        self.running: bool = False
        self.node_id: int | None = None
        self.last_error: str = ""

        # Current DSP state
        self.gains: list[float] = [0.0] * 10
        self.preamp_db: float = 0.0
        self.auto_headroom: bool = True
        self.width_pct: int = 100  # 0=Mono, 70=Crossfeed, 100=Stereo, 160=Wide
        self.balance: float = 0.0  # -1.0 (Full Left) .. +1.0 (Full Right)
        self.swap_lr: bool = False
        self.active_preset: str = "Flat"
        self.custom_presets: dict[str, dict[str, Any]] = self._load_custom_presets()

    def _load_custom_presets(self) -> dict[str, dict[str, Any]]:
        if self.presets_file.exists():
            try:
                data = json.loads(self.presets_file.read_text())
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def _save_custom_presets(self) -> None:
        try:
            self.presets_file.write_text(json.dumps(self.custom_presets, indent=2))
        except OSError:
            pass

    def get_all_presets(self) -> dict[str, dict[str, Any]]:
        merged = dict(BUILTIN_PRESETS)
        merged.update(self.custom_presets)
        return merged

    def _compute_matrix_gains(self) -> tuple[float, float, float, float]:
        """Compute 2x2 stereo mixer matrix (g_LL, g_RL, g_LR, g_RR) including preamp, width, balance, swap."""
        effective_preamp = self.preamp_db
        if self.auto_headroom:
            max_boost = max(0.0, max(self.gains))
            if max_boost > 0.0 and effective_preamp > -max_boost:
                effective_preamp = min(effective_preamp, -max_boost * 0.75)

        linear_pre = 10.0 ** (effective_preamp / 20.0)

        # Mid/Side width matrix: w=0 -> mono, w=1 -> stereo, w>1 -> wider
        w = max(0.0, min(1.6, self.width_pct / 100.0))
        same = 0.5 * (1.0 + w)
        cross = 0.5 * (1.0 - w)
        # Normalize slightly when widening to prevent clipping
        if w > 1.0:
            norm = 1.0 / (abs(same) + abs(cross))
            same *= norm
            cross *= norm

        # Balance attenuation (-1.0..+1.0)
        bal = max(-1.0, min(1.0, self.balance))
        bal_l = 1.0 if bal <= 0.0 else (1.0 - bal)
        bal_r = 1.0 if bal >= 0.0 else (1.0 + bal)

        g_ll = same * bal_l * linear_pre
        g_rl = cross * bal_l * linear_pre
        g_lr = cross * bal_r * linear_pre
        g_rr = same * bal_r * linear_pre

        if self.swap_lr:
            return round(g_rl, 5), round(g_ll, 5), round(g_rr, 5), round(g_lr, 5)
        return round(g_ll, 5), round(g_rl, 5), round(g_lr, 5), round(g_rr, 5)

    def _generate_config(self) -> str:
        g_ll, g_rl, g_lr, g_rr = self._compute_matrix_gains()
        nodes = [
            """                    {
                        type = builtin
                        name = in_L
                        label = copy
                    }""",
            """                    {
                        type = builtin
                        name = in_R
                        label = copy
                    }""",
            f"""                    {{
                        type = builtin
                        name = mix_L
                        label = mixer
                        control = {{ "Gain 1" = {g_ll} "Gain 2" = {g_rl} }}
                    }}""",
            f"""                    {{
                        type = builtin
                        name = mix_R
                        label = mixer
                        control = {{ "Gain 1" = {g_lr} "Gain 2" = {g_rr} }}
                    }}""",
        ]

        for b in EQ_BANDS:
            idx = b["index"]
            gain = round(self.gains[idx], 2)
            for ch in ("l", "r"):
                nodes.append(
                    f"""                    {{
                        type = builtin
                        name = eq_{ch}_{idx}
                        label = {b["type"]}
                        control = {{ "Freq" = {b["freq"]} "Q" = {b["q"]} "Gain" = {gain} }}
                    }}"""
                )

        links = [
            '{ output = "in_L:Out" input = "mix_L:In 1" }',
            '{ output = "in_R:Out" input = "mix_L:In 2" }',
            '{ output = "in_L:Out" input = "mix_R:In 1" }',
            '{ output = "in_R:Out" input = "mix_R:In 2" }',
            '{ output = "mix_L:Out" input = "eq_l_0:In" }',
            '{ output = "mix_R:Out" input = "eq_r_0:In" }',
        ]
        for idx in range(len(EQ_BANDS) - 1):
            links.append(f'{{ output = "eq_l_{idx}:Out" input = "eq_l_{idx + 1}:In" }}')
            links.append(f'{{ output = "eq_r_{idx}:Out" input = "eq_r_{idx + 1}:In" }}')

        nodes_str = "\n".join(nodes)
        links_str = "\n                    ".join(links)

        return f"""context.properties = {{
    log.level = 1
}}

context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}

context.modules = [
    {{ name = libpipewire-module-rt
        flags = [ ifexists nofail ]
    }}
    {{ name = libpipewire-module-protocol-native }}
    {{ name = libpipewire-module-client-node }}
    {{ name = libpipewire-module-adapter }}
    {{ name = libpipewire-module-filter-chain
        args = {{
            node.description = "GS3 DAC Studio DSP"
            media.name       = "GS3 DAC Studio DSP"
            filter.graph = {{
                nodes = [
{nodes_str}
                ]
                links = [
                    {links_str}
                ]
                inputs  = [ "in_L:In" "in_R:In" ]
                outputs = [ "eq_l_9:Out" "eq_r_9:Out" ]
            }}
            audio.channels = 2
            audio.position = [ FL FR ]
            capture.props = {{
                node.name      = "gs3_dac_dsp_input"
                media.class    = Audio/Sink
                audio.rate     = 48000
                audio.channels = 2
                audio.position = [ FL FR ]
            }}
            playback.props = {{
                node.name      = "gs3_dac_dsp_output"
                node.passive   = true
                target.object  = "{self.target_sink}"
                audio.rate     = 48000
                audio.channels = 2
                audio.position = [ FL FR ]
            }}
        }}
    }}
]
"""

    def start(self, set_as_default: bool = True) -> dict[str, Any]:
        with self._lock:
            if self._proc and self._proc.poll() is None and self.node_id is not None:
                if set_as_default:
                    self._set_default_sink(self.node_id)
                self.enabled = True
                return {"ok": True, "node_id": self.node_id}

            # Refresh target sink name
            pw = get_pipewire_gs3_nodes()
            if pw["sink_name"]:
                self.target_sink = pw["sink_name"]

            # Clean up any old temp file
            if self._conf_path and self._conf_path.exists():
                try:
                    self._conf_path.unlink()
                except OSError:
                    pass

            tmp = tempfile.NamedTemporaryFile(
                mode="w",
                prefix="gs3_dac_dsp_",
                suffix=".conf",
                delete=False,
            )
            tmp.write(self._generate_config())
            tmp.close()
            self._conf_path = Path(tmp.name)

            try:
                self._proc = subprocess.Popen(
                    ["pipewire", "-c", str(self._conf_path)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
            except Exception as exc:
                self.last_error = str(exc)
                self.running = False
                return {"ok": False, "error": self.last_error}

            # Wait up to 3 seconds for PipeWire node to register
            node_id = None
            for _ in range(30):
                if self._proc.poll() is not None:
                    err = ""
                    if self._proc.stderr:
                        err = self._proc.stderr.read().decode(errors="ignore")
                    self.last_error = f"PipeWire filter-chain exited early: {err.strip()}"
                    self.running = False
                    return {"ok": False, "error": self.last_error}
                pw_now = get_pipewire_gs3_nodes()
                if pw_now["dsp_sink_id"] is not None:
                    node_id = pw_now["dsp_sink_id"]
                    break
                time.sleep(0.1)

            if node_id is None:
                self.last_error = "Timed out waiting for gs3_dac_dsp_input node in PipeWire"
                self.stop_unlocked()
                return {"ok": False, "error": self.last_error}

            self.node_id = node_id
            self.running = True
            self.last_error = ""
            if set_as_default:
                self._set_default_sink(node_id)
                self.enabled = True
            return {"ok": True, "node_id": node_id}

    def stop_unlocked(self) -> None:
        if self._proc:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        if self._conf_path and self._conf_path.exists():
            try:
                self._conf_path.unlink()
            except OSError:
                pass
            self._conf_path = None
        self.running = False
        self.enabled = False
        self.node_id = None

    def stop(self) -> None:
        with self._lock:
            pw = get_pipewire_gs3_nodes()
            if pw["sink_id"] is not None:
                self._set_default_sink(pw["sink_id"])
            self.stop_unlocked()

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        if enabled:
            return self.start(set_as_default=True)
        with self._lock:
            pw = get_pipewire_gs3_nodes()
            if pw["sink_id"] is not None:
                self._set_default_sink(pw["sink_id"])
            self.enabled = False
            return {"ok": True, "enabled": False}

    def _set_default_sink(self, sink_id: int) -> None:
        subprocess.run(
            ["wpctl", "set-default", str(sink_id)],
            capture_output=True,
            timeout=2.0,
            check=False,
        )

    def apply_params(self) -> dict[str, Any]:
        """Push current EQ + spatial matrix parameters live to PipeWire with zero dropout."""
        with self._lock:
            if not self.running or self.node_id is None:
                return {"ok": True, "live": False}

            g_ll, g_rl, g_lr, g_rr = self._compute_matrix_gains()
            params: list[str] = [
                f'"mix_L:Gain 1" {g_ll}',
                f'"mix_L:Gain 2" {g_rl}',
                f'"mix_R:Gain 1" {g_lr}',
                f'"mix_R:Gain 2" {g_rr}',
            ]
            for idx, gain in enumerate(self.gains):
                g = round(max(-12.0, min(12.0, float(gain))), 2)
                params.append(f'"eq_l_{idx}:Gain" {g}')
                params.append(f'"eq_r_{idx}:Gain" {g}')

            payload = "{ params = [ " + " ".join(params) + " ] }"
            res = subprocess.run(
                ["pw-cli", "s", str(self.node_id), "Props", payload],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if res.returncode != 0:
                self.last_error = res.stderr.strip() or res.stdout.strip()
                return {"ok": False, "error": self.last_error}
            return {"ok": True, "live": True}

    def update(self, data: dict[str, Any]) -> dict[str, Any]:
        if "gains" in data and isinstance(data["gains"], list) and len(data["gains"]) == 10:
            self.gains = [round(max(-12.0, min(12.0, float(v))), 2) for v in data["gains"]]
            self.active_preset = data.get("preset", "Custom")
        if "preamp_db" in data:
            self.preamp_db = round(max(-18.0, min(12.0, float(data["preamp_db"]))), 2)
        if "auto_headroom" in data:
            self.auto_headroom = bool(data["auto_headroom"])
        if "width_pct" in data:
            self.width_pct = max(0, min(160, int(data["width_pct"])))
        if "balance" in data:
            self.balance = round(max(-1.0, min(1.0, float(data["balance"]))), 2)
        if "swap_lr" in data:
            self.swap_lr = bool(data["swap_lr"])
        return self.apply_params()

    def apply_preset(self, name: str) -> dict[str, Any]:
        presets = self.get_all_presets()
        if name not in presets:
            return {"ok": False, "error": f"Unknown preset: {name}"}
        p = presets[name]
        self.gains = [float(v) for v in p["gains"]]
        self.preamp_db = float(p.get("preamp_db", 0.0))
        self.width_pct = int(p.get("width_pct", 100))
        self.balance = float(p.get("balance", 0.0))
        self.swap_lr = bool(p.get("swap_lr", False))
        self.active_preset = name
        return self.apply_params()

    def save_custom_preset(self, name: str) -> dict[str, Any]:
        clean = name.strip()[:40]
        if not clean:
            return {"ok": False, "error": "Preset name cannot be empty"}
        self.custom_presets[clean] = {
            "gains": list(self.gains),
            "preamp_db": self.preamp_db,
            "width_pct": self.width_pct,
            "balance": self.balance,
            "swap_lr": self.swap_lr,
            "description": "Custom user preset",
        }
        self.active_preset = clean
        self._save_custom_presets()
        return {"ok": True, "name": clean}

    def get_state(self) -> dict[str, Any]:
        g_ll, g_rl, g_lr, g_rr = self._compute_matrix_gains()
        return {
            "enabled": self.enabled,
            "running": self.running,
            "node_id": self.node_id,
            "target_sink": self.target_sink,
            "bands": EQ_BANDS,
            "gains": self.gains,
            "preamp_db": self.preamp_db,
            "auto_headroom": self.auto_headroom,
            "width_pct": self.width_pct,
            "balance": self.balance,
            "swap_lr": self.swap_lr,
            "matrix": {"LL": g_ll, "RL": g_rl, "LR": g_lr, "RR": g_rr},
            "active_preset": self.active_preset,
            "presets": list(self.get_all_presets().keys()),
            "preset_details": self.get_all_presets(),
            "last_error": self.last_error,
        }
