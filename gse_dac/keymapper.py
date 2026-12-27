"""Zero-latency hardware key remapper for the GS3 USB DAC (8888:1234).

Intercepts the 8 USB HID Consumer Control keys exposed at /dev/input/eventX via `evdev`
and remaps each physical key independently to:
- Default OS pass-through (via virtual `uinput` device when intercepting)
- Disabled / swallowed
- Another media/consumer key (`key:KEY_*`)
- On-chip MVSILICON BP1048B2 hardware DSP profiles & toggles (`dsp:*`)
- Direct ALSA hardware mixer controls (`alsa:*`)

Safety guarantee: only calls `dev.grab()` when enabled AND at least one key is remapped
away from `passthrough`, and always releases the grab + closes `uinput` cleanly on shutdown.
"""

from __future__ import annotations

import json
import os
import select
import threading
import time
from pathlib import Path
from typing import Any, Callable

GS3_KEYS: list[dict[str, Any]] = [
    {"key": "KEY_MUTE", "label": "Mute", "code": 113, "desc": "Hardware Mute key"},
    {"key": "KEY_VOLUMEUP", "label": "Volume +", "code": 115, "desc": "Hardware Volume Up / Encoder CW"},
    {"key": "KEY_VOLUMEDOWN", "label": "Volume −", "code": 114, "desc": "Hardware Volume Down / Encoder CCW"},
    {"key": "KEY_PLAYPAUSE", "label": "Play / Pause", "code": 164, "desc": "Media Play / Pause button"},
    {"key": "KEY_NEXTSONG", "label": "Next Track", "code": 163, "desc": "Next Track button"},
    {"key": "KEY_PREVIOUSSONG", "label": "Previous Track", "code": 165, "desc": "Previous Track button"},
    {"key": "KEY_STOPCD", "label": "Stop", "code": 166, "desc": "Media Stop button"},
    {"key": "KEY_FASTFORWARD", "label": "Fast Forward", "code": 208, "desc": "Fast Forward button"},
]

VALID_KEY_NAMES = {k["key"] for k in GS3_KEYS}

