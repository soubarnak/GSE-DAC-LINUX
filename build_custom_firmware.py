#!/usr/bin/env python3
"""Build engineered, SHA-256 verified custom hardware DSP firmware profiles for the GS3 (BP1048B2).

Always starts from your verified `profiles/factory_backup.json` so every untouched register
remains 100% factory-accurate and every generated profile passes strict brick-proof validation.
"""

from __future__ import annotations

import copy
import json
import math
import struct
import time
from pathlib import Path
from typing import Any

from gse_dac.mvsilicon import MVSiliconHardwareDSP

ROOT_DIR = Path(__file__).resolve().parent
PROFILES_DIR = ROOT_DIR / "profiles"
FACTORY_BACKUP = PROFILES_DIR / "factory_backup.json"


def _set_words(blocks: dict[str, str], cmd: int, updates: dict[int, tuple[str, int]]) -> None:
    """Update specific 16-bit parameter words inside a 0xFF-prefixed hardware DSP block."""
    key = f"0x{cmd:02X}"
    buf = bytearray(bytes.fromhex(blocks[key]))
    for idx, (fmt, raw_val) in updates.items():
        struct.pack_into(f"<{fmt}", buf, 1 + idx * 2, raw_val)
    blocks[key] = buf.hex(" ")


def _set_gain_db(blocks: dict[str, str], cmd: int, db: float, muted: bool = False) -> None:
    raw = 0 if db <= -59.5 else max(1, min(16384, int(round(4096.0 * (10.0 ** (db / 20.0))))))
    _set_words(blocks, cmd, {0: ("H", 1), 1: ("H", 1 if muted else 0), 2: ("H", raw)})


def _set_eq(
    blocks: dict[str, str],
    cmd: int,
    enabled: bool,
    pregain_db: float,
    bands: list[tuple[bool, int, int, float, float]],
) -> None:
    """Build a 107-byte 10-band hardware parametric EQ block.

    bands: list of (enabled, type_id, freq_hz, q_factor, gain_db), up to 10 entries.
    type_id: 0=PEQ, 1=LowShelf, 2=HighShelf, 3=LowPass, 4=HighPass, 5=BandPass
    """
    buf = bytearray(107)
    buf[0] = 0xFF
    en_count = sum(1 for b in bands[:10] if b[0])
    struct.pack_into("<HhH", buf, 1, 1 if enabled else 0, int(round(pregain_db * 256)), en_count)
    for i in range(10):
        off = 7 + i * 10
        if i < len(bands):
            ben, btype, f0, q, g = bands[i]
            struct.pack_into(
                "<HHHHh",
                buf,
                off,
                1 if ben else 0,
                btype,
                f0,
                int(round(q * 1024)),
                int(round(g * 256)),
            )
        else:
            struct.pack_into("<HHHHh", buf, off, 0, 0, 20000, int(round(0.70 * 1024)), 0)
    blocks[f"0x{cmd:02X}"] = buf.hex(" ")


