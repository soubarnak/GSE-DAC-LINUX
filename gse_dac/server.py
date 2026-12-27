"""Zero-dependency HTTP + SSE backend server for the GSE-DAC Control Dashboard."""

from __future__ import annotations

import dataclasses
import json
import mimetypes
import os
import signal
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .audio_tools import AudioLevelMeter, TestToneGenerator
from .dsp import PipeWireDSPEngine
from .hardware import (
    SystemOffloadMonitor,
    get_alsa_mixer_state,
    parse_stream0,
    probe_device,
    set_alsa_mic_mute,
    set_alsa_mic_volume,
    set_alsa_playback_mute,
    set_alsa_playback_volume,
    set_pipewire_sample_rate,
)
from .keymapper import HardwareKeyRemapper
from .mvsilicon import LIMITER_PRESETS, MVSiliconHardwareDSP

STATIC_DIR = Path(__file__).parent / "static"


class DashboardApp:
    """Holds live hardware, MVSILICON on-chip DSP, optional PipeWire DSP, metering, and HID monitor state."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.profiles_dir = base_dir / "profiles"
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self.device = probe_device()
        self.hw_dsp = MVSiliconHardwareDSP()
        self.offload_monitor = SystemOffloadMonitor()
        self._last_hw_state: dict[str, Any] = self.hw_dsp.get_full_state() if self.hw_dsp.available else {}
        self.dsp = PipeWireDSPEngine(
            presets_file=base_dir / "presets.json",
            target_sink=self.device.sink_name,
        )
        self.meter = AudioLevelMeter(target_node=self.device.sink_name)
        self.tones = TestToneGenerator(default_target=self.device.sink_name)
        self.keymapper = HardwareKeyRemapper(
            keymap_file=base_dir / "keymap.json",
            action_callback=self.execute_key_action,
            knob_callback=self.step_hovered_metric,
        )
        self._knob_lock = threading.Lock()
        self._knob_update_seq = 0
        self._last_knob_update: dict[str, Any] | None = None
        self._alsa_stop = threading.Event()
        self._alsa_thread: threading.Thread | None = None
        self.auto_persist: bool = True
        self._persist_lock = threading.Lock()
        self._persist_timer: threading.Timer | None = None
        self._persist_state: str = "idle"
        self._last_saved_at: str = ""
        self._persist_seq: int = 0
        self._limiter_cycle_idx = 0
        self._profile_cycle_idx = 0

        self.meter.start()
        if self.device.hid_input_readable:
            self.keymapper.start(self.device.hid_input_path)
        self._alsa_thread = threading.Thread(target=self._alsa_wheel_loop, daemon=True)
        self._alsa_thread.start()

    def _publish_knob_update(self, update: dict[str, Any]) -> None:
        with self._knob_lock:
            self._knob_update_seq += 1
            update["seq"] = self._knob_update_seq
            self._last_knob_update = update

    def _alsa_wheel_loop(self) -> None:
        """Optional fallback: detect GS3 hardware wheel steps via ALSA playback volume changes."""
        last_pct: int | None = None
        while not self._alsa_stop.is_set():
            enabled, capture, target = self.keymapper.get_hover_state()
            if (
                not enabled
                or not capture
                or not target
                or target.get("kind") == "alsa_playback"
                or self.device.card_index is None
            ):
                last_pct = None
                time.sleep(0.18)
                continue
            mixer = get_alsa_mixer_state(self.device.card_index)
            cur = int(mixer.get("playback_volume_pct", 0))
            if last_pct is None:
                last_pct = cur
            elif cur != last_pct:
                direction = 1 if cur > last_pct else -1
                set_alsa_playback_volume(self.device.card_index, last_pct)
                self.step_hovered_metric(target, direction)
            time.sleep(0.08)

    def step_hovered_metric(self, target: dict[str, Any], direction: int) -> dict[str, Any]:
        """Adjust the currently hovered/pinned console metric by one granular step."""
        kind = str(target.get("kind", ""))
        key = str(target.get("key", ""))
        delta_sign = 1 if int(direction) >= 0 else -1
        step = float(target.get("step", 1) or 1)
        min_v = float(target.get("min", 0))
        max_v = float(target.get("max", 100))
        cur_v = float(target.get("value", min_v))
        new_v = max(min_v, min(max_v, cur_v + delta_sign * step))
        # Snap to step precision
        if step < 1:
            decimals = 2 if step <= 0.05 else 1
            new_v = round(round(new_v / step) * step, decimals)
        else:
            new_v = round(new_v)

        res: dict[str, Any] = {"ok": False, "error": f"Unsupported target kind: {kind}"}
        if kind == "hw_param":
            cmd = int(target.get("cmd", 0))
            pidx = int(target.get("param_index", 0))
            res = self.hw_dsp.set_effect_param(cmd, pidx, new_v)
            if res.get("ok"):
                # Read exact hardware-quantized value if available
                item = res.get("effect") or res.get("drc") or {}
                for p in item.get("params", []):
                    if p.get("index") == pidx:
                        new_v = float(p.get("value", new_v))
                        break
        elif kind == "hw_gain":
            cmd = int(target.get("cmd", 0xA1))
            res = self.hw_dsp.set_gain(cmd, gain_db=new_v)
            if res.get("ok") and res.get("gain"):
                new_v = float(res["gain"].get("gain_db", new_v))
        elif kind == "hw_eq_pregain":
            cmd = int(target.get("cmd", 0x9B))
            res = self.hw_dsp.set_eq(cmd, {"pregain_db": new_v})
            if res.get("ok") and res.get("eq"):
                new_v = float(res["eq"].get("pregain_db", new_v))
        elif kind == "hw_eq_band":
            cmd = int(target.get("cmd", 0x9B))
            bidx = int(target.get("band_index", 0))
            eq_hex = f"0x{cmd:X}"
            st = self._last_hw_state or self.hw_dsp.get_full_state()
            eq = (st.get("eqs") or {}).get(eq_hex)
            if eq and isinstance(eq.get("bands"), list) and bidx < len(eq["bands"]):
                band = dict(eq["bands"][bidx])
                band["gain_db"] = new_v
                band["enabled"] = True
                res = self.hw_dsp.set_eq(cmd, {"bands": [band]})
                if res.get("ok") and res.get("eq"):
                    for b in res["eq"].get("bands", []):
                        if b.get("index") == bidx:
                            new_v = float(b.get("gain_db", new_v))
                            break
            else:
                res = {"ok": False, "error": f"EQ band {eq_hex}[{bidx}] not found"}
        elif kind == "alsa_mic":
            card = self.device.card_index
            if card is None:
                return {"ok": False, "error": "GS3 DAC not connected"}
            ok = set_alsa_mic_volume(card, int(round(new_v)))
            mixer = get_alsa_mixer_state(card)
            new_v = float(mixer.get("mic_volume_pct", new_v))
            res = {"ok": ok, "mixer": mixer}

        if res.get("ok"):
            self.keymapper.update_hover_target_value(key, new_v)
            if kind.startswith("hw_"):
                self._refresh_hw_cache()
                self.schedule_live_persist()
            offload = self.get_offload_metrics(res.get("chip"))
            res["offload"] = offload
            res["key"] = key
            res["value"] = new_v
            self._publish_knob_update(
                {
                    "key": key,
                    "kind": kind,
                    "label": target.get("label", key),
                    "value": new_v,
                    "unit": target.get("unit", ""),
                    "cmd": target.get("cmd"),
                    "param_index": target.get("param_index"),
                    "band_index": target.get("band_index"),
                    "chip": res.get("chip"),
                    "offload": offload,
                    "ts": time.strftime("%H:%M:%S"),
                }
            )
        return res

    def execute_key_action(self, action_id: str) -> dict[str, Any]:
        """Execute a remapped physical hardware key action on the BP1048B2 DSP or ALSA mixer."""
        # ALSA controls
        if action_id.startswith("alsa:"):
            card = self.device.card_index
            if card is None:
                return {"ok": False, "error": "GS3 DAC not connected"}
            mixer = get_alsa_mixer_state(card)
            if action_id == "alsa:toggle_mic_mute":
                set_alsa_mic_mute(card, not mixer["mic_muted"])
            elif action_id == "alsa:toggle_playback_mute":
                set_alsa_playback_mute(card, not mixer["playback_muted"])
            elif action_id == "alsa:vol_up":
                set_alsa_playback_volume(card, min(100, mixer["playback_volume_pct"] + 4))
            elif action_id == "alsa:vol_down":
                set_alsa_playback_volume(card, max(0, mixer["playback_volume_pct"] - 4))
            return {"ok": True, "action": action_id, "mixer": get_alsa_mixer_state(card)}

        # Profile actions
        if action_id.startswith("dsp:profile:"):
            fname = action_id.split("dsp:profile:", 1)[1]
            return self.flash_hw_profile(filename=fname)

        if action_id == "dsp:cycle_profile":
            order = [
                "custom_max_silicon_studio.json",
                "custom_expanded_studio_master.json",
                "custom_hall_reverb_vocal.json",
                "custom_gaming_3d_fps.json",
                "custom_audiophile_pure_flat.json",
                "factory_backup.json",
            ]
            available = [f for f in order if (self.profiles_dir / f).is_file()]
            if not available:
                return {"ok": False, "error": "No profiles available"}
            self._profile_cycle_idx = (self._profile_cycle_idx + 1) % len(available)
            return self.flash_hw_profile(filename=available[self._profile_cycle_idx])

        # Simple hardware DSP toggles
        toggle_map = {
            "dsp:toggle_echo": 0x89,
            "dsp:toggle_3d": 0x92,
            "dsp:toggle_vbass": 0x93,
            "dsp:toggle_exciter": 0x96,
            "dsp:toggle_mic_ns": 0x82,
            "dsp:toggle_howling": 0x84,
            "dsp:toggle_limiter": 0x98,
            "dsp:toggle_vocal_cut": 0x8F,
            "dsp:toggle_autotune": 0x86,
            "dsp:toggle_voice_changer": 0x87,
        }
        if action_id in toggle_map:
            cmd = toggle_map[action_id]
            st = self.hw_dsp.get_full_state()
            if not st.get("available"):
                return {"ok": False, "error": st.get("error", "DSP unavailable")}
            cur_on = False
            for item in st.get("effects", []) + st.get("drcs", []):
                if item["cmd"] == cmd:
                    cur_on = bool(item["enabled"])
                    break
            res = self.hw_dsp.set_effect_param(cmd, 0, 0 if cur_on else 1)
            res["hw_dsp"] = self.hw_dsp.get_full_state()
            return res

        if action_id == "dsp:toggle_music_eq":
            st = self.hw_dsp.get_full_state()
            cur = bool(st.get("eqs", {}).get("0x9B", {}).get("enabled", False))
            res = self.hw_dsp.set_eq(0x9B, {"enabled": not cur})
            res["hw_dsp"] = self.hw_dsp.get_full_state()
            return res

        if action_id == "dsp:toggle_reverb":
            st = self.hw_dsp.get_full_state()
            fx_map = {e["cmd"]: e["enabled"] for e in st.get("effects", [])}
            seq = ["off", "0x8A", "0x8B"]
            cur_idx = 0
            for i, mode_str in enumerate(seq):
                if mode_str != "off" and fx_map.get(int(mode_str, 16)):
                    cur_idx = i
                    break
            nxt = seq[(cur_idx + 1) % len(seq)]
            res = self.hw_dsp.set_reverb_mode(nxt)
            res["hw_dsp"] = self._refresh_hw_cache()
            res["offload"] = self.get_offload_metrics()
            res["action"] = action_id
            return res

        if action_id == "dsp:cycle_limiter":
            names = list(LIMITER_PRESETS.keys())
            self._limiter_cycle_idx = (self._limiter_cycle_idx + 1) % len(names)
            res = self.hw_dsp.apply_limiter_preset(0x98, names[self._limiter_cycle_idx])
            res["hw_dsp"] = self.hw_dsp.get_full_state()
            return res

        return {"ok": False, "error": f"Unhandled action: {action_id}"}

    def _get_autoboot_name(self) -> str | None:
        ab = self.profiles_dir / "autoboot.json"
        if not ab.is_file():
            return None
        try:
            return json.loads(ab.read_text()).get("profile")
        except Exception:
            return None

    def list_hw_profiles(self) -> dict[str, Any]:
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        autoboot = self._get_autoboot_name()
        items = []
        for p in sorted(self.profiles_dir.glob("*.json")):
            if p.name == "autoboot.json":
                continue
            try:
                meta = json.loads(p.read_text())
                items.append(
                    {
                        "filename": p.name,
                        "name": meta.get("name", p.stem),
                        "created_at": meta.get("created_at", ""),
                        "slot_count": meta.get("slot_count", 0),
                        "sha256": str(meta.get("sha256", ""))[:12],
                        "notes": meta.get("notes", ""),
                        "is_factory": p.name == "factory_backup.json",
                        "is_autoboot": p.name == autoboot,
                    }
                )
            except Exception:
                pass
        return {
            "ok": True,
            "has_factory_backup": (self.profiles_dir / "factory_backup.json").is_file(),
            "autoboot": autoboot,
            "profiles": items,
        }

    def save_hw_backup(self, name: str, notes: str = "") -> dict[str, Any]:
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        clean = "".join(c if c.isalnum() or c in "-_" else "_" for c in name.strip()).strip("_")[:48]
        if not clean:
            clean = f"backup_{time.strftime('%Y%m%d_%H%M%S')}"
        res = self.hw_dsp.dump_profile(name=clean, notes=notes)
        if not res.get("ok"):
            return res
        out_path = self.profiles_dir / f"{clean}.json"
        out_path.write_text(json.dumps(res["profile"], indent=2) + "\n")
        return {
            "ok": True,
            "filename": out_path.name,
            "profile": res["profile"],
            "profiles_state": self.list_hw_profiles(),
        }

    def flash_hw_profile(
        self,
        filename: str | None = None,
        profile_obj: dict[str, Any] | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        if profile_obj is None:
            if not filename:
                return {"ok": False, "error": "Provide a profile filename or JSON object"}
            safe = Path(filename).name
            p = self.profiles_dir / safe
            if not p.is_file():
                return {"ok": False, "error": f"Profile not found: {safe}"}
            try:
                profile_obj = json.loads(p.read_text())
            except Exception as exc:
                return {"ok": False, "error": f"Corrupt JSON: {exc}"}

        # Ensure factory_backup.json exists before first flash!
        factory_path = self.profiles_dir / "factory_backup.json"
        if not dry_run and not factory_path.is_file():
            bk = self.hw_dsp.dump_profile(name="factory_backup", notes="Automatic pre-flash safety backup")
            if bk.get("ok"):
                factory_path.write_text(json.dumps(bk["profile"], indent=2) + "\n")

        res = self.hw_dsp.flash_profile(profile_obj, dry_run=dry_run)
        if res.get("ok") and not dry_run:
            hw_state = self._refresh_hw_cache()
            res["hw_dsp"] = hw_state
            res["offload"] = self.get_offload_metrics()
            res["profiles_state"] = self.list_hw_profiles()
        return res

    def set_hw_autoboot(self, filename: str | None) -> dict[str, Any]:
        ab = self.profiles_dir / "autoboot.json"
        if not filename or filename.lower() in ("off", "none"):
            if ab.exists():
                ab.unlink()
            return {"ok": True, "autoboot": None, "profiles_state": self.list_hw_profiles()}
        safe = Path(filename).name
        p = self.profiles_dir / safe
        if not p.is_file():
            return {"ok": False, "error": f"Profile not found: {safe}"}
        try:
            prof = json.loads(p.read_text())
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        ok, msg, _ = self.hw_dsp.validate_profile(prof)
        if not ok:
            return {"ok": False, "error": msg}
        ab.write_text(json.dumps({"profile": safe}, indent=2) + "\n")
        return {"ok": True, "autoboot": safe, "profiles_state": self.list_hw_profiles()}

    def get_live_persist_state(self) -> dict[str, Any]:
        with self._persist_lock:
            return {
                "enabled": self.auto_persist,
                "state": self._persist_state,
                "last_saved_at": self._last_saved_at,
                "autoboot": self._get_autoboot_name(),
                "seq": self._persist_seq,
            }

    def schedule_live_persist(self) -> None:
        if not self.auto_persist or not self.hw_dsp.available:
            return
        with self._persist_lock:
            if self._persist_timer is not None:
                self._persist_timer.cancel()
            self._persist_state = "pending"
            self._persist_seq += 1
            self._persist_timer = threading.Timer(2.0, self._persist_live_session)
            self._persist_timer.daemon = True
            self._persist_timer.start()

    def _persist_live_session(self) -> dict[str, Any]:
        with self._persist_lock:
            self._persist_state = "saving"
            self._persist_seq += 1
        res = self.hw_dsp.dump_profile(name="live_session", notes="Auto-saved live console state")
        if res.get("ok"):
            try:
                self.profiles_dir.mkdir(parents=True, exist_ok=True)
                tmp_path = self.profiles_dir / "live_session.json.tmp"
                out_path = self.profiles_dir / "live_session.json"
                tmp_path.write_text(json.dumps(res["profile"], indent=2) + "\n")
                os.replace(tmp_path, out_path)
                ab_tmp = self.profiles_dir / "autoboot.json.tmp"
                ab_path = self.profiles_dir / "autoboot.json"
                ab_tmp.write_text(json.dumps({"profile": "live_session.json"}, indent=2) + "\n")
                os.replace(ab_tmp, ab_path)
                with self._persist_lock:
                    self._last_saved_at = time.strftime("%H:%M:%S")
                    self._persist_state = "saved"
                    self._persist_seq += 1
            except Exception:
                with self._persist_lock:
                    self._persist_state = "error"
                    self._persist_seq += 1
        else:
            with self._persist_lock:
                self._persist_state = "error"
                self._persist_seq += 1
        return {
            "ok": bool(res.get("ok")),
            "live_persist": self.get_live_persist_state(),
            "profiles_state": self.list_hw_profiles(),
        }

    def shutdown(self) -> None:
        with self._persist_lock:
            if self._persist_timer is not None:
                self._persist_timer.cancel()
                self._persist_timer = None
        self._alsa_stop.set()
        self.tones.stop()
        self.meter.stop()
        self.keymapper.stop()
        self.dsp.stop()

    def _refresh_hw_cache(self, hw_state: dict[str, Any] | None = None) -> dict[str, Any]:
        st = hw_state if hw_state is not None else self.hw_dsp.get_full_state()
        if st.get("available"):
            self._last_hw_state = st
        return st

    def get_offload_metrics(self, chip_override: dict[str, Any] | None = None) -> dict[str, Any]:
        cached = self._last_hw_state
        if chip_override and isinstance(cached, dict) and cached:
            cached = dict(cached)
            cached["chip"] = chip_override
        return self.offload_monitor.compute_offload(cached, self.dsp.enabled)

    def get_full_state(self) -> dict[str, Any]:
        self.device = probe_device()
        stream = parse_stream0(self.device.card_index)
        mixer = get_alsa_mixer_state(self.device.card_index)
        hw_state = self._refresh_hw_cache()
        return {
            "device": dataclasses.asdict(self.device),
            "stream": stream,
            "mixer": mixer,
            "hw_dsp": hw_state,
            "offload": self.get_offload_metrics(),
            "hw_profiles": self.list_hw_profiles(),
            "live_persist": self.get_live_persist_state(),
            "keymap": self.keymapper.get_state(),
            "dsp": self.dsp.get_state(),
            "levels": self.meter.get_levels(),
            "hid": {
                "active": self.keymapper.active,
                "device_path": self.keymapper.device_path,
                "error": self.keymapper.error,
                "events": self.keymapper.events[-15:],
            },
            "tone": {
                "running": self.tones.running,
                "mode": self.tones.current_mode,
            },
        }


def make_handler(app: DashboardApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_json(self, payload: Any, status: int = 200) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                return {}

        def _serve_static(self, rel_path: str) -> None:
            if rel_path in ("", "/"):
                rel_path = "index.html"
            rel_path = rel_path.lstrip("/")
            file_path = (STATIC_DIR / rel_path).resolve()
            if not str(file_path).startswith(str(STATIC_DIR.resolve())) or not file_path.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return
            mime, _ = mimetypes.guess_type(str(file_path))
            data = file_path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/state":
                self._send_json(app.get_full_state())
                return
            if path == "/api/hw-dsp/state":
                self._send_json(app.hw_dsp.get_full_state())
                return
            if path == "/api/hw-dsp/profiles":
                self._send_json(app.list_hw_profiles())
                return
            if path == "/api/keymap":
                self._send_json(app.keymapper.get_state())
                return
            if path.startswith("/api/hw-dsp/profiles/download/"):
                fname = Path(path.split("/api/hw-dsp/profiles/download/", 1)[1]).name
                fp = app.profiles_dir / fname
                if not fp.is_file() or fname == "autoboot.json":
                    self.send_error(HTTPStatus.NOT_FOUND, "Profile not found")
                    return
                data = fp.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/api/levels":
                self._send_json(app.meter.get_levels())
                return
            if path == "/api/events":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                tick = 0
                last_knob_seq = app._knob_update_seq
                last_persist_seq = app._persist_seq
                try:
                    while True:
                        payload: dict[str, Any] = {
                            "levels": app.meter.get_levels(),
                            "tone": {
                                "running": app.tones.running,
                                "mode": app.tones.current_mode,
                            },
                            "hid_events": app.keymapper.events[-10:],
                            "last_key": app.keymapper.last_key,
                        }
                        if app._knob_update_seq != last_knob_seq and app._last_knob_update:
                            last_knob_seq = app._knob_update_seq
                            payload["knob_update"] = app._last_knob_update
                        if app._persist_seq != last_persist_seq:
                            last_persist_seq = app._persist_seq
                            payload["live_persist"] = app.get_live_persist_state()
                        if tick % 12 == 0:
                            payload["stream"] = parse_stream0(app.device.card_index)
                            payload["mixer"] = get_alsa_mixer_state(app.device.card_index)
                        if tick % 10 == 0 and app.hw_dsp.available:
                            tel = app.hw_dsp.get_telemetry()
                            payload["hw_telemetry"] = tel
                            payload["offload"] = app.get_offload_metrics(
                                tel.get("chip") if tel.get("available") else None
                            )
                        msg = f"data: {json.dumps(payload)}\n\n".encode("utf-8")
                        self.wfile.write(msg)
                        self.wfile.flush()
                        tick += 1
                        time.sleep(0.08)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
            self._serve_static(path)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self._read_json()

            # --- ON-CHIP MVSILICON HARDWARE DSP ENDPOINTS ---
            if path == "/api/hw-dsp/param":
                cmd = int(body.get("cmd", 0))
                param_index = int(body.get("param_index", 0))
                value = float(body.get("value", 0))
                res = app.hw_dsp.set_effect_param(cmd, param_index, value)
                if res.get("ok"):
                    app._refresh_hw_cache()
                    app.schedule_live_persist()
                    res["offload"] = app.get_offload_metrics()
                self._send_json(res)
                return

            if path == "/api/hw-dsp/reverb-mode":
                mode = str(body.get("mode", "off"))
                res = app.hw_dsp.set_reverb_mode(mode)
                if res.get("ok"):
                    app.schedule_live_persist()
                res["hw_dsp"] = app._refresh_hw_cache()
                res["offload"] = app.get_offload_metrics()
                self._send_json(res)
                return

            if path == "/api/hw-dsp/limiter-preset":
                cmd = int(body.get("cmd", 0x98))
                name = str(body.get("name", ""))
                res = app.hw_dsp.apply_limiter_preset(cmd, name)
                if res.get("ok"):
                    app._refresh_hw_cache()
                    app.schedule_live_persist()
                    res["offload"] = app.get_offload_metrics()
                self._send_json(res)
                return

            if path == "/api/hw-dsp/noise-preset":
                cmd = int(body.get("cmd", 0x82))
                name = str(body.get("name", ""))
                res = app.hw_dsp.apply_noise_preset(cmd, name)
                if res.get("ok"):
                    app._refresh_hw_cache()
                    app.schedule_live_persist()
                    res["offload"] = app.get_offload_metrics()
                self._send_json(res)
                return

            if path == "/api/hw-dsp/eq":
                cmd = int(body.get("cmd", 0x9B))
                res = app.hw_dsp.set_eq(cmd, body)
                if res.get("ok"):
                    app._refresh_hw_cache()
                    app.schedule_live_persist()
                    res["offload"] = app.get_offload_metrics()
                self._send_json(res)
                return

            if path == "/api/hw-dsp/gain":
                cmd = int(body.get("cmd", 0xA1))
                gain_db = body.get("gain_db")
                muted = body.get("muted")
                res = app.hw_dsp.set_gain(
                    cmd,
                    gain_db=float(gain_db) if gain_db is not None else None,
                    muted=bool(muted) if muted is not None else None,
                )
                if res.get("ok"):
                    app.schedule_live_persist()
                self._send_json(res)
                return

            if path == "/api/hw-dsp/auto-persist":
                if "enabled" in body:
                    with app._persist_lock:
                        app.auto_persist = bool(body["enabled"])
                        app._persist_seq += 1
                if body.get("save_now"):
                    self._send_json(app._persist_live_session())
                    return
                self._send_json({"ok": True, "live_persist": app.get_live_persist_state()})
                return

            if path == "/api/hw-dsp/preset":
                name = str(body.get("name", ""))
                res = app.hw_dsp.apply_preset(name)
                if res.get("ok"):
                    res["hw_dsp"] = app.hw_dsp.get_full_state()
                self._send_json(res)
                return

            if path == "/api/hw-dsp/backup":
                name = str(body.get("name", ""))
                notes = str(body.get("notes", ""))
                self._send_json(app.save_hw_backup(name=name, notes=notes))
                return

            if path == "/api/hw-dsp/flash":
                filename = body.get("filename")
                profile_obj = body.get("profile")
                dry_run = bool(body.get("dry_run", False))
                self._send_json(app.flash_hw_profile(filename=filename, profile_obj=profile_obj, dry_run=dry_run))
                return

            if path == "/api/hw-dsp/autoboot":
                filename = body.get("filename")
                self._send_json(app.set_hw_autoboot(filename=filename))
                return

            if path == "/api/keymap":
                enabled = body.get("enabled")
                mappings = body.get("mappings")
                km = app.keymapper.update(
                    enabled=bool(enabled) if enabled is not None else None,
                    mappings=mappings if isinstance(mappings, dict) else None,
                )
                self._send_json({"ok": True, "keymap": km})
                return

            if path == "/api/keymap/reset":
                km = app.keymapper.reset_all()
                self._send_json({"ok": True, "keymap": km})
                return

            if path == "/api/keymap/test":
                action_id = str(body.get("action", "passthrough"))
                self._send_json(app.keymapper.trigger_action(action_id))
                return

            if path == "/api/knob-focus":
                kwargs: dict[str, Any] = {}
                if "target" in body:
                    kwargs["target"] = body.get("target")
                if "enabled" in body:
                    kwargs["enabled"] = bool(body.get("enabled"))
                if "alsa_wheel" in body:
                    kwargs["alsa_wheel"] = bool(body.get("alsa_wheel"))
                km = app.keymapper.set_hover_focus(**kwargs)
                self._send_json({"ok": True, "keymap": km})
                return

            if path == "/api/knob-focus/step":
                delta = int(body.get("delta", body.get("direction", 1)))
                target = body.get("target")
                if not isinstance(target, dict):
                    _, _, target = app.keymapper.get_hover_state()
                if not isinstance(target, dict):
                    self._send_json({"ok": False, "error": "No metric currently focused"}, 400)
                    return
                self._send_json(app.step_hovered_metric(target, delta))
                return

            # --- ALSA HARDWARE MIXER ---
            if path == "/api/mixer":
                card = app.device.card_index
                if card is None:
                    self._send_json({"ok": False, "error": "GS3 DAC not connected"}, 404)
                    return
                ok = True
                if "playback_volume_pct" in body:
                    ok = set_alsa_playback_volume(card, int(body["playback_volume_pct"])) and ok
                if "playback_muted" in body:
                    ok = set_alsa_playback_mute(card, bool(body["playback_muted"])) and ok
                if "mic_volume_pct" in body:
                    ok = set_alsa_mic_volume(card, int(body["mic_volume_pct"])) and ok
                if "mic_muted" in body:
                    ok = set_alsa_mic_mute(card, bool(body["mic_muted"])) and ok
                self._send_json({"ok": ok, "mixer": get_alsa_mixer_state(card)})
                return

            if path == "/api/sample-rate":
                rate = int(body.get("rate", 48000))
                ok, msg = set_pipewire_sample_rate(rate)
                self._send_json({"ok": ok, "message": msg})
                return

            # --- OPTIONAL HOST PIPEWIRE DSP ---
            if path == "/api/dsp/toggle":
                enabled = bool(body.get("enabled", True))
                res = app.dsp.set_enabled(enabled)
                res["dsp"] = app.dsp.get_state()
                res["offload"] = app.get_offload_metrics()
                self._send_json(res)
                return

            if path == "/api/dsp/update":
                res = app.dsp.update(body)
                res["dsp"] = app.dsp.get_state()
                self._send_json(res)
                return

            if path == "/api/dsp/preset":
                name = str(body.get("name", "Flat"))
                res = app.dsp.apply_preset(name)
                res["dsp"] = app.dsp.get_state()
                self._send_json(res)
                return

            if path == "/api/dsp/preset/save":
                name = str(body.get("name", ""))
                res = app.dsp.save_custom_preset(name)
                res["dsp"] = app.dsp.get_state()
                self._send_json(res)
                return

            # --- DIAGNOSTIC SIGNAL GENERATOR ---
            if path == "/api/test/play":
                res = app.tones.play(
                    mode=str(body.get("mode", "sine")),
                    freq=float(body.get("freq", 440.0)),
                    channel=str(body.get("channel", "both")),
                    duration=float(body.get("duration", 3.0)),
                    volume=float(body.get("volume", 0.25)),
                    target="gs3_dac_dsp_input" if app.dsp.enabled else app.device.sink_name,
                )
                self._send_json(res)
                return

            if path == "/api/test/stop":
                app.tones.stop()
                self._send_json({"ok": True})
                return

            self._send_json({"ok": False, "error": f"Unknown endpoint: {path}"}, 404)

    return Handler


def run_server(host: str = "127.0.0.1", port: int = 8765, base_dir: Path | None = None) -> None:
    root = base_dir or Path(__file__).resolve().parent.parent
    app = DashboardApp(root)
    server = ThreadingHTTPServer((host, port), make_handler(app))

    def _handle_sig(_signum: int, _frame: Any) -> None:
        print("\nShutting down GSE-DAC Dashboard...")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    print(f"GSE-DAC Control Dashboard running at http://{host}:{port}")
    if app.device.connected:
        chip_str = app.hw_dsp.chip_info.get("chip_family", "Unknown") if app.hw_dsp.available else "IF4 locked"
        print(
            f"  Detected: {app.device.product} ({app.device.usb_vid}:{app.device.usb_pid}) "
            f"on ALSA card {app.device.card_index} | On-Chip DSP: {chip_str}"
        )
    else:
        print("  Warning: GS3 DAC (8888:1234) not currently detected.")
    try:
        server.serve_forever()
    finally:
        app.shutdown()
        server.server_close()
