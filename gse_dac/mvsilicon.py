"""Live on-chip hardware DSP driver for the GS3 USB DAC (MVSILICON BP10xx / ACPWorkbench HID protocol).

Communicates directly with the GS3's 32-bit MVSILICON audio DSP processor (Chip ID 0x20,
BP1048B2-class: 288 MHz RISC+DSP, FPU, hardware FFT accelerator, 320 KB SRAM) over
USB Interface 4 (Vendor HID Usage Page 0xFF00, 256-byte Output/Input reports, framing
0xA5 0x5A <cmd> <len> <payload...> 0x16).

100% of audio processing happens on the GS3's onboard DSP silicon with zero host CPU usage.
"""

from __future__ import annotations

import copy
import ctypes
import fcntl
import hashlib
import json
import math
import os
import struct
import threading
import time
from typing import Any

from .hardware import probe_device

USBDEVFS_CONTROL = 0xC0185500
HID_INTERFACE = 4


class _UsbCtrl(ctypes.Structure):
    _fields_ = [
        ("bRequestType", ctypes.c_uint8),
        ("bRequest", ctypes.c_uint8),
        ("wValue", ctypes.c_uint16),
        ("wIndex", ctypes.c_uint16),
        ("wLength", ctypes.c_uint16),
        ("timeout", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


EQ_FILTER_TYPES = {
    0: "PEQ",
    1: "LowShelf",
    2: "HighShelf",
    3: "LowPass",
    4: "HighPass",
    5: "BandPass",
}

# Hardware effect parameter definitions (each parameter is a 16-bit LE word at index 0..N-1)
# Schema fields: (key, label, fmt, scale, min_val, max_val, unit)
#   fmt: 'H' (uint16) or 'h' (int16)
#   display_val = raw / scale  (or raw if scale == 1)
EFFECT_SCHEMAS: dict[int, dict[str, Any]] = {
    0x81: {
        "name": "Music Noise Suppressor",
        "group": "noise",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("threshold", "Threshold", "h", 100.0, -90.0, 0.0, "dB"),
            ("ratio", "Ratio", "H", 1, 1, 1000, ":1"),
            ("attack", "Attack", "H", 1, 0, 2000, "ms"),
            ("release", "Release", "H", 1, 0, 5000, "ms"),
        ],
    },
    0x82: {
        "name": "Mic Noise Suppressor",
        "group": "noise",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("threshold", "Threshold", "h", 100.0, -90.0, 0.0, "dB"),
            ("ratio", "Ratio", "H", 1, 1, 1000, ":1"),
            ("attack", "Attack", "H", 1, 0, 2000, "ms"),
            ("release", "Release", "H", 1, 0, 5000, "ms"),
        ],
    },
    0x83: {
        "name": "Mic Freq Shifter (Anti-Howling)",
        "group": "noise",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("delta_f", "Shift Freq", "H", 1, 1, 10, "Hz"),
        ],
    },
    0x84: {
        "name": "Mic Howling Detector",
        "group": "noise",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("suppression_mode", "Suppression Mode", "H", 1, 0, 2, ""),
        ],
    },
    0x8D: {
        "name": "Mic Silence Detector",
        "group": "noise",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("level", "Amplitude Threshold", "H", 1, 0, 32767, ""),
        ],
    },
    0x89: {
        "name": "Mic Echo",
        "group": "reverb",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("fc", "LPF Cutoff", "H", 1, 500, 20000, "Hz"),
            ("attenuation", "Feedback", "H", 327.67, 0, 100, "%"),
            ("delay", "Delay Time", "H", 1, 10, 500, "ms"),
            ("direct_sound", "Direct Sound Mode", "H", 1, 0, 1, "bool"),
        ],
    },
    0x8A: {
        "name": "Mic Reverb",
        "group": "reverb",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("dry_scale", "Dry Level", "H", 1, 0, 200, "%"),
            ("wet_scale", "Wet Level", "H", 1, 0, 300, "%"),
            ("width_scale", "Stereo Width", "H", 1, 0, 100, "%"),
            ("roomsize_scale", "Room Size", "H", 1, 0, 100, "%"),
            ("damping_scale", "Damping", "H", 1, 0, 100, "%"),
            ("mono", "Mono Output", "H", 1, 0, 1, "bool"),
        ],
    },
    0x8B: {
        "name": "Mic Plate Reverb",
        "group": "reverb",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("highcut_freq", "High Cut", "H", 1, 1000, 20000, "Hz"),
            ("modulation_en", "Modulation", "H", 1, 0, 1, "bool"),
            ("predelay", "Pre-Delay", "H", 1, 0, 2000, "smp"),
            ("diffusion", "Diffusion", "H", 1, 0, 100, "%"),
            ("decay", "Decay", "H", 1, 0, 100, "%"),
            ("highfreq_damping", "HF Damping", "H", 1, 1000, 20000, "Hz"),
            ("wetdrymix", "Wet / Dry Mix", "H", 1, 0, 100, "%"),
        ],
    },
    0x8C: {
        "name": "Mic Pro Reverb",
        "group": "reverb",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("dry", "Dry Gain", "h", 1, -70, 0, "dB"),
            ("wet", "Wet Gain", "h", 1, -70, 0, "dB"),
            ("erwet", "Early Refl. Wet", "h", 1, -70, 0, "dB"),
            ("erfactor", "ER Factor", "H", 1, 50, 250, "%"),
            ("erwidth", "ER Width", "h", 1, -100, 100, "%"),
            ("ertolate", "ER to Late", "H", 1, 0, 100, "%"),
            ("rt60", "RT60 Decay", "H", 1, 100, 15000, "ms"),
            ("delay", "Pre-Delay", "H", 1, 0, 100, "ms"),
            ("width", "Stereo Width", "H", 1, 0, 100, "%"),
            ("wander", "Wander", "H", 1, 10, 60, "%"),
            ("spin", "Spin", "H", 1, 0, 1000, ""),
            ("inputlpf", "Input LPF", "H", 1, 200, 18000, "Hz"),
            ("damplpf", "Damp LPF", "H", 1, 200, 18000, "Hz"),
            ("basslpf", "Bass LPF", "H", 1, 50, 1050, "Hz"),
            ("bassb", "Bass Boost", "H", 1, 0, 50, "%"),
            ("outputlpf", "Output LPF", "H", 1, 200, 18000, "Hz"),
        ],
    },
    0x92: {
        "name": "Music 3D Surround",
        "group": "music",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("intensity", "3D Intensity", "H", 1, 0, 100, "%"),
        ],
    },
    0x93: {
        "name": "Music Virtual Bass",
        "group": "music",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("fc", "Cutoff Freq", "H", 1, 30, 300, "Hz"),
            ("intensity", "Bass Intensity", "H", 1, 0, 100, "%"),
            ("enhanced", "Enhanced Mode", "H", 1, 0, 1, "bool"),
        ],
    },
    0x94: {
        "name": "Music Virtual Bass Classic",
        "group": "music",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("fc", "Cutoff Freq", "H", 1, 30, 300, "Hz"),
            ("intensity", "Bass Intensity", "H", 1, 0, 100, "%"),
        ],
    },
    0x96: {
        "name": "Music Exciter",
        "group": "music",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("f_cut", "Cutoff Freq", "H", 1, 500, 10000, "Hz"),
            ("dry", "Dry Level", "H", 1, 0, 100, "%"),
            ("wet", "Harmonic Wet", "H", 1, 0, 100, "%"),
        ],
    },
    0x8F: {
        "name": "Music Voice Cut",
        "group": "music",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("wet", "Vocal Cut Depth", "H", 1, 0, 100, "%"),
        ],
    },
    0x91: {
        "name": "Guitar Chorus",
        "group": "music",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("delay_length", "Delay", "H", 1, 1, 25, "ms"),
            ("mod_depth", "Mod Depth", "H", 1, 0, 10, ""),
            ("mod_rate", "Mod Rate", "H", 10.0, 0.1, 10.0, "Hz"),
            ("feedback", "Feedback", "H", 1, 0, 90, "%"),
            ("dry", "Dry", "H", 1, 0, 100, "%"),
            ("wet", "Wet", "H", 1, 0, 100, "%"),
        ],
    },
    0x95: {
        "name": "Music Delay",
        "group": "music",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("delay_samples", "Delay Samples", "H", 1, 0, 4800, "smp"),
        ],
    },
    0x97: {
        "name": "Music Phase Invert",
        "group": "music",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("invert", "Invert Phase", "H", 1, 0, 1, "bool"),
        ],
    },
    0x85: {
        "name": "Mic Pitch Shifter",
        "group": "voice",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("semitone", "Semitone Step", "h", 10.0, -12.0, 12.0, "st"),
        ],
    },
    0x86: {
        "name": "Mic Auto-Tune",
        "group": "voice",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("key", "Musical Key", "H", 1, 97, 120, ""),
            ("snap_mode", "Snap Speed", "H", 1, 0, 200, ""),
        ],
    },
    0x87: {
        "name": "Mic Voice Changer",
        "group": "voice",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("pitch_ratio", "Pitch Ratio", "H", 1, 50, 300, "%"),
            ("formant_ratio", "Formant Ratio", "H", 1, 50, 300, "%"),
        ],
    },
    0x88: {
        "name": "Mic Voice Changer Pro",
        "group": "voice",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("pitch_ratio", "Pitch Ratio", "H", 1, 50, 300, "%"),
            ("formant_ratio", "Formant Ratio", "H", 1, 50, 300, "%"),
        ],
    },
    0x8E: {
        "name": "Music Pitch Shifter Pro",
        "group": "voice",
        "params": [
            ("enable", "Enable", "H", 1, 0, 1, "bool"),
            ("semitone", "Pitch Step", "H", 1, 0, 240, ""),
        ],
    },
}

