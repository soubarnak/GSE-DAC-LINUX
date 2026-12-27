#!/usr/bin/env python3
"""Hardware probe & live MVSILICON on-chip DSP inspector for the GS3 (8888:1234) USB DAC."""

from __future__ import annotations

import argparse
import ctypes
import dataclasses
import fcntl
import json
import os
from pathlib import Path

from gse_dac.hardware import (
    get_alsa_mixer_state,
    parse_stream0,
    probe_device,
)
from gse_dac.mvsilicon import MVSiliconHardwareDSP

USBDEVFS_CONTROL = 0xC0185500


class _UsbCtrlTransfer(ctypes.Structure):
    _fields_ = [
        ("bRequestType", ctypes.c_uint8),
        ("bRequest", ctypes.c_uint8),
        ("wValue", ctypes.c_uint16),
        ("wIndex", ctypes.c_uint16),
        ("wLength", ctypes.c_uint16),
        ("timeout", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


def probe_interface4_descriptor(devnode: str) -> dict[str, object]:
    """Read-only probe of Interface 4's 35-byte HID Report Descriptor via usbdevfs."""
    if not devnode or not Path(devnode).exists():
        return {"ok": False, "reason": "USB device node not found"}
    if not os.access(devnode, os.R_OK | os.W_OK):
        return {
            "ok": False,
            "reason": f"Permission denied on {devnode}. Install 99-gs3-dac.rules to grant user access.",
        }
    try:
        fd = os.open(devnode, os.O_RDWR)
    except OSError as exc:
        return {"ok": False, "reason": str(exc)}

    try:
        buf = ctypes.create_string_buffer(64)
        ctrl = _UsbCtrlTransfer(
            bRequestType=0x81,
            bRequest=0x06,
            wValue=0x2200,
            wIndex=4,
            wLength=35,
            timeout=1000,
            data=ctypes.addressof(buf),
        )
        n = fcntl.ioctl(fd, USBDEVFS_CONTROL, ctrl)
        raw = buf.raw[: max(0, n)]
        return {"ok": True, "bytes": len(raw), "hex": raw.hex(" ")}
    except OSError as exc:
        return {"ok": False, "reason": f"Control transfer failed: {exc}"}
    finally:
        os.close(fd)


def main() -> None:
    parser = argparse.ArgumentParser(description="Probe connected GS3 (8888:1234) USB DAC & MVSILICON DSP")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    parser.add_argument(
        "--probe-if4",
        action="store_true",
        help="Include raw 35-byte HID Report Descriptor from Interface 4",
    )
    args = parser.parse_args()

    dev = probe_device()
    stream = parse_stream0(dev.card_index)
    mixer = get_alsa_mixer_state(dev.card_index)
    hw_dsp = MVSiliconHardwareDSP()
    hw_state = hw_dsp.get_full_state() if hw_dsp.available else {"available": False, "error": hw_dsp.last_error}

    report: dict[str, object] = {
        "device": dataclasses.asdict(dev),
        "stream": stream,
        "mixer": mixer,
        "mvsilicon_hw_dsp": hw_state,
    }
    if args.probe_if4:
        report["interface4_hid_probe"] = probe_interface4_descriptor(dev.usb_devnode)

    if args.json:
        print(json.dumps(report, indent=2))
        return

    print("=== GS3 USB DAC Hardware Probe ===")
    if not dev.connected:
        print("Status: NOT CONNECTED (expected USB ID 8888:1234)")
        return
    print(f"Status:       CONNECTED (ALSA card {dev.card_index}, USB {dev.usb_bus_path})")
    print(f"Identity:     {dev.manufacturer} / {dev.product} (VID:PID {dev.usb_vid}:{dev.usb_pid}, Serial {dev.serial})")
    print(f"USB Link:     USB {dev.bcd_usb}, {dev.speed} Mbps, MaxPower {dev.max_power}")
    print(f"PipeWire:     Sink={dev.sink_name} (id={dev.sink_id}), Source={dev.source_name} (id={dev.source_id})")
    print(f"HID Buttons:  {dev.hid_input_path or 'none'} (readable={dev.hid_input_readable})")
    print(f"USB DevNode:  {dev.usb_devnode} (rw={dev.usb_devnode_writable})")

    print("\nUSB Interfaces:")
    for iface in dev.interfaces:
        print(
            f"  {iface['interface']}  class={iface['class']} sub={iface['subclass']} "
            f"ep={iface['endpoints']}  driver={iface['driver']}"
        )

    print("\nAudio Stream:")
    pb = stream["playback"]
    cp = stream["capture"]
    print(
        f"  Playback: {pb['status']} | {pb['format']} {pb['channels']}ch "
        f"| Rates: {pb['rates']} Hz | Momentary: {pb['momentary_freq']} Hz"
    )
    print(
        f"  Capture:  {cp['status']} | {cp['format']} {cp['channels']}ch "
        f"| Rates: {cp['rates']} Hz"
    )

    print("\nHardware ALSA Mixer:")
    print(
        f"  PCM Playback: {mixer['playback_volume_pct']}% ({mixer['playback_volume']}/{mixer['playback_volume_max']}) "
        f"Muted={mixer['playback_muted']}"
    )
    print(
        f"  Mic Capture:  {mixer['mic_volume_pct']}% ({mixer['mic_volume']}/{mixer['mic_volume_max']}) "
        f"Muted={mixer['mic_muted']}"
    )

    print("\nOn-Chip MVSILICON Hardware DSP (Interface 4 ACPWorkbench):")
    if hw_state.get("available"):
        chip = hw_state["chip"]
        print(f"  Chip:       {chip['vendor']} {chip['chip_family']} (ID={chip['chip_id_hex']}, SDK v{chip['sdk_version']})")
        print(f"  DSP Load:   {chip['dsp_cpu_used_pct']}% used / {chip['dsp_cpu_free_pct']}% free headroom")
        active_fx = [fx["name"] for fx in hw_state["effects"] if fx["enabled"]]
        active_eqs = [eq["name"] for eq in hw_state["eqs"].values() if eq["enabled"]]
        active_drcs = [d["name"] for d in hw_state["drcs"] if d["enabled"]]
        print(f"  Active FX:  {', '.join(active_fx) or 'None'}")
        print(f"  Active EQs: {', '.join(active_eqs) or 'None'}")
        print(f"  Active DRC: {', '.join(active_drcs) or 'None'}")
    else:
        print(f"  Unavailable: {hw_state.get('error')}")

    if args.probe_if4:
        print("\nInterface 4 Vendor HID Descriptor:")
        print(" ", report["interface4_hid_probe"])


if __name__ == "__main__":
    main()