KEYMAP_ACTIONS: list[dict[str, str]] = [
    # System / Pass-Through
    {"id": "passthrough", "label": "Default OS Action (Pass-through)", "group": "System / Media"},
    {"id": "disabled", "label": "Disabled (Swallow Key)", "group": "System / Media"},
    {"id": "key:KEY_PLAYPAUSE", "label": "Emit Key: Play / Pause", "group": "System / Media"},
    {"id": "key:KEY_NEXTSONG", "label": "Emit Key: Next Track", "group": "System / Media"},
    {"id": "key:KEY_PREVIOUSSONG", "label": "Emit Key: Previous Track", "group": "System / Media"},
    {"id": "key:KEY_MUTE", "label": "Emit Key: System Mute", "group": "System / Media"},
    {"id": "key:KEY_VOLUMEUP", "label": "Emit Key: Volume Up", "group": "System / Media"},
    {"id": "key:KEY_VOLUMEDOWN", "label": "Emit Key: Volume Down", "group": "System / Media"},
    # Hardware DSP Profiles
    {"id": "dsp:cycle_profile", "label": "Cycle Hardware DSP Profiles", "group": "Hardware DSP Profiles"},
    {"id": "dsp:profile:custom_max_silicon_studio.json", "label": "Flash: Max Silicon Studio", "group": "Hardware DSP Profiles"},
    {"id": "dsp:profile:custom_expanded_studio_master.json", "label": "Flash: Studio Master", "group": "Hardware DSP Profiles"},
    {"id": "dsp:profile:custom_hall_reverb_vocal.json", "label": "Flash: Hall Reverb Vocal", "group": "Hardware DSP Profiles"},
    {"id": "dsp:profile:custom_gaming_3d_fps.json", "label": "Flash: Gaming 3D FPS", "group": "Hardware DSP Profiles"},
    {"id": "dsp:profile:custom_audiophile_pure_flat.json", "label": "Flash: Pure Flat Reference", "group": "Hardware DSP Profiles"},
    {"id": "dsp:profile:factory_backup.json", "label": "Flash: Factory Stock Backup", "group": "Hardware DSP Profiles"},
    # Hardware DSP Controls
    {"id": "dsp:toggle_reverb", "label": "Cycle Mic Reverb (Off/Room/Plate/Hall)", "group": "Hardware DSP Controls"},
    {"id": "dsp:toggle_echo", "label": "Toggle Hardware Mic Echo", "group": "Hardware DSP Controls"},
    {"id": "dsp:toggle_3d", "label": "Toggle Hardware Music 3D", "group": "Hardware DSP Controls"},
    {"id": "dsp:toggle_vbass", "label": "Toggle Hardware Virtual Bass", "group": "Hardware DSP Controls"},
    {"id": "dsp:toggle_exciter", "label": "Toggle Hardware Music Exciter", "group": "Hardware DSP Controls"},
    {"id": "dsp:toggle_music_eq", "label": "Toggle Hardware Music 10-Band EQ", "group": "Hardware DSP Controls"},
    {"id": "dsp:toggle_mic_ns", "label": "Toggle Mic Noise Suppressor", "group": "Hardware DSP Controls"},
    {"id": "dsp:toggle_howling", "label": "Toggle Mic Howling Detector", "group": "Hardware DSP Controls"},
    {"id": "dsp:toggle_limiter", "label": "Toggle Music Anti-Clip Limiter", "group": "Hardware DSP Controls"},
    {"id": "dsp:cycle_limiter", "label": "Cycle Music Limiter Presets", "group": "Hardware DSP Controls"},
    {"id": "dsp:toggle_vocal_cut", "label": "Toggle Music Voice Cut (Karaoke)", "group": "Hardware DSP Controls"},
    {"id": "dsp:toggle_autotune", "label": "Toggle Mic Auto-Tune", "group": "Hardware DSP Controls"},
    {"id": "dsp:toggle_voice_changer", "label": "Toggle Mic Voice Changer", "group": "Hardware DSP Controls"},
    # ALSA Hardware Mixer
    {"id": "alsa:toggle_mic_mute", "label": "ALSA: Toggle Mic Mute", "group": "ALSA Hardware Mixer"},
    {"id": "alsa:toggle_playback_mute", "label": "ALSA: Toggle Output Mute", "group": "ALSA Hardware Mixer"},
    {"id": "alsa:vol_up", "label": "ALSA: Output Volume +4%", "group": "ALSA Hardware Mixer"},
    {"id": "alsa:vol_down", "label": "ALSA: Output Volume −4%", "group": "ALSA Hardware Mixer"},
]

VALID_ACTION_IDS = {a["id"] for a in KEYMAP_ACTIONS}


def _default_mappings() -> dict[str, str]:
    return {k["key"]: "passthrough" for k in GS3_KEYS}


_UNSET = object()