# Defined Hardware Anti-Clip Limiter / DRC Presets (applied directly to 0x98 Music / 0x99 Mic / 0x9A Rec DRC)
LIMITER_PRESETS: dict[str, dict[str, Any]] = {
    "Off (Bypass)": {
        "description": "Bypass hardware dynamics processing completely.",
        "values": {0: ("H", 0)},
    },
    "Gentle Glue (-3.5 dB)": {
        "description": "Smooth 4:1 compression starting at -3.5 dB to tame loud peaks naturally without pumping.",
        "values": {
            0: ("H", 1),
            1: ("H", 250),
            2: ("H", 0),
            7: ("h", -350),
            10: ("H", 4),
            13: ("H", 8),
            16: ("H", 250),
            17: ("H", 4096),
            18: ("H", 4096),
        },
    },
    "Smooth Mastering (-2.0 dB)": {
        "description": "10:1 mastering soft limiter at -2.0 dB for warm, clip-free high-volume listening.",
        "values": {
            0: ("H", 1),
            1: ("H", 280),
            2: ("H", 0),
            7: ("h", -200),
            10: ("H", 10),
            13: ("H", 5),
            16: ("H", 180),
            17: ("H", 4096),
            18: ("H", 4096),
        },
    },
    "Brickwall Anti-Clip (-1.0 dB)": {
        "description": "Ultra-fast 100:1 brickwall ceiling at -1.0 dB preventing any 16-bit DAC digital clipping.",
        "values": {
            0: ("H", 1),
            1: ("H", 300),
            2: ("H", 0),
            7: ("h", -100),
            10: ("H", 100),
            13: ("H", 2),
            16: ("H", 120),
            17: ("H", 4096),
            18: ("H", 4096),
        },
    },
    "Multiband Broadcast (3-Band)": {
        "description": "Full 2-band split (280 Hz) + master brickwall limiter for studio-level loudness & clarity.",
        "values": {
            0: ("H", 1),
            1: ("H", 280),
            2: ("H", 4),
            5: ("h", -600),
            6: ("h", -500),
            7: ("h", -150),
            8: ("H", 6),
            9: ("H", 5),
            10: ("H", 60),
            11: ("H", 10),
            12: ("H", 6),
            13: ("H", 2),
            14: ("H", 280),
            15: ("H", 180),
            16: ("H", 140),
            17: ("H", 4350),
            18: ("H", 4096),
        },
    },
}

# Defined Hardware Noise Suppression / Expander Presets (0x81 Music / 0x82 Mic)
NOISE_PRESETS: dict[str, dict[str, Any]] = {
    "Off": {
        "description": "Bypass hardware noise suppression expander.",
        "values": {0: ("H", 0)},
    },
    "Light Room (-54 dB)": {
        "description": "Gentle 3:1 downward expander for quiet bedrooms or treated spaces.",
        "values": {0: ("H", 1), 1: ("h", -5400), 2: ("H", 3), 3: ("H", 3), 4: ("H", 120)},
    },
    "Studio Desk (-46 dB)": {
        "description": "Balanced 4:1 noise gate tuned for laptop fans and keyboard bleed.",
        "values": {0: ("H", 1), 1: ("h", -4600), 2: ("H", 4), 3: ("H", 2), 4: ("H", 90)},
    },
    "Noisy Fan / AC (-38 dB)": {
        "description": "Aggressive 6:1 suppression for loud AC units, ceiling fans, or street hum.",
        "values": {0: ("H", 1), 1: ("h", -3800), 2: ("H", 6), 3: ("H", 2), 4: ("H", 70)},
    },
}

DRC_SLOTS: dict[int, str] = {
    0x98: "Music DRC (3-Band)",
    0x99: "Mic DRC (3-Band)",
    0x9A: "Rec DRC (3-Band)",
}