def _finalize(base: dict[str, Any], name: str, notes: str, blocks: dict[str, str]) -> dict[str, Any]:
    prof = copy.deepcopy(base)
    prof["name"] = name
    prof["notes"] = notes
    prof["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    prof["blocks"] = blocks
    prof["slot_count"] = len(blocks)
    prof["sha256"] = MVSiliconHardwareDSP._compute_blocks_sha256(blocks)
    return prof


def build_all() -> list[Path]:
    if not FACTORY_BACKUP.is_file():
        raise FileNotFoundError(
            f"Missing {FACTORY_BACKUP}. Run `python3 gs3ctl.py backup` first to capture your factory backup!"
        )
    base = json.loads(FACTORY_BACKUP.read_text())
    dsp = MVSiliconHardwareDSP()
    ok, msg, _ = dsp.validate_profile(base)
    if not ok:
        raise ValueError(f"Factory backup failed validation: {msg}")

    outputs: list[tuple[str, dict[str, Any]]] = []

    # ------------------------------------------------------------------
    # 1. FLAGSHIP: custom_expanded_studio_master.json
    # ------------------------------------------------------------------
    b1 = copy.deepcopy(base["blocks"])
    # Music path: clean reference curve + soft peak limiter + subtle harmonic bass/air
    _set_words(b1, 0x81, {0: ("H", 0)})  # Disable harsh -65 dB Music Noise Gate
    _set_words(b1, 0x92, {0: ("H", 0)})  # Music 3D off (clean stereo imaging)
    _set_words(b1, 0x94, {0: ("H", 0)})  # Virtual Bass Classic off
    _set_words(b1, 0x93, {0: ("H", 1), 1: ("H", 70), 2: ("H", 22), 3: ("H", 1)})  # Modern Virtual Bass 70Hz 22%
    _set_words(b1, 0x96, {0: ("H", 1), 1: ("H", 3200), 2: ("H", 100), 3: ("H", 16)})  # Subtle Music Exciter 3.2kHz 16%
    _set_eq(
        b1,
        0x9B,  # Music Out EQ
        enabled=True,
        pregain_db=-1.0,
        bands=[
            (True, 4, 28, 0.70, 0.0),      # Sub-sonic HPF
            (True, 1, 75, 0.70, 2.5),      # Tight sub-bass shelf
            (True, 0, 260, 1.40, -1.2),    # Remove low-mid mud
            (True, 0, 1000, 1.00, 0.5),    # Natural vocal body
            (True, 0, 2800, 1.40, 1.2),    # Restore presence (replaces factory -6 dB scoop!)
            (True, 2, 10000, 0.70, 1.8),   # Smooth studio air
        ],
    )
    # 3-Band Hardware Music Soft Limiter (protects 16-bit DAC against clipping)
    _set_words(
        b1,
        0x98,
        {
            0: ("H", 1),      # Enable
            1: ("H", 250),    # Crossover 250 Hz
            2: ("H", 0),      # Full-band transparent limiter mode
            7: ("h", -350),   # -3.50 dB threshold
            10: ("H", 4),     # Gentle 4:1 ratio
            13: ("H", 8),     # 8 ms attack
            16: ("H", 250),   # 250 ms release
            17: ("H", 4096),  # 1.0x pregain
            18: ("H", 4096),  # 1.0x pregain
        },
    )
    _set_gain_db(b1, 0xA1, -1.5, muted=False)  # Music Out Gain (0xAF tracks live USB volume)

    # Mic path: Noise Suppressor + Anti-Howling + Subtle Studio Plate Reverb + Broadcast EQ + 3-Band Mic DRC
    _set_words(
        b1,
        0x82,
        {0: ("H", 1), 1: ("h", -4600), 2: ("H", 4), 3: ("H", 2), 4: ("H", 90)},
    )
    _set_words(b1, 0x84, {0: ("H", 1), 1: ("H", 1)})  # Howling Detector ON
    _set_words(b1, 0x89, {0: ("H", 0)})  # Echo OFF
    _set_words(b1, 0x8A, {0: ("H", 0)})  # Simple Reverb OFF
    _set_words(b1, 0x8C, {0: ("H", 0), 1: ("h", -6), 2: ("h", -12), 3: ("h", -16), 7: ("H", 2800), 9: ("H", 100)})  # Pro Reverb OFF (audible defaults)
    _set_words(
        b1,
        0x8B,  # Studio Plate Reverb (audible 32% studio polish)
        {
            0: ("H", 1),
            1: ("H", 12000),
            2: ("H", 1),
            3: ("H", 300),
            4: ("H", 58),
            5: ("H", 52),
            6: ("H", 4800),
            7: ("H", 32),
        },
    )
    _set_eq(
        b1,
        0x9F,  # Mic Out EQ
        enabled=True,
        pregain_db=0.0,
        bands=[
            (True, 4, 85, 0.70, 0.0),      # Rumble / breath HPF
            (True, 0, 250, 1.40, -2.0),    # De-mud boxiness
            (True, 0, 3200, 1.30, 2.5),    # Broadcast speech clarity
            (True, 2, 9500, 0.70, 1.5),    # Crisp vocal air
        ],
    )
    _set_words(
        b1,
        0x99,  # Hardware Mic 3-Band DRC (broadcast vocal leveling)
        {
            0: ("H", 1),
            2: ("H", 0),
            7: ("h", -1000),  # -10.0 dB threshold
            10: ("H", 3),     # Smooth 3:1 compression
            13: ("H", 10),    # 10 ms attack
            16: ("H", 180),   # 180 ms release
            17: ("H", 4710),  # +1.2 dB makeup
            18: ("H", 4096),
        },
    )
    _set_gain_db(b1, 0xA4, 0.0, muted=False)  # Mic Reverb Gain unity
    _set_gain_db(b1, 0xA7, 0.0, muted=False)  # Rec Effect Gain unmuted for USB mic capture
    outputs.append(
        (
            "custom_expanded_studio_master.json",
            _finalize(
                base,
                "custom_expanded_studio_master",
                "Flagship expanded BP1048B2 hardware DSP profile: Reference Studio Music EQ + 3-Band Limiter + Virtual Bass + Exciter + Broadcast Mic Noise Suppressor + Howling Detector + Subtle Plate Reverb + Mic DRC",
                b1,
            ),
        )
    )

    # ------------------------------------------------------------------
    # 2. custom_hall_reverb_vocal.json
    # ------------------------------------------------------------------
    b2 = copy.deepcopy(base["blocks"])
    _set_words(b2, 0x81, {0: ("H", 0)})
    _set_words(b2, 0x92, {0: ("H", 0)})
    _set_words(b2, 0x93, {0: ("H", 0)})
    _set_words(b2, 0x94, {0: ("H", 0)})
    _set_words(b2, 0x96, {0: ("H", 0)})
    _set_words(b2, 0x9B, {0: ("H", 0)})  # Pure flat music playback
    _set_gain_db(b2, 0xA1, 0.0)
    _set_words(b2, 0x82, {0: ("H", 1), 1: ("h", -4800), 2: ("H", 4), 3: ("H", 2), 4: ("H", 80)})
    _set_words(b2, 0x84, {0: ("H", 1), 1: ("H", 1)})
    _set_words(b2, 0x8A, {0: ("H", 0)})
    _set_words(b2, 0x8C, {0: ("H", 0), 1: ("h", -6), 2: ("h", -12), 3: ("h", -16), 7: ("H", 2800), 9: ("H", 100)})
    _set_words(
        b2,
        0x8B,  # Big-Hall Studio Plate Reverb (0x8C Pro Hall is inactive in stock GS3 firmware)
        {
            0: ("H", 1),
            1: ("H", 12000),
            2: ("H", 1),
            3: ("H", 420),
            4: ("H", 78),
            5: ("H", 82),
            6: ("H", 4200),
            7: ("H", 48),
        },
    )
    _set_words(
        b2,
        0x89,  # Hardware Mic Echo
        {0: ("H", 1), 1: ("H", 6500), 2: ("H", int(round(28 * 327.67))), 3: ("H", 210)},
    )
    _set_words(b2, 0x99, {0: ("H", 1), 7: ("h", -1000), 10: ("H", 3), 13: ("H", 10), 16: ("H", 180)})
    _set_gain_db(b2, 0xA3, -3.0)
    _set_gain_db(b2, 0xA4, 0.0)
    _set_gain_db(b2, 0xA7, 0.0, muted=False)  # Rec Effect Gain unmuted for USB mic capture
    outputs.append(
        (
            "custom_hall_reverb_vocal.json",
            _finalize(
                base,
                "custom_hall_reverb_vocal",
                "Big-Hall Studio Plate Reverb (0x8B: decay 82%, diffusion 78%, wet 48%) + Hardware Echo (210ms) + Mic Noise Suppressor & DRC + Flat Music",
                b2,
            ),
        )
    )

    # ------------------------------------------------------------------
    # 3. custom_gaming_3d_fps.json
    # ------------------------------------------------------------------
    b3 = copy.deepcopy(base["blocks"])
    _set_words(b3, 0x81, {0: ("H", 0)})
    _set_words(b3, 0x92, {0: ("H", 1), 1: ("H", 85)})  # Wide Hardware Music 3D
    _set_words(b3, 0x93, {0: ("H", 1), 1: ("H", 80), 2: ("H", 20), 3: ("H", 1)})
    _set_words(b3, 0x94, {0: ("H", 0)})
    _set_words(b3, 0x96, {0: ("H", 1), 1: ("H", 2800), 2: ("H", 100), 3: ("H", 22)})
    _set_eq(
        b3,
        0x9B,
        enabled=True,
        pregain_db=-2.0,
        bands=[
            (True, 4, 35, 0.70, 0.0),      # Tight HPF
            (True, 0, 120, 1.20, -2.0),    # Tame explosion boom
            (True, 0, 2500, 1.40, 3.5),    # Footstep crunch
            (True, 0, 4800, 1.50, 4.0),    # Reload / positional cues
            (True, 2, 9500, 0.70, 2.0),    # Spatial air
        ],
    )
    _set_words(b3, 0x98, {0: ("H", 1), 2: ("H", 0), 7: ("h", -400), 10: ("H", 6), 13: ("H", 5), 16: ("H", 200)})
    _set_words(b3, 0x82, {0: ("H", 1), 1: ("h", -4200), 2: ("H", 5), 3: ("H", 2), 4: ("H", 75)})
    _set_words(b3, 0x84, {0: ("H", 1), 1: ("H", 1)})
    _set_words(b3, 0x89, {0: ("H", 0)})
    _set_words(b3, 0x8A, {0: ("H", 0)})
    _set_words(b3, 0x8B, {0: ("H", 0)})
    _set_words(b3, 0x8C, {0: ("H", 0)})
    _set_words(b3, 0x99, {0: ("H", 1), 7: ("h", -900), 10: ("H", 4), 13: ("H", 6), 16: ("H", 140)})
    _set_gain_db(b3, 0xA1, -1.0)
    outputs.append(
        (
            "custom_gaming_3d_fps.json",
            _finalize(
                base,
                "custom_gaming_3d_fps",
                "Hardware Music 3D (85%) + FPS Footstep 10-Band EQ + Soft Peak Limiter + Tight Comms Mic Gate & DRC",
                b3,
            ),
        )
    )

    # ------------------------------------------------------------------
    # 4. custom_audiophile_pure_flat.json
    # ------------------------------------------------------------------
    b4 = copy.deepcopy(base["blocks"])
    for cmd in (0x81, 0x89, 0x8A, 0x8B, 0x8C, 0x92, 0x93, 0x94, 0x96, 0x98, 0x9B):
        _set_words(b4, cmd, {0: ("H", 0)})
    _set_words(b4, 0x82, {0: ("H", 1), 1: ("h", -4800), 2: ("H", 3), 3: ("H", 2), 4: ("H", 80)})
    _set_gain_db(b4, 0xA1, 0.0)
    outputs.append(
        (
            "custom_audiophile_pure_flat.json",
            _finalize(
                base,
                "custom_audiophile_pure_flat",
                "Bit-clean Reference DAC: bypasses factory Music V-EQ, Exciter, Virtual Bass & Music Noise Gate; unity 0.0 dB internal gains",
                b4,
            ),
        )
    )

    # ------------------------------------------------------------------
    # 5. FLAGSHIP MAX SILICON: custom_max_silicon_studio.json
    # ------------------------------------------------------------------
    b5 = copy.deepcopy(base["blocks"])
    # Music Path: Full multiband mastering + sculpted 8-band EQ + Virtual Bass + Exciter + subtle 3D
    _set_words(b5, 0x81, {0: ("H", 0)})  # Disable harsh -65 dB Music Noise Gate
    _set_eq(
        b5,
        0x9B,  # Music Out EQ (8 active bands, pregain -1.0 dB)
        enabled=True,
        pregain_db=-1.0,
        bands=[
            (True, 4, 28, 0.70, 0.0),      # Sub-sonic HPF
            (True, 1, 72, 0.70, 2.5),      # Tight sub-bass shelf
            (True, 0, 250, 1.40, -1.2),    # Clean low-mid mud
            (True, 0, 950, 1.10, 0.5),     # Natural vocal body
            (True, 0, 2800, 1.35, 1.2),    # Presence clarity
            (True, 0, 5500, 2.20, -0.8),   # Anti-sibilance polish
            (True, 2, 10500, 0.70, 1.8),   # Smooth studio air
            (True, 3, 19500, 0.70, 0.0),   # Ultrasonic LPF
        ],
    )
    _set_words(
        b5,
        0x98,  # 3-Band Multiband Anti-Clip Limiter (mode=4, fc=280 Hz)
        {
            0: ("H", 1),
            1: ("H", 280),
            2: ("H", 4),
            5: ("h", -550),   # Low -5.5 dB
            6: ("h", -450),   # High -4.5 dB
            7: ("h", -120),   # Full Brickwall Ceiling -1.2 dB
            8: ("H", 5),
            9: ("H", 4),
            10: ("H", 80),
            11: ("H", 10),
            12: ("H", 6),
            13: ("H", 2),
            14: ("H", 280),
            15: ("H", 180),
            16: ("H", 140),
            17: ("H", 4200),
            18: ("H", 4096),
        },
    )
    _set_words(b5, 0x93, {0: ("H", 1), 1: ("H", 68), 2: ("H", 24), 3: ("H", 1)})  # Enhanced Virtual Bass
    _set_words(b5, 0x94, {0: ("H", 0)})  # Classic Virtual Bass off
    _set_words(b5, 0x96, {0: ("H", 1), 1: ("H", 3400), 2: ("H", 100), 3: ("H", 18)})  # Exciter air
    _set_words(b5, 0x92, {0: ("H", 1), 1: ("H", 28)})  # Subtle 28% Music 3D soundstage
    _set_gain_db(b5, 0xA1, -1.0, muted=False)  # Music Out Gain headroom

    # Mic & Recording Path: Broadcast NS + Howling + Freq Shifter + Plate Reverb + Abbey Road EQ + 3-Band DRCs
    _set_words(
        b5,
        0x82,
        {0: ("H", 1), 1: ("h", -4500), 2: ("H", 4), 3: ("H", 2), 4: ("H", 90)},
    )
    _set_words(b5, 0x84, {0: ("H", 1), 1: ("H", 1)})  # Anti-Howling Detector
    _set_words(b5, 0x83, {0: ("H", 1), 1: ("H", 2)})  # 2 Hz Anti-Feedback Freq Shifter
    _set_words(b5, 0x89, {0: ("H", 0)})
    _set_words(b5, 0x8A, {0: ("H", 0)})
    _set_words(b5, 0x8C, {0: ("H", 0), 1: ("h", -6), 2: ("h", -12), 3: ("h", -16), 7: ("H", 2800), 9: ("H", 100)})  # Pro Reverb OFF (audible defaults)
    _set_words(
        b5,
        0x8B,  # Studio Plate Reverb
        {
            0: ("H", 1),
            1: ("H", 12000),
            2: ("H", 1),
            3: ("H", 300),
            4: ("H", 60),
            5: ("H", 55),
            6: ("H", 4600),
            7: ("H", 38),
        },
    )
    _set_eq(
        b5,
        0x9E,  # Abbey Road Reverb EQ (220 Hz HPF + 6500 Hz LPF)
        enabled=True,
        pregain_db=0.0,
        bands=[
            (True, 4, 220, 0.70, 0.0),
            (True, 3, 6500, 0.70, 0.0),
        ],
    )
    _set_eq(
        b5,
        0x9F,  # Mic Out EQ (broadcast polish)
        enabled=True,
        pregain_db=0.0,
        bands=[
            (True, 4, 85, 0.70, 0.0),
            (True, 0, 240, 1.40, -2.0),
            (True, 0, 1800, 1.20, 1.5),
            (True, 0, 3400, 1.30, 2.5),
            (True, 0, 6500, 2.50, -1.0),
            (True, 2, 10000, 0.70, 1.5),
        ],
    )
    _set_words(
        b5,
        0x99,  # 3-Band Broadcast Vocal Compressor (mode=4, fc=300 Hz)
        {
            0: ("H", 1),
            1: ("H", 300),
            2: ("H", 4),
            5: ("h", -1100),  # Low -11 dB
            6: ("h", -1000),  # High -10 dB
            7: ("h", -200),   # Full ceiling -2.0 dB
            8: ("H", 3),
            9: ("H", 3),
            10: ("H", 40),
            11: ("H", 10),
            12: ("H", 8),
            13: ("H", 2),
            14: ("H", 200),
            15: ("H", 160),
            16: ("H", 120),
            17: ("H", 4500),
            18: ("H", 4096),
        },
    )
    _set_eq(
        b5,
        0xA0,  # Rec Out EQ
        enabled=True,
        pregain_db=0.0,
        bands=[
            (True, 4, 80, 0.70, 0.0),
            (True, 2, 9000, 0.70, 1.0),
        ],
    )
    _set_words(b5, 0x9A, {0: ("H", 0)})  # Keep Rec DRC off so total BP1048B2 DSP stays in optimal 75-88% zone
    _set_gain_db(b5, 0xA4, 0.0, muted=False)  # Mic Reverb Gain unity
    _set_gain_db(b5, 0xA7, 0.0, muted=False)  # Rec Effect Gain unmuted for USB mic capture
    outputs.append(
        (
            "custom_max_silicon_studio.json",
            _finalize(
                base,
                "custom_max_silicon_studio",
                "Max Silicon BP1048B2 studio profile: 8-band Music EQ + 3-Band Multiband Anti-Clip Limiter + Virtual Bass + Exciter + Subtle 3D + Broadcast Mic NS/Howling/FreqShift + Plate Reverb + Abbey Road Reverb EQ + Mic/Rec 3-Band DRCs",
                b5,
            ),
        )
    )

    written_paths: list[Path] = []
    for fname, prof in outputs:
        ok, vmsg, _ = dsp.validate_profile(prof)
        if not ok:
            raise ValueError(f"Generated profile {fname} failed self-validation: {vmsg}")
        p = PROFILES_DIR / fname
        p.write_text(json.dumps(prof, indent=2) + "\n")
        written_paths.append(p)
        print(f"Built & validated: {p.name:38s} sha={prof['sha256'][:12]}  ({vmsg})")
    return written_paths


if __name__ == "__main__":
    build_all()
