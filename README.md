# GSE-DAC Hardware DSP Console (Linux)

A zero-dependency Linux hardware DSP controller, prober, and studio dashboard for the **GS3 USB DAC (`8888:1234`)**, powered by an onboard **32-bit MVSILICON BP1048B2 Audio DSP** (`288 MHz`, FPU, hardware FFT, 48 live hardware DSP modules).

## What It Controls Directly on the Chip (0% Host CPU)

Communicates live with the GS3's MVSILICON silicon over USB Interface 4 (ACPWorkbench HID protocol):
- **Hardware Noise Suppression & Anti-Feedback**: `Music Noise Suppressor (0x81)`, `Mic Noise Suppressor (0x82)`, `Mic Howling Detector (0x84)`, `Mic Freq Shifter (0x83)`, `Mic Silence Detector (0x8D)`.
- **3 Hardware Reverb Engines + Echo + Chorus**: `Mic Reverb (0x8A)`, `Mic Plate Reverb (0x8B)`, `Mic Pro Reverb (0x8C)` (16 parameters including RT60, ER, damping, pre-delay), `Mic Echo (0x89)`, `Guitar Chorus (0x91)`.
- **Hardware Music & Voice FX**: `Music 3D Surround (0x92)`, `Music Virtual Bass (0x93)`, `Virtual Bass Classic (0x94)`, `Music Exciter (0x96)`, `Music Voice Cut (0x8F)`, `Mic Auto-Tune (0x86)`, `Mic Voice Changer / Pro (0x87/0x88)`, `Mic Pitch Shifter (0x85)`.
- **6× Hardware 10-Band Parametric EQs**: `Music Out EQ (0x9B)`, `Mic Bypass EQ (0x9C)`, `Mic Echo EQ (0x9D)`, `Mic Reverb EQ (0x9E)`, `Mic Out EQ (0x9F)`, `Rec Out EQ (0xA0)` + **3× Hardware 3-Band DRCs**.
- **16-Channel Internal Hardware Mixer (`0xA1`–`0xB0`)**: Q4.12 dB gains and mutes for Music, Mic, Reverb, Echo, Recording, USB, I²S, and SPDIF buses.
- **Hardware Scene Presets**: `Audiophile Pure Flat` (bypasses factory V-curve EQ & music noise gate), `Studio Vocal + Plate Reverb`, `Hall Pro Reverb + Echo`, `Podcast Clean Mic`, `Gaming 3D + Punchy Bass`, and `Restore Factory Snapshot`.
- **Direct ALSA Mixer, Live VU Meters, HID Button Log & Diagnostic Test Signals** (plus an optional host-side PipeWire DSP tab kept bypassed by default).

## Quick Start

```bash
# 1. Install the udev rule once to unlock USB Interface 4 + auto-boot on plug-in
sudo cp 99-gs3-dac.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger

# 2. Take a verified 48-module factory backup of your GS3 chip
python3 gs3ctl.py backup

# 3. Launch and open the web dashboard at http://127.0.0.1:8765
./launch.sh                  # Foreground + auto-open browser (or: python3 app.py)
./launch.sh --bg             # Run in background (logs & PID in /tmp)
./launch.sh --stop           # Stop a running console instance
```

### Brick-Proof Profile CLI (`gs3ctl.py`)

```bash
python3 gs3ctl.py backup [name.json]       # Dump all 48 live DSP modules with SHA-256 checksum
python3 gs3ctl.py list                     # List saved profiles & active auto-boot target
python3 gs3ctl.py diff <profile.json>      # Compare saved profile against live BP1048B2 SRAM
python3 gs3ctl.py flash <profile.json>     # Validate, flash to chip SRAM & readback-verify
python3 gs3ctl.py restore                  # Restore profiles/factory_backup.json
python3 gs3ctl.py set-autoboot <file|off>  # Auto-load profile whenever GS3 is plugged in
```

See [CAPABILITIES.md](CAPABILITIES.md) for the complete hardware reverse-engineering breakdown and hardware DSP upgrade comparison.
