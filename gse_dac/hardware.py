"""Hardware discovery, ALSA mixer control, stream telemetry, and HID monitoring for the GS3 USB DAC."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

VID = "8888"
PID = "1234"
DEFAULT_SINK_NAME = "alsa_output.usb-GS3_GS3_20180508-00.analog-stereo"
DEFAULT_SOURCE_NAME = "alsa_input.usb-GS3_GS3_20180508-00.analog-stereo"


def _run(cmd: list[str], timeout: float = 3.0) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return p.returncode, p.stdout, p.stderr
    except Exception as exc:
        return -1, "", str(exc)


@dataclass
class GS3DeviceInfo:
    connected: bool = False
    card_index: int | None = None
    card_id: str = "GS3"
    usb_bus_path: str = ""
    usb_vid: str = VID
    usb_pid: str = PID
    manufacturer: str = "GS3"
    product: str = "GS3"
    serial: str = ""
    speed: str = ""
    max_power: str = ""
    bcd_usb: str = ""
    usb_devnode: str = ""
    usb_devnode_writable: bool = False
    hid_input_path: str = ""
    hid_input_readable: bool = False
    interfaces: list[dict[str, str]] = field(default_factory=list)
    sink_name: str = DEFAULT_SINK_NAME
    source_name: str = DEFAULT_SOURCE_NAME
    sink_id: int | None = None
    source_id: int | None = None


def find_gs3_card_index() -> int | None:
    """Locate the ALSA card index for USB ID 8888:1234 (or card id GS3)."""
    asound = Path("/proc/asound")
    if not asound.exists():
        return None
    for card_dir in sorted(asound.glob("card[0-9]*")):
        usbid_file = card_dir / "usbid"
        if usbid_file.exists():
            try:
                if usbid_file.read_text().strip().lower() == f"{VID}:{PID}":
                    return int(card_dir.name.replace("card", ""))
            except OSError:
                pass
        id_file = card_dir / "id"
        if id_file.exists():
            try:
                if id_file.read_text().strip() == "GS3":
                    return int(card_dir.name.replace("card", ""))
            except OSError:
                pass
    return None


def find_gs3_usb_sysfs() -> Path | None:
    usb_root = Path("/sys/bus/usb/devices")
    if not usb_root.exists():
        return None
    for dev in usb_root.iterdir():
        vid_f = dev / "idVendor"
        pid_f = dev / "idProduct"
        if vid_f.exists() and pid_f.exists():
            try:
                if (
                    vid_f.read_text().strip().lower() == VID
                    and pid_f.read_text().strip().lower() == PID
                ):
                    return dev
            except OSError:
                pass
    return None


def find_gs3_hid_input() -> str:
    """Find the /dev/input/eventX device for GS3 HID consumer controls."""
    try:
        text = Path("/proc/bus/input/devices").read_text(errors="ignore")
    except OSError:
        return ""
    for block in text.split("\n\n"):
        if f"Vendor={VID}" in block and f"Product={PID}" in block:
            m = re.search(r"Handlers=.*?(event\d+)", block)
            if m:
                return f"/dev/input/{m.group(1)}"
    return ""


def get_pipewire_gs3_nodes() -> dict[str, Any]:
    """Query PipeWire for GS3 sink/source node IDs and active default sink."""
    rc, out, _ = _run(["pw-dump"], timeout=4.0)
    result: dict[str, Any] = {
        "sink_id": None,
        "source_id": None,
        "sink_name": DEFAULT_SINK_NAME,
        "source_name": DEFAULT_SOURCE_NAME,
        "default_sink": "",
        "dsp_sink_id": None,
        "dsp_sink_name": "gs3_dac_dsp_input",
    }
    if rc != 0 or not out.strip():
        return result
    try:
        objs = json.loads(out)
    except json.JSONDecodeError:
        return result

    for obj in objs:
        obj_type = obj.get("type", "")
        info = obj.get("info") or {}
        props = info.get("props") or {}
        if obj_type == "PipeWire:Interface:Node":
            name = props.get("node.name", "")
            media_class = props.get("media.class", "")
            if "GS3" in name and media_class == "Audio/Sink":
                result["sink_id"] = obj.get("id")
                result["sink_name"] = name
            elif "GS3" in name and media_class == "Audio/Source":
                result["source_id"] = obj.get("id")
                result["source_name"] = name
            elif name == "gs3_dac_dsp_input":
                result["dsp_sink_id"] = obj.get("id")
        elif obj_type == "PipeWire:Interface:Metadata":
            if props.get("metadata.name") == "default":
                for entry in obj.get("metadata") or []:
                    if entry.get("key") == "default.audio.sink":
                        val = entry.get("value")
                        if isinstance(val, dict):
                            result["default_sink"] = val.get("name", "")
                        elif isinstance(val, str):
                            result["default_sink"] = val
    return result


def probe_device() -> GS3DeviceInfo:
    info = GS3DeviceInfo()
    card_idx = find_gs3_card_index()
    usb_dir = find_gs3_usb_sysfs()
    info.card_index = card_idx
    info.connected = card_idx is not None or usb_dir is not None

    if usb_dir is not None:
        info.usb_bus_path = usb_dir.name
        for attr, field_name in [
            ("manufacturer", "manufacturer"),
            ("product", "product"),
            ("serial", "serial"),
            ("speed", "speed"),
            ("bMaxPower", "max_power"),
            ("version", "bcd_usb"),
        ]:
            p = usb_dir / attr
            if p.exists():
                try:
                    setattr(info, field_name, p.read_text().strip())
                except OSError:
                    pass
        try:
            busnum = int((usb_dir / "busnum").read_text().strip())
            devnum = int((usb_dir / "devnum").read_text().strip())
            devnode = f"/dev/bus/usb/{busnum:03d}/{devnum:03d}"
            info.usb_devnode = devnode
            info.usb_devnode_writable = os.access(devnode, os.R_OK | os.W_OK)
        except Exception:
            pass

        ifaces = []
        for child in sorted(usb_dir.glob(f"{usb_dir.name}:*")):
            if not child.is_dir():
                continue
            cls = (child / "bInterfaceClass").read_text().strip() if (child / "bInterfaceClass").exists() else ""
            sub = (child / "bInterfaceSubClass").read_text().strip() if (child / "bInterfaceSubClass").exists() else ""
            eps = (child / "bNumEndpoints").read_text().strip() if (child / "bNumEndpoints").exists() else ""
            drv_link = child / "driver"
            drv = drv_link.resolve().name if drv_link.exists() else "unbound"
            ifaces.append(
                {
                    "interface": child.name,
                    "class": cls,
                    "subclass": sub,
                    "endpoints": eps,
                    "driver": drv,
                }
            )
        info.interfaces = ifaces

    hid_path = find_gs3_hid_input()
    info.hid_input_path = hid_path
    info.hid_input_readable = bool(hid_path) and os.access(hid_path, os.R_OK)

    pw = get_pipewire_gs3_nodes()
    info.sink_id = pw["sink_id"]
    info.source_id = pw["source_id"]
    info.sink_name = pw["sink_name"]
    info.source_name = pw["source_name"]
    return info


def parse_stream0(card_index: int | None) -> dict[str, Any]:
    """Parse /proc/asound/cardX/stream0 for live playback/capture telemetry."""
    data: dict[str, Any] = {
        "playback": {
            "status": "Unknown",
            "momentary_freq": None,
            "packet_size": None,
            "format": "S16_LE",
            "channels": 2,
            "rates": [44100, 48000],
            "bits": 16,
            "endpoint": "0x05 (5 OUT)",
        },
        "capture": {
            "status": "Unknown",
            "momentary_freq": None,
            "packet_size": None,
            "format": "S16_LE",
            "channels": 2,
            "rates": [44100, 48000],
            "bits": 16,
            "endpoint": "0x84 (4 IN)",
        },
    }
    if card_index is None:
        return data
    stream_file = Path(f"/proc/asound/card{card_index}/stream0")
    if not stream_file.exists():
        return data
    try:
        text = stream_file.read_text(errors="ignore")
    except OSError:
        return data

    section = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line == "Playback:":
            section = "playback"
            continue
        if line == "Capture:":
            section = "capture"
            continue
        if not section:
            continue
        if line.startswith("Status:"):
            data[section]["status"] = line.split(":", 1)[1].strip()
        elif line.startswith("Packet Size ="):
            try:
                data[section]["packet_size"] = int(line.split("=", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("Momentary freq ="):
            m = re.search(r"(\d+)\s*Hz", line)
            if m:
                data[section]["momentary_freq"] = int(m.group(1))
        elif line.startswith("Format:"):
            data[section]["format"] = line.split(":", 1)[1].strip()
        elif line.startswith("Channels:"):
            try:
                data[section]["channels"] = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("Rates:"):
            rates = [int(r.strip()) for r in line.split(":", 1)[1].split(",") if r.strip().isdigit()]
            if rates:
                data[section]["rates"] = rates
        elif line.startswith("Bits:"):
            try:
                data[section]["bits"] = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("Endpoint:"):
            data[section]["endpoint"] = line.split(":", 1)[1].strip()
    return data


def get_alsa_mixer_state(card_index: int | None) -> dict[str, Any]:
    """Read hardware ALSA mixer values for PCM Playback & Mic Capture."""
    state: dict[str, Any] = {
        "playback_volume": 0,
        "playback_volume_max": 999,
        "playback_volume_pct": 0,
        "playback_muted": False,
        "mic_volume": 0,
        "mic_volume_max": 3996,
        "mic_volume_pct": 0,
        "mic_muted": False,
    }
    if card_index is None:
        return state

    rc, out, _ = _run(["amixer", "-c", str(card_index), "contents"])
    if rc != 0:
        return state

    current = ""
    for line in out.splitlines():
        if line.startswith("numid="):
            m = re.search(r"name='([^']+)'", line)
            current = m.group(1) if m else ""
            continue
        if "type=INTEGER" in line and "max=" in line:
            m = re.search(r",max=(\d+)", line)
            if m:
                mx = int(m.group(1))
                if current == "PCM Playback Volume":
                    state["playback_volume_max"] = mx
                elif current == "Mic Capture Volume":
                    state["mic_volume_max"] = mx
        if line.strip().startswith(": values="):
            val_str = line.split("values=", 1)[1].strip()
            if current == "PCM Playback Switch":
                state["playback_muted"] = val_str.split(",")[0].strip().lower() == "off"
            elif current == "PCM Playback Volume":
                vals = [int(v) for v in val_str.split(",") if v.strip().isdigit()]
                if vals:
                    avg = round(sum(vals) / len(vals))
                    state["playback_volume"] = avg
                    mx = max(1, state["playback_volume_max"])
                    state["playback_volume_pct"] = round(avg * 100 / mx)
            elif current == "Mic Capture Switch":
                state["mic_muted"] = val_str.split(",")[0].strip().lower() == "off"
            elif current == "Mic Capture Volume":
                vals = [int(v) for v in val_str.split(",") if v.strip().isdigit()]
                if vals:
                    avg = round(sum(vals) / len(vals))
                    state["mic_volume"] = avg
                    mx = max(1, state["mic_volume_max"])
                    state["mic_volume_pct"] = round(avg * 100 / mx)
    return state


def set_alsa_playback_volume(card_index: int, pct: int) -> bool:
    pct = max(0, min(100, int(pct)))
    raw = round(pct * 999 / 100)
    rc, _, _ = _run(["amixer", "-c", str(card_index), "cset", "name='PCM Playback Volume'", f"{raw},{raw}"])
    return rc == 0


def set_alsa_playback_mute(card_index: int, muted: bool) -> bool:
    val = "off" if muted else "on"
    rc, _, _ = _run(["amixer", "-c", str(card_index), "cset", "name='PCM Playback Switch'", val])
    return rc == 0


def set_alsa_mic_volume(card_index: int, pct: int) -> bool:
    pct = max(0, min(100, int(pct)))
    raw = round(pct * 3996 / 100)
    rc, _, _ = _run(["amixer", "-c", str(card_index), "cset", "name='Mic Capture Volume'", f"{raw},{raw}"])
    return rc == 0


def set_alsa_mic_mute(card_index: int, muted: bool) -> bool:
    val = "off" if muted else "on"
    rc, _, _ = _run(["amixer", "-c", str(card_index), "cset", "name='Mic Capture Switch'", val])
    return rc == 0


def set_pipewire_sample_rate(rate: int) -> tuple[bool, str]:
    """Request PipeWire clock force-rate (44100 or 48000, or 0 for auto)."""
    if rate not in (0, 44100, 48000):
        return False, "GS3 hardware only supports 44100 Hz or 48000 Hz (0 for auto)."
    rc, out, err = _run(
        ["pw-metadata", "-n", "settings", "0", "clock.force-rate", str(rate)]
    )
    if rc == 0:
        return True, f"Requested PipeWire sample rate: {rate if rate else 'auto'} Hz"
    return False, err or out or "Failed to set PipeWire clock.force-rate"


class HIDButtonMonitor:
    """Reads live hardware button presses from GS3's HID Consumer Control interface (/dev/input/eventX)."""

    def __init__(self, on_event: Callable[[dict[str, Any]], None] | None = None) -> None:
        self._on_event = on_event
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.events: list[dict[str, Any]] = []
        self.active = False
        self.device_path = ""
        self.error = ""

    def start(self, device_path: str) -> None:
        if self._thread and self._thread.is_alive():
            return
        self.device_path = device_path
        if not device_path or not os.access(device_path, os.R_OK):
            self.error = "HID input device not found or not readable"
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        try:
            import evdev
            from evdev import ecodes
        except Exception as exc:
            self.error = f"evdev unavailable: {exc}"
            return

        try:
            dev = evdev.InputDevice(self.device_path)
            self.active = True
            self.error = ""
            while not self._stop.is_set():
                r, _, _ = __import__("select").select([dev.fd], [], [], 0.5)
                if not r:
                    continue
                for ev in dev.read():
                    if ev.type == ecodes.EV_KEY:
                        key_name = ecodes.KEY.get(ev.code, f"KEY_{ev.code}")
                        if isinstance(key_name, list):
                            key_name = key_name[0]
                        state_map = {0: "UP", 1: "DOWN", 2: "HOLD"}
                        item = {
                            "ts": time.strftime("%H:%M:%S"),
                            "key": key_name,
                            "state": state_map.get(ev.value, str(ev.value)),
                            "code": ev.code,
                        }
                        self.events.append(item)
                        self.events = self.events[-30:]
                        if self._on_event:
                            self._on_event(item)
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.active = False
