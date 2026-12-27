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


class SystemOffloadMonitor:
    """Lightweight /proc-based monitor measuring real host system & PipeWire audio CPU vs. DSP offload."""

    # Estimated single-core laptop CPU% saved per active 48 kHz stereo hardware DSP module
    _FX_CPU_COST = {
        0x8C: 2.40,  # Mic Pro Reverb (16-param studio hall)
        0x8B: 1.80,  # Mic Plate Reverb
        0x8A: 1.20,  # Mic Room Reverb
        0x89: 0.45,  # Mic Echo
        0x81: 0.50,  # Music Noise Suppressor
        0x82: 0.50,  # Mic Noise Suppressor
        0x83: 0.45,  # Mic Freq Shifter
        0x84: 0.45,  # Mic Howling Detector
        0x8D: 0.10,  # Mic Silence Detector
    }

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clk_tck = float(os.sysconf(os.sysconf_names.get("SC_CLK_TCK", "SC_CLK_TCK")))
        self._ncpu = os.cpu_count() or 1
        self._prev_ts = 0.0
        self._prev_total = 0
        self._prev_idle = 0
        self._prev_audio_ticks = 0
        self._sys_cpu_pct = 0.0
        self._audio_cpu_pct = 0.0
        self._sample_proc()

    def _read_proc_stat(self) -> tuple[int, int]:
        try:
            line = Path("/proc/stat").read_text().splitlines()[0]
            parts = [int(x) for x in line.split()[1:9]]
            total = sum(parts)
            idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
            return total, idle
        except Exception:
            return 0, 0

    def _read_audio_ticks(self) -> int:
        ticks = 0
        proc_dir = Path("/proc")
        try:
            for entry in proc_dir.iterdir():
                if not entry.name.isdigit():
                    continue
                comm_f = entry / "comm"
                if not comm_f.exists():
                    continue
                try:
                    comm = comm_f.read_text(errors="ignore").strip().lower()
                except OSError:
                    continue
                if comm in ("pipewire", "wireplumber") or comm.startswith("pw-"):
                    try:
                        stat_txt = (entry / "stat").read_text(errors="ignore")
                        rparen = stat_txt.rfind(")")
                        if rparen != -1:
                            fields = stat_txt[rparen + 2 :].split()
                            # utime = fields[11], stime = fields[12]
                            ticks += int(fields[11]) + int(fields[12])
                    except Exception:
                        pass
        except Exception:
            pass
        return ticks

    def _sample_proc(self) -> tuple[float, float]:
        now = time.monotonic()
        total, idle = self._read_proc_stat()
        audio_ticks = self._read_audio_ticks()
        if self._prev_ts > 0 and now - self._prev_ts >= 0.25:
            dt = now - self._prev_ts
            d_total = total - self._prev_total
            d_idle = idle - self._prev_idle
            if d_total > 0:
                self._sys_cpu_pct = max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0))
            d_audio = max(0, audio_ticks - self._prev_audio_ticks)
            # Single-core percentage consumed by the laptop audio stack
            self._audio_cpu_pct = max(0.0, min(100.0 * self._ncpu, (d_audio / self._clk_tck) / dt * 100.0))
            self._prev_ts = now
            self._prev_total = total
            self._prev_idle = idle
            self._prev_audio_ticks = audio_ticks
        elif self._prev_ts == 0:
            self._prev_ts = now
            self._prev_total = total
            self._prev_idle = idle
            self._prev_audio_ticks = audio_ticks
        return self._sys_cpu_pct, self._audio_cpu_pct

    def compute_offload(self, hw_dsp_state: dict[str, Any] | None, sw_dsp_enabled: bool) -> dict[str, Any]:
        with self._lock:
            sys_pct, audio_pct = self._sample_proc()

        chip = (hw_dsp_state or {}).get("chip") or {}
        dsp_used_mhz = int(chip.get("dsp_clock_used_mhz", 0) or 0)
        dsp_max_mhz = int(chip.get("dsp_clock_max_mhz", 240) or 240)
        dsp_used_pct = int(chip.get("dsp_cpu_used_pct", 0) or 0)

        effects = (hw_dsp_state or {}).get("effects") or []
        drcs = (hw_dsp_state or {}).get("drcs") or []
        eqs = (hw_dsp_state or {}).get("eqs") or {}

        hw_fx_count = 0
        est_saved = 0.0
        for e in effects:
            if e.get("enabled"):
                hw_fx_count += 1
                est_saved += self._FX_CPU_COST.get(int(e.get("cmd", 0)), 0.40)

        hw_drc_count = sum(1 for d in drcs if d.get("enabled"))
        est_saved += hw_drc_count * 0.70

        eq_vals = eqs.values() if isinstance(eqs, dict) else eqs
        hw_eq_count = sum(1 for eq in eq_vals if eq.get("enabled"))
        est_saved += hw_eq_count * 0.35

        hw_active = hw_fx_count + hw_drc_count + hw_eq_count
        sw_active = 12 if sw_dsp_enabled else 0
        total_active = hw_active + sw_active
        offload_pct = round(hw_active * 100 / total_active) if total_active > 0 else 0

        return {
            "system_cpu_pct": round(sys_pct, 1),
            "host_audio_cpu_pct": round(audio_pct, 2),
            "host_cpu_cores": self._ncpu,
            "dsp_used_mhz": dsp_used_mhz,
            "dsp_max_mhz": dsp_max_mhz,
            "dsp_used_pct": dsp_used_pct,
            "hw_active_modules": hw_active,
            "sw_active_modules": sw_active,
            "offload_pct": offload_pct,
            "est_core_saved_pct": round(est_saved, 1),
        }
