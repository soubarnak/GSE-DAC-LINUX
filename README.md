# GSE-DAC Studio Control (Linux)

A zero-dependency Linux control dashboard, hardware prober, and real-time 32-bit float PipeWire DSP engine for the **GS3 USB DAC (`8888:1234`, SSS1629A5-class)**.

## Features

- **Direct Hardware Control**: ALSA `PCM Playback Volume` (`0–999`), Mute, stereo `Mic Capture Volume` (`0–3996`), Mic Mute, and `44.1 / 48 kHz` sample rate switching.
- **PipeWire 32-bit Float DSP Engine**:
  - 10-band stereo EQ (`32 Hz` to `16 kHz`, `±12 dB`) with live frequency-response curve and zero-dropout `pw-cli` updates.
  - Master Preamp (`-18 dB` to `+12 dB`) with Auto-Headroom clipping protection.
  - Continuous 2×2 Stereo Soundstage Matrix: Mono (`0%`), Headphone Crossfeed (`70%`), Stereo (`100%`), Mid/Side Widener (`145–160%`), L/R Balance, and L/R Swap.
  - Built-in presets (`Flat`, `Bass Boost`, `Gaming / FPS`, `Vocal Clarity`, `Warm Audiophile`, `Cinema Wide`, `Studio Crossfeed`) + custom user presets.
- **Live Metering & Diagnostics**: Real-time L/R RMS & Peak dBFS meters, clip indicator, live `/proc/asound` stream telemetry, live HID hardware button monitor, and a built-in test signal generator (L/R/Stereo sine, frequency sweep, pink & white noise).
- **Hardware Analysis**: See [CAPABILITIES.md](CAPABILITIES.md) for the full chipset breakdown, USB descriptor findings, and Interface 4 vendor HID notes.

## Quick Start

```bash
# 1. Probe connected GS3 DAC hardware
python3 probe.py

# 2. Launch the web dashboard (http://127.0.0.1:8765)
python3 app.py
```

### Optional: Inspect Unbound Vendor HID Interface 4

```bash
sudo cp 99-gs3-dac.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger
python3 probe.py --probe-if4
```