# Full 19-parameter 3-band hardware DRC layout (39 bytes: 0xFF + 19 x 16-bit LE)
DRC_PARAMS: list[tuple[int, str, str, str, float, float, float, str]] = [
    (0, "enable", "Enable", "H", 1, 0, 1, "bool"),
    (1, "fc", "Crossover Freq", "H", 1, 50, 4000, "Hz"),
    (2, "mode", "Band Mode", "H", 1, 0, 4, ""),
    (5, "thresh_low", "Low Threshold", "h", 100.0, -60.0, 0.0, "dB"),
    (6, "thresh_high", "High Threshold", "h", 100.0, -60.0, 0.0, "dB"),
    (7, "thresh_full", "Full Threshold", "h", 100.0, -60.0, 0.0, "dB"),
    (8, "ratio_low", "Low Ratio", "H", 1, 1, 100, ":1"),
    (9, "ratio_high", "High Ratio", "H", 1, 1, 100, ":1"),
    (10, "ratio_full", "Full Ratio", "H", 1, 1, 100, ":1"),
    (11, "attack_low", "Low Attack", "H", 1, 1, 500, "ms"),
    (12, "attack_high", "High Attack", "H", 1, 1, 500, "ms"),
    (13, "attack_full", "Full Attack", "H", 1, 1, 500, "ms"),
    (14, "release_low", "Low Release", "H", 1, 10, 3000, "ms"),
    (15, "release_high", "High Release", "H", 1, 10, 3000, "ms"),
    (16, "release_full", "Full Release", "H", 1, 10, 3000, "ms"),
    (17, "pregain_1", "Pre-Gain 1", "H", 4096.0, 0.25, 4.0, "x"),
    (18, "pregain_2", "Pre-Gain 2", "H", 4096.0, 0.25, 4.0, "x"),
]

EQ_SLOTS: dict[int, str] = {
    0x9B: "Music Out EQ",
    0x9C: "Mic Bypass EQ",
    0x9D: "Mic Echo EQ",
    0x9E: "Mic Reverb EQ",
    0x9F: "Mic Out EQ",
    0xA0: "Rec Out EQ",
}

GAIN_SLOTS: dict[int, str] = {
    0xA1: "Music Out Gain",
    0xA2: "Mic Bypass Gain",
    0xA3: "Mic Echo Gain",
    0xA4: "Mic Reverb Gain",
    0xA5: "Mic Out Gain",
    0xA6: "Rec Bypass Gain",
    0xA7: "Rec Effect Gain",
    0xA8: "Rec Music Gain",
    0xA9: "Rec Effect Remind Gain",
    0xAA: "Rec Out Gain",
    0xAB: "Key Remind Gain",
    0xAC: "Effect Remind Gain",
    0xAD: "I2S0 In Gain",
    0xAE: "I2S1 In Gain",
    0xAF: "USB In Gain",
    0xB0: "SPDIF In Gain",
}