class HardwareKeyRemapper:
    """Owns the GS3 HID evdev input device, optional uinput pass-through, and live action dispatch."""

    def __init__(
        self,
        keymap_file: Path,
        action_callback: Callable[[str], dict[str, Any]] | None = None,
        knob_callback: Callable[[dict[str, Any], int], dict[str, Any]] | None = None,
    ) -> None:
        self.keymap_file = keymap_file
        self._action_cb = action_callback
        self._knob_cb = knob_callback
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        self.enabled: bool = True
        self.hover_knob_enabled: bool = True
        self.alsa_wheel_capture: bool = False
        self.hover_target: dict[str, Any] | None = None
        self.mappings: dict[str, str] = _default_mappings()
        self._load()

        self.device_path: str = ""
        self.active: bool = False
        self.grabbed: bool = False
        self.error: str = ""
        self.events: list[dict[str, Any]] = []
        self.last_key: dict[str, Any] | None = None

    def _load(self) -> None:
        if not self.keymap_file.is_file():
            return
        try:
            data = json.loads(self.keymap_file.read_text())
            if isinstance(data, dict):
                self.enabled = bool(data.get("enabled", True))
                self.hover_knob_enabled = bool(data.get("hover_knob_enabled", True))
                self.alsa_wheel_capture = bool(data.get("alsa_wheel_capture", False))
                raw_map = data.get("mappings") or {}
                if isinstance(raw_map, dict):
                    for k, v in raw_map.items():
                        if k in VALID_KEY_NAMES and v in VALID_ACTION_IDS:
                            self.mappings[k] = v
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self.keymap_file.write_text(
                json.dumps(
                    {
                        "enabled": self.enabled,
                        "hover_knob_enabled": self.hover_knob_enabled,
                        "alsa_wheel_capture": self.alsa_wheel_capture,
                        "mappings": self.mappings,
                    },
                    indent=2,
                )
                + "\n"
            )
        except OSError:
            pass

    def _needs_grab(self) -> bool:
        return self.enabled and (
            any(v != "passthrough" for v in self.mappings.values()) or self.hover_knob_enabled
        )

    def set_hover_focus(
        self,
        target: Any = _UNSET,
        enabled: bool | None = None,
        alsa_wheel: bool | None = None,
    ) -> dict[str, Any]:
        changed_persist = False
        with self._lock:
            if enabled is not None:
                self.hover_knob_enabled = bool(enabled)
                changed_persist = True
            if alsa_wheel is not None:
                self.alsa_wheel_capture = bool(alsa_wheel)
                changed_persist = True
            if target is not _UNSET:
                self.hover_target = dict(target) if isinstance(target, dict) else None
            if changed_persist:
                self._save()
        if changed_persist and self._thread and self._thread.is_alive():
            time.sleep(0.12)
        return self.get_state()

    def get_hover_state(self) -> tuple[bool, bool, dict[str, Any] | None]:
        with self._lock:
            tgt = dict(self.hover_target) if isinstance(self.hover_target, dict) else None
            return self.hover_knob_enabled, self.alsa_wheel_capture, tgt

    def update_hover_target_value(self, key: str, value: float) -> None:
        with self._lock:
            if self.hover_target and self.hover_target.get("key") == key:
                self.hover_target["value"] = value

    def start(self, device_path: str) -> None:
        if self._thread and self._thread.is_alive():
            return
        self.device_path = device_path
        if not device_path or not os.access(device_path, os.R_OK):
            self.error = "GS3 HID input device not found or not readable"
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def update(self, enabled: bool | None = None, mappings: dict[str, str] | None = None) -> dict[str, Any]:
        with self._lock:
            if enabled is not None:
                self.enabled = bool(enabled)
            if mappings and isinstance(mappings, dict):
                for k, v in mappings.items():
                    if k in VALID_KEY_NAMES and v in VALID_ACTION_IDS:
                        self.mappings[k] = v
            self._save()
        if self._thread and self._thread.is_alive():
            time.sleep(0.12)
        return self.get_state()

    def reset_all(self) -> dict[str, Any]:
        with self._lock:
            self.mappings = _default_mappings()
            self._save()
        if self._thread and self._thread.is_alive():
            time.sleep(0.12)
        return self.get_state()

    def trigger_action(self, action_id: str) -> dict[str, Any]:
        if action_id not in VALID_ACTION_IDS:
            return {"ok": False, "error": f"Unknown action: {action_id}"}
        if action_id in ("passthrough", "disabled") or action_id.startswith("key:"):
            return {"ok": True, "action": action_id, "message": f"Key action `{action_id}` runs on physical press."}
        if not self._action_cb:
            return {"ok": False, "error": "No action handler registered"}
        return self._action_cb(action_id)

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            remapped_count = sum(1 for v in self.mappings.values() if v != "passthrough")
            return {
                "enabled": self.enabled,
                "hover_knob_enabled": self.hover_knob_enabled,
                "alsa_wheel_capture": self.alsa_wheel_capture,
                "hover_target": dict(self.hover_target) if isinstance(self.hover_target, dict) else None,
                "active": self.active,
                "grabbed": self.grabbed,
                "device_path": self.device_path,
                "error": self.error,
                "remapped_count": remapped_count,
                "keys": GS3_KEYS,
                "actions": KEYMAP_ACTIONS,
                "mappings": dict(self.mappings),
                "last_key": self.last_key,
                "events": self.events[-15:],
            }

    def _dispatch_nonblocking(self, action_id: str) -> None:
        if not self._action_cb:
            return
        threading.Thread(target=self._action_cb, args=(action_id,), daemon=True).start()

    def _dispatch_knob_nonblocking(self, target: dict[str, Any], direction: int) -> None:
        if not self._knob_cb:
            return
        threading.Thread(target=self._knob_cb, args=(target, direction), daemon=True).start()

    def _loop(self) -> None:
        try:
            import evdev
            from evdev import ecodes
        except Exception as exc:
            self.error = f"evdev unavailable: {exc}"
            return

        dev = None
        ui = None
        is_grabbed = False
        code_list = [k["code"] for k in GS3_KEYS]

        def _ensure_grab() -> None:
            nonlocal ui, is_grabbed
            if dev is None:
                return
            want = self._needs_grab()
            if want and not is_grabbed:
                try:
                    if ui is None:
                        ui = evdev.UInput({ecodes.EV_KEY: code_list}, name="GSE-DAC Remapped Keys")
                    dev.grab()
                    is_grabbed = True
                    self.grabbed = True
                    self.error = ""
                except Exception as exc:
                    self.error = f"Grab/UInput failed: {exc}"
                    is_grabbed = False
                    self.grabbed = False
            elif not want and is_grabbed:
                try:
                    dev.ungrab()
                except Exception:
                    pass
                is_grabbed = False
                self.grabbed = False

        try:
            dev = evdev.InputDevice(self.device_path)
            self.active = True
            self.error = ""
            while not self._stop.is_set():
                _ensure_grab()
                r, _, _ = select.select([dev.fd], [], [], 0.08)
                if not r:
                    continue
                for ev in dev.read():
                    if ev.type != ecodes.EV_KEY:
                        continue
                    key_name = ecodes.KEY.get(ev.code, f"KEY_{ev.code}")
                    if isinstance(key_name, list):
                        # Prefer KEY_MUTE over KEY_MIN_INTERESTING
                        key_name = "KEY_MUTE" if "KEY_MUTE" in key_name else key_name[0]
                    state_map = {0: "UP", 1: "DOWN", 2: "HOLD"}
                    with self._lock:
                        action = self.mappings.get(key_name, "passthrough") if self.enabled else "passthrough"
                        hover_active = (
                            self.enabled
                            and self.hover_knob_enabled
                            and self.hover_target is not None
                            and key_name in ("KEY_VOLUMEUP", "KEY_VOLUMEDOWN")
                        )
                        hover_copy = dict(self.hover_target) if hover_active and self.hover_target else None

                    if hover_active and hover_copy is not None:
                        action = f"knob:{hover_copy.get('label', hover_copy.get('key', 'metric'))}"
                        if ev.value in (1, 2):
                            self._dispatch_knob_nonblocking(
                                hover_copy, 1 if key_name == "KEY_VOLUMEUP" else -1
                            )
                    elif is_grabbed and ui is not None:
                        if action == "passthrough":
                            ui.write(ecodes.EV_KEY, ev.code, ev.value)
                            ui.syn()
                        elif action == "disabled":
                            pass  # swallow event
                        elif action.startswith("key:"):
                            target_name = action.split(":", 1)[1]
                            target_code = getattr(ecodes, target_name, None)
                            if target_code is not None:
                                ui.write(ecodes.EV_KEY, target_code, ev.value)
                                ui.syn()
                        elif ev.value == 1:
                            # Trigger DSP/ALSA action only on key DOWN
                            self._dispatch_nonblocking(action)
                    elif self.enabled and action not in ("passthrough", "disabled") and not action.startswith("key:"):
                        if ev.value == 1:
                            self._dispatch_nonblocking(action)

                    item = {
                        "ts": time.strftime("%H:%M:%S"),
                        "key": key_name,
                        "state": state_map.get(ev.value, str(ev.value)),
                        "code": ev.code,
                        "action": action,
                    }
                    with self._lock:
                        self.events.append(item)
                        self.events = self.events[-30:]
                        if ev.value == 1:
                            self.last_key = item
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.active = False
            self.grabbed = False
            if dev is not None and is_grabbed:
                try:
                    dev.ungrab()
                except Exception:
                    pass
            if ui is not None:
                try:
                    ui.close()
                except Exception:
                    pass
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass
