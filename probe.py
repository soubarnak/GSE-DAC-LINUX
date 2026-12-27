#!/usr/bin/env python3
"""Hardware probe & optional Interface 4 vendor HID descriptor inspector for the GS3 (8888:1234) USB DAC."""

from __future__ import annotations

import argparse
import ctypes
import dataclasses
import fcntl
import json
import os
import struct
from pathlib import Path

from gse_dac.hardware import (
    get_alsa_mixer_state,
    parse_stream0,
    probe_device,
)

# Linux usbdevfs ioctl for control transfer (USBDEVFS_CONTROL)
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
    """Read-only probe of Interface 4's 35-byte HID Report Descriptor via usbdevfs.

    Requires read/write access to /dev/bus/usb/BBB/DDD (granted via 99-gs3-dac.rules).
    """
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
        # GET_DESCRIPTOR (0x06) for HID Report Descriptor (0x2200) on Interface 4 (wIndex=4)
        ctrl = _UsbCtrlTransfer(
            bRequestType=0x81,  # Device-to-host | Standard | Interface
            bRequest=0x06,      # GET_DESCRIPTOR
            wValue=0x2200,      # HID Report Descriptor
            wIndex=4,           # Interface 4
            wLength=35,
            timeout=1000,
            data=ctypes.addressof(buf),
        )
        n = fcntl.ioctl(fd, USBDEVFS_CONTROL, ctrl)
        raw = buf.raw[: max(0, n)]
        return {
            "ok": True,
            "bytes": len(raw),
            "hex": raw.hex(" "),
        }
    except OSError as exc:
        return {"ok": False, "reason": f"Control transfer failed: {exc}"}
    finally:
        os.close(fd)


def main() -> None:
    parser = argparse.ArgumentParser(description="Probe connected GS3 (8888:1234) USB DAC")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    parser.add_argument(
        "--probe-if4",
        action="store_true",
        help="Attempt read-only HID Report Descriptor fetch on unbound Interface 4",
    )
    args = parser.parse_args()

    dev = probe_device()
    stream = parse_stream0(dev.card_index)
    mixer = get_alsa_mixer_state(dev.card_index)
    report: dict[str, object] = {
        "device": dataclasses.asdict(dev),
        "stream": stream,
        "mixer": mixer,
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
    if args.probe_if4:
        print("\nInterface 4 Vendor HID Probe:")
        print(" ", report["interface4_hid_probe"])


if __name__ == "__main__":
    main()
