"""Zero-dependency HTTP + SSE backend server for the GSE-DAC Control Dashboard."""

from __future__ import annotations

import dataclasses
import json
import mimetypes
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
    HIDButtonMonitor,
    get_alsa_mixer_state,
    parse_stream0,
    probe_device,
    set_alsa_mic_mute,
    set_alsa_mic_volume,
    set_alsa_playback_mute,
    set_alsa_playback_volume,
    set_pipewire_sample_rate,
)
from .mvsilicon import MVSiliconHardwareDSP

STATIC_DIR = Path(__file__).parent / "static"


class DashboardApp:
    """Holds live hardware, MVSILICON on-chip DSP, optional PipeWire DSP, metering, and HID monitor state."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.profiles_dir = base_dir / "profiles"
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self.device = probe_device()
        self.hw_dsp = MVSiliconHardwareDSP()
        self.dsp = PipeWireDSPEngine(
            presets_file=base_dir / "presets.json",
            target_sink=self.device.sink_name,
        )
        self.meter = AudioLevelMeter(target_node=self.device.sink_name)
        self.tones = TestToneGenerator(default_target=self.device.sink_name)
        self.hid_monitor = HIDButtonMonitor()

        self.meter.start()
        if self.device.hid_input_readable:
            self.hid_monitor.start(self.device.hid_input_path)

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
            res["hw_dsp"] = self.hw_dsp.get_full_state()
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

    def shutdown(self) -> None:
        self.tones.stop()
        self.meter.stop()
        self.hid_monitor.stop()
        self.dsp.stop()

    def get_full_state(self) -> dict[str, Any]:
        self.device = probe_device()
        stream = parse_stream0(self.device.card_index)
        mixer = get_alsa_mixer_state(self.device.card_index)
        return {
            "device": dataclasses.asdict(self.device),
            "stream": stream,
            "mixer": mixer,
            "hw_dsp": self.hw_dsp.get_full_state(),
            "hw_profiles": self.list_hw_profiles(),
            "dsp": self.dsp.get_state(),
            "levels": self.meter.get_levels(),
            "hid": {
                "active": self.hid_monitor.active,
                "device_path": self.hid_monitor.device_path,
                "error": self.hid_monitor.error,
                "events": self.hid_monitor.events[-15:],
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
                try:
                    while True:
                        payload: dict[str, Any] = {
                            "levels": app.meter.get_levels(),
                            "tone": {
                                "running": app.tones.running,
                                "mode": app.tones.current_mode,
                            },
                            "hid_events": app.hid_monitor.events[-10:],
                        }
                        if tick % 12 == 0:
                            payload["stream"] = parse_stream0(app.device.card_index)
                            payload["mixer"] = get_alsa_mixer_state(app.device.card_index)
                        if tick % 25 == 0 and app.hw_dsp.available:
                            payload["hw_telemetry"] = app.hw_dsp.get_telemetry()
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
                self._send_json(app.hw_dsp.set_effect_param(cmd, param_index, value))
                return

            if path == "/api/hw-dsp/eq":
                cmd = int(body.get("cmd", 0x9B))
                self._send_json(app.hw_dsp.set_eq(cmd, body))
                return

            if path == "/api/hw-dsp/gain":
                cmd = int(body.get("cmd", 0xA1))
                gain_db = body.get("gain_db")
                muted = body.get("muted")
                self._send_json(
                    app.hw_dsp.set_gain(
                        cmd,
                        gain_db=float(gain_db) if gain_db is not None else None,
                        muted=bool(muted) if muted is not None else None,
                    )
                )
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