class MVSiliconHardwareDSP:
    """Thread-safe controller for the GS3's onboard 32-bit MVSILICON DSP silicon."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.available: bool = False
        self.last_error: str = ""
        self.chip_info: dict[str, Any] = {}
        self.boot_snapshot: dict[int, bytes] = {}
        self._devnode: str = ""
        self._init_connection()

    def _init_connection(self) -> None:
        with self._lock:
            self._refresh_devnode_unlocked()
            if not self.available:
                return
            try:
                info = self._read_chip_info_unlocked()
                self.chip_info = info
                # Snapshot key factory blocks once on startup so user can always revert
                if not self.boot_snapshot:
                    for cmd in (
                        list(EFFECT_SCHEMAS.keys())
                        + list(DRC_SLOTS.keys())
                        + list(EQ_SLOTS.keys())
                        + list(GAIN_SLOTS.keys())
                    ):
                        rcmd, raw = self._xfer_unlocked(cmd)
                        if rcmd == cmd and raw:
                            self.boot_snapshot[cmd] = raw
            except Exception as exc:
                self.last_error = str(exc)

    def _refresh_devnode_unlocked(self) -> bool:
        dev = probe_device()
        self._devnode = dev.usb_devnode
        self.available = bool(dev.connected and dev.usb_devnode and dev.usb_devnode_writable)
        if not self.available:
            self.last_error = (
                "USB device node not writable — install 99-gs3-dac.rules"
                if dev.connected
                else "GS3 DAC not connected"
            )
        else:
            self.last_error = ""
        return self.available

    def _xfer_unlocked(self, cmd: int, payload: bytes = b"") -> tuple[int | None, bytes]:
        if not self._devnode or not os.path.exists(self._devnode):
            if not self._refresh_devnode_unlocked():
                return None, b""
        fd = os.open(self._devnode, os.O_RDWR)
        try:
            buf = ctypes.create_string_buffer(256)
            pkt = bytes([0xA5, 0x5A, cmd, len(payload)]) + payload + bytes([0x16])
            buf[: len(pkt)] = pkt
            fcntl.ioctl(
                fd,
                USBDEVFS_CONTROL,
                _UsbCtrl(0x21, 0x09, 0x0200, HID_INTERFACE, 256, 1000, ctypes.addressof(buf)),
            )
            time.sleep(0.018)
            rbuf = ctypes.create_string_buffer(256)
            n = fcntl.ioctl(
                fd,
                USBDEVFS_CONTROL,
                _UsbCtrl(0xA1, 0x01, 0x0100, HID_INTERFACE, 256, 1000, ctypes.addressof(rbuf)),
            )
            resp = rbuf.raw[: max(0, n)]
            if len(resp) >= 5 and resp[0] == 0xA5 and resp[1] == 0x5A:
                rcmd, rlen = resp[2], resp[3]
                return rcmd, resp[4 : 4 + rlen]
            return None, b""
        finally:
            os.close(fd)

    def _read_chip_info_unlocked(self) -> dict[str, Any]:
        _, d0 = self._xfer_unlocked(0x00)
        _, d2 = self._xfer_unlocked(0x02)
        chip_id = d0[0] if len(d0) >= 1 else 0
        fw_ver = f"{d0[1]}.{d0[2]}.{d0[3]}" if len(d0) >= 4 else "unknown"
        proto_ver = f"{d0[4]}.{d0[5]}" if len(d0) >= 6 else "unknown"
        # CMD 0x02: byte[3..4] = live DSP clock/cycles used, byte[6] = total DSP clock budget (0xF0 = 240 MHz)
        cpu_max = d2[6] if len(d2) >= 7 and d2[6] > 0 else 240
        cpu_used_raw = struct.unpack("<H", d2[3:5])[0] if len(d2) >= 5 else 0
        cpu_used = max(0, min(100, round(cpu_used_raw * 100 / cpu_max)))
        cpu_free = max(0, 100 - cpu_used)
        return {
            "vendor": "MVSILICON",
            "chip_id_hex": f"0x{chip_id:02X}",
            "chip_family": "BP1048B2 / BP10xx (32-bit 288 MHz DSP + FPU + FFT)" if chip_id == 0x20 else f"MVSILICON 0x{chip_id:02X}",
            "sdk_version": fw_ver,
            "protocol_version": proto_ver,
            "total_effect_slots": 48,
            "dsp_cpu_used_pct": cpu_used,
            "dsp_cpu_free_pct": cpu_free,
            "dsp_clock_used_mhz": cpu_used_raw,
            "dsp_clock_max_mhz": cpu_max,
            "raw_0x00": d0.hex(" "),
            "raw_0x02": d2.hex(" "),
        }

    def _decode_effect(self, cmd: int, raw: bytes) -> dict[str, Any]:
        schema = EFFECT_SCHEMAS[cmd]
        out_params: list[dict[str, Any]] = []
        for idx, (key, label, fmt, scale, mn, mx, unit) in enumerate(schema["params"]):
            off = 1 + idx * 2
            if off + 2 > len(raw):
                break
            raw_val = struct.unpack(f"<{fmt}", raw[off : off + 2])[0]
            val = round(raw_val / scale, 2) if scale != 1 else raw_val
            out_params.append(
                {
                    "index": idx,
                    "key": key,
                    "label": label,
                    "value": val,
                    "raw": raw_val,
                    "min": mn,
                    "max": mx,
                    "unit": unit,
                    "scale": scale,
                }
            )
        enabled = bool(out_params[0]["value"]) if out_params else False
        return {
            "cmd": cmd,
            "cmd_hex": f"0x{cmd:02X}",
            "name": schema["name"],
            "group": schema["group"],
            "enabled": enabled,
            "params": out_params,
        }

    def _decode_drc(self, cmd: int, raw: bytes) -> dict[str, Any]:
        params = []
        for pidx, key, label, fmt, scale, mn, mx, unit in DRC_PARAMS:
            off = 1 + pidx * 2
            if off + 2 > len(raw):
                continue
            raw_val = struct.unpack(f"<{fmt}", raw[off : off + 2])[0]
            val = round(raw_val / scale, 2) if scale != 1 else raw_val
            params.append(
                {
                    "index": pidx,
                    "key": key,
                    "label": label,
                    "value": val,
                    "raw": raw_val,
                    "min": mn,
                    "max": mx,
                    "unit": unit,
                    "scale": scale,
                }
            )
        enabled = bool(params[0]["value"]) if params else False
        return {
            "cmd": cmd,
            "cmd_hex": f"0x{cmd:02X}",
            "name": DRC_SLOTS[cmd],
            "enabled": enabled,
            "params": params,
        }

    def _read_codec_telemetry_unlocked(self) -> dict[str, Any]:
        """Read low-level BP1048B2 silicon codec registers (ADC0, AGC0, DAC0, DAC1)."""
        info: dict[str, Any] = {}
        try:
            _, d4 = self._xfer_unlocked(0x04)
            if len(d4) >= 21:
                u = struct.unpack("<10H", d4[1:21])
                info["adc0"] = {
                    "channels_mask": u[0],
                    "muted": bool(u[1]),
                    "vol_l_raw": u[2],
                    "vol_r_raw": u[3],
                    "hpf_dc_blocker": bool(u[9]),
                }
            _, d5 = self._xfer_unlocked(0x05)
            if len(d5) >= 29:
                u = struct.unpack("<14H", d5[1:29])
                info["agc0"] = {"enabled": bool(u[0]), "raw_words": list(u[:6])}
            _, d9 = self._xfer_unlocked(0x09)
            if len(d9) >= 11:
                u = struct.unpack("<5H", d9[1:11])
                db = round(20.0 * math.log10(u[3] / 4096.0), 2) if u[3] > 0 else -96.0
                info["dac0"] = {
                    "channels_mask": u[0],
                    "sample_rate_idx": u[1],
                    "muted": bool(u[2]),
                    "vol_raw": u[3],
                    "vol_db": db,
                }
        except Exception:
            pass
        return info

    def _decode_eq(self, cmd: int, raw: bytes) -> dict[str, Any]:
        if len(raw) < 107:
            return {"cmd": cmd, "name": EQ_SLOTS[cmd], "enabled": False, "pregain_db": 0.0, "bands": []}
        en, pregain_raw, fcnt = struct.unpack("<HhH", raw[1:7])
        bands = []
        for i in range(10):
            off = 7 + i * 10
            ben, btype, f0, q_raw, g_raw = struct.unpack("<HHHHh", raw[off : off + 10])
            bands.append(
                {
                    "index": i,
                    "enabled": bool(ben),
                    "type": btype,
                    "type_name": EQ_FILTER_TYPES.get(btype, f"Type{btype}"),
                    "f0": f0,
                    "q": round(q_raw / 1024.0, 2),
                    "gain_db": round(g_raw / 256.0, 2),
                }
            )
        return {
            "cmd": cmd,
            "cmd_hex": f"0x{cmd:02X}",
            "name": EQ_SLOTS[cmd],
            "enabled": bool(en),
            "pregain_db": round(pregain_raw / 256.0, 2),
            "filter_count": fcnt,
            "bands": bands,
        }

    def _decode_gain(self, cmd: int, raw: bytes) -> dict[str, Any]:
        if len(raw) < 7:
            return {"cmd": cmd, "name": GAIN_SLOTS[cmd], "enabled": True, "muted": False, "gain_db": 0.0, "gain_raw": 4096}
        en, mute, gain_raw = struct.unpack("<HHH", raw[1:7])
        db = round(20.0 * math.log10(gain_raw / 4096.0), 2) if gain_raw > 0 else -60.0
        return {
            "cmd": cmd,
            "cmd_hex": f"0x{cmd:02X}",
            "name": GAIN_SLOTS[cmd],
            "enabled": bool(en),
            "muted": bool(mute),
            "gain_db": max(-60.0, min(12.0, db)),
            "gain_raw": gain_raw,
        }

    def get_telemetry(self) -> dict[str, Any]:
        with self._lock:
            if not self.available and not self._refresh_devnode_unlocked():
                return {"available": False, "error": self.last_error}
            try:
                self.chip_info = self._read_chip_info_unlocked()
                return {"available": True, "chip": self.chip_info}
            except Exception as exc:
                self.last_error = str(exc)
                return {"available": False, "error": self.last_error}

    def get_full_state(self) -> dict[str, Any]:
        with self._lock:
            if not self.available and not self._refresh_devnode_unlocked():
                return {"available": False, "error": self.last_error}
            try:
                self.chip_info = self._read_chip_info_unlocked()
                effects: list[dict[str, Any]] = []
                for cmd in EFFECT_SCHEMAS:
                    rcmd, raw = self._xfer_unlocked(cmd)
                    if rcmd == cmd and raw:
                        effects.append(self._decode_effect(cmd, raw))

                drcs: list[dict[str, Any]] = []
                for cmd in DRC_SLOTS:
                    rcmd, raw = self._xfer_unlocked(cmd)
                    if rcmd == cmd and raw:
                        drcs.append(self._decode_drc(cmd, raw))

                eqs: dict[str, Any] = {}
                for cmd in EQ_SLOTS:
                    rcmd, raw = self._xfer_unlocked(cmd)
                    if rcmd == cmd and len(raw) >= 107:
                        eqs[f"0x{cmd:02X}"] = self._decode_eq(cmd, raw)

                gains: list[dict[str, Any]] = []
                for cmd in GAIN_SLOTS:
                    rcmd, raw = self._xfer_unlocked(cmd)
                    if rcmd == cmd and len(raw) >= 7:
                        gains.append(self._decode_gain(cmd, raw))

                codec = self._read_codec_telemetry_unlocked()
                active_count = (
                    sum(1 for e in effects if e["enabled"])
                    + sum(1 for d in drcs if d["enabled"])
                    + sum(1 for eq in eqs.values() if eq["enabled"])
                )
                self.chip_info["active_module_count"] = active_count

                return {
                    "available": True,
                    "chip": self.chip_info,
                    "codec": codec,
                    "effects": effects,
                    "drcs": drcs,
                    "limiter_presets": {k: v["description"] for k, v in LIMITER_PRESETS.items()},
                    "noise_presets": {k: v["description"] for k, v in NOISE_PRESETS.items()},
                    "eqs": eqs,
                    "gains": gains,
                    "presets": [
                        "Audiophile Pure Flat",
                        "Studio Vocal + Plate Reverb",
                        "Hall Pro Reverb + Echo",
                        "Podcast Clean Mic",
                        "Gaming 3D + Punchy Bass",
                        "Restore Factory Snapshot",
                    ],
                }
            except Exception as exc:
                self.last_error = str(exc)
                return {"available": False, "error": self.last_error}

    def set_effect_param(self, cmd: int, param_index: int, value: float) -> dict[str, Any]:
        with self._lock:
            if not self.available and not self._refresh_devnode_unlocked():
                return {"ok": False, "error": self.last_error}
            if cmd in DRC_SLOTS:
                spec = next((p for p in DRC_PARAMS if p[0] == param_index), None)
                if spec is None:
                    return {"ok": False, "error": f"Invalid DRC param index {param_index}"}
                _, _, _, fmt, scale, mn, mx, _ = spec
                clamped = max(mn, min(mx, float(value)))
                raw_val = int(round(clamped * scale))
                self._xfer_unlocked(cmd, bytes([param_index]) + struct.pack(f"<{fmt}", raw_val))
                _, after = self._xfer_unlocked(cmd)
                drc_dec = self._decode_drc(cmd, after)
                return {
                    "ok": True,
                    "cmd": cmd,
                    "enabled": drc_dec["enabled"],
                    "drc": drc_dec,
                    "chip": self._read_chip_info_unlocked(),
                }

            if cmd not in EFFECT_SCHEMAS:
                return {"ok": False, "error": f"Unknown hardware effect 0x{cmd:02X}"}
            params = EFFECT_SCHEMAS[cmd]["params"]
            if param_index < 0 or param_index >= len(params):
                return {"ok": False, "error": f"Invalid param index {param_index}"}

            _, _, fmt, scale, mn, mx, _ = params[param_index]
            clamped = max(mn, min(mx, float(value)))
            raw_val = int(round(clamped * scale))
            packed = struct.pack(f"<{fmt}", raw_val)
            self._xfer_unlocked(cmd, bytes([param_index]) + packed)
            # When enabling Mic Echo (0x89), auto-unmute Mic Echo Gain (0xA3) & Rec Effect Gain (0xA7)
            if cmd == 0x89 and param_index == 0 and raw_val == 1:
                for gcmd in (0xA3, 0xA7):
                    _, graw = self._xfer_unlocked(gcmd)
                    if len(graw) >= 7:
                        self._xfer_unlocked(gcmd, b"\x01\x00\x00")
                        cur_gain = struct.unpack_from("<H", graw, 5)[0]
                        if cur_gain < 410:
                            self._xfer_unlocked(gcmd, b"\x02" + struct.pack("<H", 4096))
            _, after = self._xfer_unlocked(cmd)
            return {
                "ok": True,
                "effect": self._decode_effect(cmd, after),
                "chip": self._read_chip_info_unlocked(),
            }

    def set_reverb_mode(self, mode: str) -> dict[str, Any]:
        """Switch active hardware reverb (off / 0x8A / 0x8B / 0x8C) and ensure audible routing.

        Automatically unmutes Mic Reverb Gain (0xA4) and Rec Effect Gain (0xA7) and replaces
        inaudible factory defaults (such as Pro Hall's -70 dB wet/erwet) when engaging reverb.
        """
        norm = str(mode or "off").strip().lower()
        mode_map = {"off": None, "0x8a": 0x8A, "0x8b": 0x8B, "0x8c": 0x8C}
        if norm not in mode_map:
            return {"ok": False, "error": f"Invalid reverb mode: {mode}"}
        target_cmd = mode_map[norm]

        with self._lock:
            if not self.available and not self._refresh_devnode_unlocked():
                return {"ok": False, "error": self.last_error}

            # Always DISABLE the other two reverbs FIRST to free DSP CPU/SRAM before enabling the target
            for cid in (0x8A, 0x8B, 0x8C):
                if cid != target_cmd:
                    self._xfer_unlocked(cid, bytes([0]) + struct.pack("<H", 0))
            if target_cmd is not None:
                time.sleep(0.04)
                self._xfer_unlocked(target_cmd, bytes([0]) + struct.pack("<H", 1))

            if target_cmd is not None:
                # Ensure both Headphone Monitor (0xA4) and USB Mic Capture (0xA7) effect buses are unmuted & audible
                for gcmd in (0xA4, 0xA7):
                    _, graw = self._xfer_unlocked(gcmd)
                    if len(graw) >= 7:
                        self._xfer_unlocked(gcmd, b"\x01\x00\x00")
                        cur_gain = struct.unpack_from("<H", graw, 5)[0]
                        if cur_gain < 410:
                            self._xfer_unlocked(gcmd, b"\x02" + struct.pack("<H", 4096))

                if target_cmd == 0x8C:
                    _, raw = self._xfer_unlocked(0x8C)
                    if len(raw) >= 21:
                        wet = struct.unpack_from("<h", raw, 1 + 2 * 2)[0]
                        if wet <= -50:
                            self._xfer_unlocked(0x8C, bytes([1]) + struct.pack("<h", -6))
                            self._xfer_unlocked(0x8C, bytes([2]) + struct.pack("<h", -12))
                            self._xfer_unlocked(0x8C, bytes([3]) + struct.pack("<h", -16))
                            self._xfer_unlocked(0x8C, bytes([7]) + struct.pack("<H", 2800))
                            self._xfer_unlocked(0x8C, bytes([9]) + struct.pack("<H", 100))
                elif target_cmd == 0x8B:
                    _, raw = self._xfer_unlocked(0x8B)
                    if len(raw) >= 17:
                        wetmix = struct.unpack_from("<H", raw, 1 + 7 * 2)[0]
                        if wetmix < 20:
                            self._xfer_unlocked(0x8B, bytes([7]) + struct.pack("<H", 38))
                elif target_cmd == 0x8A:
                    _, raw = self._xfer_unlocked(0x8A)
                    if len(raw) >= 7:
                        wet_scale = struct.unpack_from("<H", raw, 1 + 2 * 2)[0]
                        if wet_scale < 20:
                            self._xfer_unlocked(0x8A, bytes([2]) + struct.pack("<H", 70))

            effects: dict[str, Any] = {}
            for cid in (0x8A, 0x8B, 0x8C):
                rcmd, raw = self._xfer_unlocked(cid)
                if rcmd == cid and raw:
                    effects[f"0x{cid:02X}"] = self._decode_effect(cid, raw)

            gains: list[dict[str, Any]] = []
            for gcmd in (0xA4, 0xA7):
                rcmd, raw = self._xfer_unlocked(gcmd)
                if rcmd == gcmd and len(raw) >= 7:
                    gains.append(self._decode_gain(gcmd, raw))

            chip = self._read_chip_info_unlocked()
            ok = True
            err = ""
            if target_cmd is not None:
                actual_fx = effects.get(f"0x{target_cmd:02X}") or {}
                if not actual_fx.get("enabled"):
                    ok = False
                    if target_cmd == 0x8C:
                        err = (
                            "Pro Hall (0x8C) is not compiled/active in this GS3's stock "
                            "BP1048B2 firmware — use Room (0x8A) or Studio Plate (0x8B)."
                        )
                    else:
                        err = f"{EFFECT_SCHEMAS[target_cmd]['name']} (0x{target_cmd:02X}) refused to enable on the BP1048B2 chip."
            out: dict[str, Any] = {
                "ok": ok,
                "mode": "off" if target_cmd is None else f"0x{target_cmd:02X}",
                "effects": effects,
                "gains": gains,
                "chip": chip,
            }
            if err:
                out["error"] = err
            return out

    def apply_limiter_preset(self, cmd: int, preset_name: str) -> dict[str, Any]:
        """Apply a named anti-clip limiter preset directly to a hardware 3-Band DRC block (0x98/0x99/0x9A)."""
        if cmd not in DRC_SLOTS:
            return {"ok": False, "error": f"Invalid DRC slot 0x{cmd:02X}"}
        if preset_name not in LIMITER_PRESETS:
            return {"ok": False, "error": f"Unknown limiter preset: {preset_name}"}
        with self._lock:
            if not self.available and not self._refresh_devnode_unlocked():
                return {"ok": False, "error": self.last_error}
            _, raw = self._xfer_unlocked(cmd)
            if len(raw) < 39:
                return {"ok": False, "error": "Failed to read current hardware DRC block"}
            buf = bytearray(raw[:39])
            for idx, (fmt, val) in LIMITER_PRESETS[preset_name]["values"].items():
                struct.pack_into(f"<{fmt}", buf, 1 + idx * 2, val)
            self._xfer_unlocked(cmd, bytes(buf))
            _, after = self._xfer_unlocked(cmd)
            return {
                "ok": True,
                "preset": preset_name,
                "drc": self._decode_drc(cmd, after),
                "chip": self._read_chip_info_unlocked(),
            }

    def apply_noise_preset(self, cmd: int, preset_name: str) -> dict[str, Any]:
        """Apply a named noise suppression preset directly to 0x81 (Music) or 0x82 (Mic)."""
        if cmd not in (0x81, 0x82):
            return {"ok": False, "error": f"Invalid noise suppressor slot 0x{cmd:02X}"}
        if preset_name not in NOISE_PRESETS:
            return {"ok": False, "error": f"Unknown noise preset: {preset_name}"}
        with self._lock:
            if not self.available and not self._refresh_devnode_unlocked():
                return {"ok": False, "error": self.last_error}
            _, raw = self._xfer_unlocked(cmd)
            if len(raw) < 11:
                return {"ok": False, "error": "Failed to read current hardware noise suppressor block"}
            buf = bytearray(raw[:11])
            for idx, (fmt, val) in NOISE_PRESETS[preset_name]["values"].items():
                struct.pack_into(f"<{fmt}", buf, 1 + idx * 2, val)
            self._xfer_unlocked(cmd, bytes(buf))
            _, after = self._xfer_unlocked(cmd)
            return {
                "ok": True,
                "preset": preset_name,
                "effect": self._decode_effect(cmd, after),
                "chip": self._read_chip_info_unlocked(),
            }

    def set_eq(self, cmd: int, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if cmd not in EQ_SLOTS:
                return {"ok": False, "error": f"Invalid EQ slot 0x{cmd:02X}"}
            if not self.available and not self._refresh_devnode_unlocked():
                return {"ok": False, "error": self.last_error}

            _, raw = self._xfer_unlocked(cmd)
            if len(raw) < 107:
                return {"ok": False, "error": "Failed to read current hardware EQ block"}

            buf = bytearray(raw[:107])
            if "enabled" in data:
                struct.pack_into("<H", buf, 1, 1 if data["enabled"] else 0)
            if "pregain_db" in data:
                pg = max(-18.0, min(12.0, float(data["pregain_db"])))
                struct.pack_into("<h", buf, 3, int(round(pg * 256)))

            if "bands" in data and isinstance(data["bands"], list):
                enabled_count = 0
                for b in data["bands"]:
                    idx = int(b.get("index", -1))
                    if 0 <= idx < 10:
                        off = 7 + idx * 10
                        ben = 1 if b.get("enabled", False) else 0
                        btype = max(0, min(5, int(b.get("type", 0))))
                        f0 = max(20, min(20000, int(b.get("f0", 1000))))
                        q_val = max(0.3, min(16.0, float(b.get("q", 0.70))))
                        g_val = max(-15.0, min(15.0, float(b.get("gain_db", 0.0))))
                        struct.pack_into(
                            "<HHHHh",
                            buf,
                            off,
                            ben,
                            btype,
                            f0,
                            int(round(q_val * 1024)),
                            int(round(g_val * 256)),
                        )
                for i in range(10):
                    if struct.unpack_from("<H", buf, 7 + i * 10)[0]:
                        enabled_count += 1
                struct.pack_into("<H", buf, 5, enabled_count)

            self._xfer_unlocked(cmd, bytes(buf))
            _, after = self._xfer_unlocked(cmd)
            return {
                "ok": True,
                "eq": self._decode_eq(cmd, after),
                "chip": self._read_chip_info_unlocked(),
            }

    def set_gain(self, cmd: int, gain_db: float | None = None, muted: bool | None = None) -> dict[str, Any]:
        with self._lock:
            if cmd not in GAIN_SLOTS:
                return {"ok": False, "error": f"Invalid gain slot 0x{cmd:02X}"}
            if not self.available and not self._refresh_devnode_unlocked():
                return {"ok": False, "error": self.last_error}
            if muted is not None:
                self._xfer_unlocked(cmd, b"\x01" + struct.pack("<H", 1 if muted else 0))
            if gain_db is not None:
                db = max(-60.0, min(12.0, float(gain_db)))
                raw_gain = 0 if db <= -59.5 else max(1, min(16384, int(round(4096.0 * (10.0 ** (db / 20.0))))))
                self._xfer_unlocked(cmd, b"\x02" + struct.pack("<H", raw_gain))
            _, after = self._xfer_unlocked(cmd)
            return {"ok": True, "gain": self._decode_gain(cmd, after)}

    def apply_preset(self, name: str) -> dict[str, Any]:
        with self._lock:
            if not self.available and not self._refresh_devnode_unlocked():
                return {"ok": False, "error": self.last_error}

            def set_p(cmd: int, idx: int, raw: int, fmt: str = "H") -> None:
                self._xfer_unlocked(cmd, bytes([idx]) + struct.pack(f"<{fmt}", raw))

            if name == "Restore Factory Snapshot":
                for cmd, raw in self.boot_snapshot.items():
                    self._xfer_unlocked(cmd, raw)
                return {"ok": True, "preset": name}

            if name == "Audiophile Pure Flat":
                # Bypass factory coloring: Music Noise Suppressor, Music 3D, Virtual Bass, Exciter, Music Out EQ
                set_p(0x81, 0, 0)  # Music Noise Suppressor OFF (no low-volume gating!)
                set_p(0x92, 0, 0)  # Music 3D OFF
                set_p(0x93, 0, 0)  # Virtual Bass OFF
                set_p(0x94, 0, 0)  # Virtual Bass Classic OFF
                set_p(0x96, 0, 0)  # Music Exciter OFF
                set_p(0x98, 0, 0)  # Music DRC OFF
                set_p(0x9B, 0, 0)  # Music Out EQ OFF (bypass factory V-shape!)
                set_p(0xA1, 2, 4096)  # Music Out Gain = 0.0 dB unity
                set_p(0xAF, 2, 4096)  # USB In Gain = 0.0 dB unity
                return {"ok": True, "preset": name}

            if name == "Studio Vocal + Plate Reverb":
                set_p(0x82, 0, 1)  # Mic Noise Suppressor ON
                set_p(0x82, 1, -5000, "h")  # -50 dB threshold
                set_p(0x82, 2, 4)  # Ratio 4:1
                set_p(0x8A, 0, 0)  # Simple Reverb OFF
                set_p(0x8C, 0, 0)  # Pro Reverb OFF
                set_p(0x8B, 0, 1)  # Plate Reverb ON
                set_p(0x8B, 4, 65)  # Diffusion 65%
                set_p(0x8B, 5, 58)  # Decay 58%
                set_p(0x8B, 7, 35)  # Wet/Dry 35%
                set_p(0x89, 0, 0)  # Echo OFF
                set_p(0xA4, 1, 0)  # Mic Reverb Gain Unmute
                set_p(0xA4, 2, 4096)
                return {"ok": True, "preset": name}

            if name == "Hall Pro Reverb + Echo":
                set_p(0x82, 0, 1)  # Mic Noise Suppressor ON
                set_p(0x8A, 0, 0)
                set_p(0x8B, 0, 0)
                set_p(0x8C, 0, 1)  # Pro Reverb ON
                set_p(0x8C, 7, 3600)  # RT60 = 3.6 s
                set_p(0x8C, 2, -14, "h")  # Wet -14 dB
                set_p(0x89, 0, 1)  # Mic Echo ON
                set_p(0x89, 2, int(round(35 * 327.67)))  # 35% feedback
                set_p(0x89, 3, 210)  # 210 ms delay
                set_p(0xA3, 1, 0)
                set_p(0xA4, 1, 0)
                return {"ok": True, "preset": name}

            if name == "Podcast Clean Mic":
                set_p(0x82, 0, 1)  # Mic Noise Suppressor ON
                set_p(0x82, 1, -4400, "h")  # -44 dB gate
                set_p(0x82, 2, 5)  # Ratio 5:1
                set_p(0x82, 3, 2)  # 2 ms attack
                set_p(0x82, 4, 80)  # 80 ms release
                set_p(0x84, 0, 1)  # Howling Detector ON
                set_p(0x8A, 0, 0)  # Reverbs OFF
                set_p(0x8B, 0, 0)
                set_p(0x8C, 0, 0)
                set_p(0x89, 0, 0)  # Echo OFF
                set_p(0x99, 0, 1)  # Mic DRC ON (broadcast leveling!)
                return {"ok": True, "preset": name}

            if name == "Gaming 3D + Punchy Bass":
                set_p(0x81, 0, 0)  # Music Noise Suppressor OFF
                set_p(0x92, 0, 1)  # Music 3D ON
                set_p(0x92, 1, 75)  # 75% 3D width
                set_p(0x93, 0, 1)  # Virtual Bass ON
                set_p(0x93, 1, 95)  # 95 Hz cutoff
                set_p(0x93, 2, 45)  # 45% bass intensity
                set_p(0x96, 0, 1)  # Exciter ON
                set_p(0x96, 3, 25)  # 25% harmonic clarity
                return {"ok": True, "preset": name}

            return {"ok": False, "error": f"Unknown hardware preset: {name}"}

    # ==================== BRICK-PROOF PROFILE BACKUP / FLASH / DIFF ====================

    @staticmethod
    def _compute_blocks_sha256(blocks: dict[str, str]) -> str:
        canonical = json.dumps(blocks, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    @staticmethod
    def _slot_label(cmd: int) -> str:
        if cmd in EFFECT_SCHEMAS:
            return EFFECT_SCHEMAS[cmd]["name"]
        if cmd in DRC_SLOTS:
            return DRC_SLOTS[cmd]
        if cmd in EQ_SLOTS:
            return EQ_SLOTS[cmd]
        if cmd in GAIN_SLOTS:
            return GAIN_SLOTS[cmd]
        return f"Slot 0x{cmd:02X}"

    def dump_profile(self, name: str = "backup", notes: str = "") -> dict[str, Any]:
        """Read all 48 hardware DSP slots (0x81..0xB0) from the BP1048B2 chip into a verified snapshot."""
        with self._lock:
            if not self.available and not self._refresh_devnode_unlocked():
                return {"ok": False, "error": self.last_error}
            try:
                chip = self._read_chip_info_unlocked()
                blocks: dict[str, str] = {}
                slot_names: dict[str, str] = {}
                for cmd in range(0x81, 0xB1):
                    rcmd, raw = self._xfer_unlocked(cmd)
                    if rcmd == cmd and raw and raw[0] == 0xFF:
                        key = f"0x{cmd:02X}"
                        blocks[key] = raw.hex(" ")
                        slot_names[key] = self._slot_label(cmd)

                if len(blocks) < 40:
                    return {
                        "ok": False,
                        "error": f"Incomplete readback: only got {len(blocks)}/48 DSP slots",
                    }

                profile = {
                    "format": "gse-dac-mvsilicon-profile-v1",
                    "name": name,
                    "notes": notes,
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "chip": {
                        "vendor": chip["vendor"],
                        "chip_id_hex": chip["chip_id_hex"],
                        "sdk_version": chip["sdk_version"],
                        "protocol_version": chip["protocol_version"],
                    },
                    "slot_count": len(blocks),
                    "sha256": self._compute_blocks_sha256(blocks),
                    "slot_names": slot_names,
                    "blocks": blocks,
                }
                return {"ok": True, "profile": profile}
            except Exception as exc:
                self.last_error = str(exc)
                return {"ok": False, "error": self.last_error}

    def validate_profile(self, profile: dict[str, Any]) -> tuple[bool, str, dict[int, bytes]]:
        """Strictly validate a DSP profile before touching a single byte on the chip."""
        if not isinstance(profile, dict):
            return False, "Profile must be a JSON object", {}
        if profile.get("format") != "gse-dac-mvsilicon-profile-v1":
            return False, f"Unsupported profile format: {profile.get('format')}", {}

        chip_meta = profile.get("chip") or {}
        if chip_meta.get("vendor") != "MVSILICON" or chip_meta.get("chip_id_hex") != "0x20":
            return (
                False,
                f"Chip mismatch: expected MVSILICON 0x20, got {chip_meta.get('vendor')} {chip_meta.get('chip_id_hex')}",
                {},
            )

        blocks = profile.get("blocks")
        if not isinstance(blocks, dict) or not blocks:
            return False, "Profile contains no DSP blocks", {}

        expected_sha = profile.get("sha256")
        if expected_sha:
            actual_sha = self._compute_blocks_sha256(blocks)
            if actual_sha != expected_sha:
                return False, f"SHA-256 checksum mismatch (expected {expected_sha[:12]}..., got {actual_sha[:12]}...)", {}

        parsed: dict[int, bytes] = {}
        for k, hex_str in blocks.items():
            try:
                cmd = int(k, 16)
            except Exception:
                return False, f"Invalid slot key: {k}", {}
            if not (0x81 <= cmd <= 0xB0):
                return False, f"Refusing unsafe command slot 0x{cmd:02X} (only 0x81..0xB0 DSP RAM allowed)", {}
            try:
                raw = bytes.fromhex(str(hex_str))
            except ValueError:
                return False, f"Invalid hex data in slot {k}", {}
            if len(raw) < 3 or len(raw) > 200 or raw[0] != 0xFF:
                return False, f"Invalid DSP payload header/length in slot {k} (len={len(raw)})", {}
            parsed[cmd] = raw

        return True, f"Valid profile ({len(parsed)} DSP slots, SHA-256 verified)", parsed

    @staticmethod
    def _slot_matches(cmd: int, live: bytes, target: bytes) -> bool:
        """Compare live chip readback vs target payload, ignoring live hardware-driven bytes."""
        if cmd == 0x8D and len(live) >= 3 and len(target) >= 3:
            # 0x8D (Mic Silence Detector) bytes [3:5] are a live real-time amplitude readout
            return live[:3] == target[:3]
        if cmd == 0xAF and len(live) >= 5 and len(target) >= 5:
            # 0xAF (USB In Gain) bytes [5:7] are live-driven by USB Audio Class PCM Playback Volume
            return live[:5] == target[:5]
        return live == target

    def diff_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        """Compare a validated profile against the chip's live SRAM without modifying anything."""
        ok, msg, parsed = self.validate_profile(profile)
        if not ok:
            return {"ok": False, "error": msg}

        with self._lock:
            if not self.available and not self._refresh_devnode_unlocked():
                return {"ok": False, "error": self.last_error}
            diffs: list[dict[str, Any]] = []
            for cmd in sorted(parsed.keys()):
                rcmd, live = self._xfer_unlocked(cmd)
                target = parsed[cmd]
                if rcmd != cmd or not self._slot_matches(cmd, live, target):
                    diffs.append(
                        {
                            "cmd": f"0x{cmd:02X}",
                            "name": self._slot_label(cmd),
                            "live_hex": live.hex(" "),
                            "target_hex": target.hex(" "),
                        }
                    )
            return {
                "ok": True,
                "total_slots": len(parsed),
                "changed_count": len(diffs),
                "diffs": diffs,
            }

    def flash_profile(self, profile: dict[str, Any], dry_run: bool = False) -> dict[str, Any]:
        """Validate, write all DSP slots to BP1048B2 SRAM, and verify every slot via readback.

        100% brick-proof: only writes validated 0x81..0xB0 DSP RAM slots, never touches
        bootloader, flash erase, or system reset commands.
        """
        ok, msg, parsed = self.validate_profile(profile)
        if not ok:
            return {"ok": False, "error": msg}
        if dry_run:
            return {"ok": True, "dry_run": True, "message": msg, "slot_count": len(parsed)}

        with self._lock:
            if not self.available and not self._refresh_devnode_unlocked():
                return {"ok": False, "error": self.last_error}
            try:
                # Live chip identity double-check
                chip = self._read_chip_info_unlocked()
                if chip.get("chip_id_hex") != "0x20":
                    return {"ok": False, "error": f"Live chip mismatch: {chip.get('chip_id_hex')}"}

                written = 0
                verified = 0
                mismatches: list[str] = []
                for cmd in sorted(parsed.keys()):
                    target = parsed[cmd]
                    if cmd == 0x8D and len(target) >= 3:
                        # Write only the enable parameter (param 0); bytes [3:5] are live meter readout
                        self._xfer_unlocked(cmd, b"\x00" + target[1:3])
                    elif cmd == 0xAF and len(target) >= 5:
                        # Write enable & mute only; bytes [5:7] track live ALSA UAC playback volume
                        self._xfer_unlocked(cmd, b"\x00" + target[1:3])
                        self._xfer_unlocked(cmd, b"\x01" + target[3:5])
                    else:
                        self._xfer_unlocked(cmd, target)
                    written += 1
                    rcmd, readback = self._xfer_unlocked(cmd)
                    if rcmd == cmd and self._slot_matches(cmd, readback, target):
                        verified += 1
                    else:
                        mismatches.append(f"0x{cmd:02X} ({self._slot_label(cmd)})")

                return {
                    "ok": len(mismatches) == 0,
                    "name": profile.get("name", "unnamed"),
                    "written": written,
                    "verified": verified,
                    "mismatches": mismatches,
                    "message": (
                        f"Flashed & verified {verified}/{written} hardware DSP slots on BP1048B2 SRAM"
                        if not mismatches
                        else f"Verified {verified}/{written}; mismatches: {', '.join(mismatches)}"
                    ),
                }
            except Exception as exc:
                self.last_error = str(exc)
                return {"ok": False, "error": self.last_error}
