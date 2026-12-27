# GS3 USB DAC (`8888:1234`) — Hardware Probe & Capability Analysis

## 1. Live Hardware Probe Summary

| Property | Probed Value |
| :--- | :--- |
| **USB VID:PID** | `8888:1234` (Generic / Plextone GS3 firmware ID) |
| **Manufacturer / Product / Serial** | `GS3` / `GS3` / `20180508` |
| **Controller / Chipset** | **Solid State System (3S) SSS1629 / SSS1629A5-class** single-chip USB Audio DSP |
| **USB Link** | USB `1.10`, Full Speed (`12 Mbps`), Bus Powered, `MaxPower 32 mA` |
| **Audio Class** | USB Audio Class 1.0 (`bcdADC 1.00`), Adaptive Isochronous |
| **Playback (EP `0x05` OUT)** | `S16_LE` (16-bit), 2 ch (`FL, FR`), Discrete rates: `44100 Hz`, `48000 Hz`, max packet `192 B` |
| **Capture (EP `0x84` IN)** | `S16_LE` (16-bit), 2 ch (`FL, FR` stereo mic ADC), Discrete rates: `44100 Hz`, `48000 Hz` |
| **ALSA Hardware Controls** | `PCM Playback Volume` (`0..999`), `PCM Playback Switch`, `Mic Capture Volume` (`0..3996`), `Mic Capture Switch` |
| **USB Interfaces (5 total)** | `IF 0`: Audio Control (`snd-usb-audio`)<br>`IF 1`: Audio Playback (`snd-usb-audio`)<br>`IF 2`: Audio Capture (`snd-usb-audio`)<br>`IF 3`: HID Consumer Control (`usbhid` → `/dev/input/event3`, 33-byte descriptor)<br>`IF 4`: **HID Vendor Control (`unbound`, 0 endpoints, 35-byte descriptor)** |

---

## 2. What the Controller & Chipset Are Capable Of

### Native Hardware Capabilities (SSS1629A5-class Silicon)
1. **16-bit / 48 kHz Stereo Delta-Sigma DAC & Stereo ADC**:
   - Note that the microphone input is a **2-channel stereo ADC** (`FL, FR`) with up to **+15.60 dB** hardware gain (`0..3996`), not just mono.
   - Adaptive isochronous USB streaming at 44.1 kHz or 48 kHz (`192 bytes/ms` = 48 samples × 2 ch × 2 bytes).
2. **HID Consumer Control Buttons (Interface 3)**:
   - Decoded 33-byte HID Report Descriptor (`Usage Page: Consumer Devices 0x0C`) maps 8 hardware controls:
     `Volume+`, `Volume-`, `Next Track`, `Previous Track`, `Mute`, `Fast Forward`, `Play/Pause`, `Stop`.
   - Exposed cleanly on Linux at `/dev/input/event3` (readable by members of the `input` group without root).
3. **Hidden Vendor HID Interface (Interface 4 — 35-byte Report Descriptor, 0 Endpoints)**:
   - On the SSS1629 family, a 0-endpoint HID interface uses EP0 `GET_REPORT` / `SET_REPORT` Feature requests for **external I²C EEPROM (24C02–24C16) & internal DSP/EQ register access** (custom VID/PID, default gains, mic AGC, 5-band hardware EQ coefficients, LED modes, and button remapping).
   - Linux's `usbhid` driver skips HID interfaces with `bNumEndpoints == 0`, which is why `3-1:1.4` shows `driver=unbound`.
   - By installing [`99-gs3-dac.rules`](99-gs3-dac.rules) and running `python3 probe.py --probe-if4`, you can safely read Interface 4's 35-byte HID Report Descriptor from userspace without root.

### Hardware Ceilings & Firmware Quirks
- **Hard 16-bit / 48 kHz ceiling**: USB 1.1 Full Speed (`12 Mbps`) and UAC 1.0 descriptors lock the silicon to `S16_LE` at `44.1 kHz` / `48 kHz`. True 24-bit/96 kHz+ cannot be unlocked in software because the silicon's DAC/USB framing is fixed.
- **UAC Volume Descriptor Quirk**: `PCM Playback Volume` reports `0..999` with `dBmin=0.00 dB, dBmax=3.90 dB` (because UAC encodes dB in `1/256 dB` units and `999 / 256 ≈ 3.90 dB`). Volume scaling in PipeWire compensates for this, while direct ALSA control lets you set the exact hardware register `0..999`.

---

## 3. Bringing More Capabilities to the GS3 DAC on Linux

Instead of being limited to the chip's fixed onboard presets and 5-band EQ, **GSE-DAC Studio Console** pairs direct ALSA hardware control with a **PipeWire 32-bit float real-time DSP filter-chain** (`GS3 DAC Studio DSP`) targeting the GS3 hardware sink:

| Capability | Stock GS3 Hardware | With GSE-DAC Studio DSP |
| :--- | :--- | :--- |
| **Equalizer** | Fixed onboard presets (5-band DSP) | **10-band stereo parametric/graphic EQ** (`32 Hz – 16 kHz`, ±12 dB, live zero-dropout updates) |
| **Processing Precision** | 16-bit fixed | **32-bit float internal DSP** before output to 16-bit DAC |
| **Headroom / Anti-Clip** | None | **Master Preamp (-18..+12 dB) + Auto-Headroom** |
| **Soundstage / Spatial** | Single on/off "7.1" button | **Continuous 2×2 Spatial Matrix**: Mono (`0%`), Headphone Crossfeed (`55–80%`), Stereo (`100%`), Mid/Side Widener (`101–160%`) |
| **Channel Routing** | Fixed L/R | **L/R Balance + Instant L/R Channel Swap** |
| **Presets** | Not user-editable on Linux | **7 Studio Presets + Custom Saved Presets** (`presets.json`) |
| **Live Telemetry & Metering** | None | **Real-time L/R RMS & Peak dBFS Meters + Clip LED + Live USB Stream Rate** |
| **Diagnostics** | None | **Built-in L/R/Stereo Sine, Log Frequency Sweep, Pink & White Noise Generator** |
| **Hardware Buttons** | OS media keys only | **Live HID Button Event Monitor** (`/dev/input/event3`) |
| **Vendor HID (IF 4)** | Unbound / invisible | **Userspace Descriptor Prober** (`probe.py --probe-if4`) + udev rule |
