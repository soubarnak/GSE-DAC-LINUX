# GS3 USB DAC (`8888:1234`) — Hardware Reverse-Engineering & Capability Analysis

## 1. Major Discovery: Real 32-Bit MVSILICON Hardware DSP Inside!

While many generic GS3 dongles online use low-end 8051-based SSS1629A5 chips, **directly probing USB String Descriptor 4 and HID Interface 4 on your unit proved it is a completely different, far more powerful processor**:

| Property | Live Hardware Probe Result |
| :--- | :--- |
| **USB VID:PID / Serial** | `8888:1234` / `20180508` (`GS3`) |
| **Hidden String Descriptor 4** | **`MVSILICON`** (Shanghai Mountain View Silicon) |
| **Chip ID (`CMD 0x00`)** | **`0x20`** — **MVSILICON BP1048B2 / BP10xx** (SDK `v2.1.0`, Protocol `v1.2`) |
| **Processor Silicon Specs** | **32-bit Andes RISC + DSP core @ up to 288 MHz**, integrated **Hardware FPU**, dedicated **Hardware FFT/IFFT accelerator** (1024-pt complex / 2048-pt real), **320 KB SRAM**, 32 KB I/D Cache, 2 MB Flash |
| **Live DSP CPU Headroom (`CMD 0x02`)** | ~14–17% used / **~83–86% free DSP headroom** |
| **Control Protocol (Interface 4)** | **MVSILICON ACPWorkbench** over Vendor HID (`Usage Page 0xFF00`, 256-byte Output/Input reports, frame `0xA5 0x5A <cmd> <len> <payload...> 0x16`) |
| **USB Audio Link** | USB `1.10` Full Speed (`12 Mbps`), UAC 1.0, `S16_LE`, 2-ch Playback (`44.1 / 48 kHz`) + 2-ch Stereo Mic Capture (`44.1 / 48 kHz`) |

---

## 2. All 48 Live On-Chip Hardware DSP Modules (`0x81`–`0xB0`)

Enumerated live from the silicon via `CMD 0x80` (`count = 48`). **All of these run 100% in hardware on the BP1048B2 silicon with 0% host CPU usage:**

### Hardware Noise Suppression & Anti-Feedback
- `0x81` **Music Noise Suppressor** *(active by default at `-65 dB` — disabling it eliminates low-volume gating!)*
- `0x82` **Mic Noise Suppressor** *(active by default at `-45 dB`, adjustable Threshold `-90..0 dB`, Ratio `1..1000:1`, Attack/Release ms)*
- `0x83` **Mic Freq Shifter** *(anti-howling frequency shifter)*
- `0x84` **Mic Howling Detector** *(hardware feedback/howling suppressor)*
- `0x8D` **Mic Silence Detector** *(active by default)*

### Hardware Reverbs, Echo & Modulation
- `0x8A` **Mic Reverb** *(Dry, Wet, Stereo Width, Room Size, Damping, Mono)*
- `0x8B` **Mic Plate Reverb** *(High-Cut Hz, Modulation, Pre-Delay, Diffusion, Decay, HF Damping Hz, Wet/Dry Mix)*
- `0x8C` **Mic Pro Reverb** *(16-parameter studio reverb: Dry/Wet/ER Wet dB, ER Factor/Width/to-Late, RT60 up to 15s, Pre-Delay, Width, Wander, Spin, Input/Damp/Bass/Output LPFs, Bass Boost)*
- `0x89` **Mic Echo** *(LPF Cutoff Hz, Q1.15 Feedback %, Delay Time ms)*
- `0x91` **Guitar Chorus** *(Delay, Mod Depth, Mod Rate Hz, Feedback, Dry/Wet)*

### Hardware Music & Spatial Processors
- `0x92` **Music 3D Surround** *(0–100% intensity)*
- `0x93` **Music Virtual Bass** *(harmonic sub-bass synthesizer: Cutoff Hz, Intensity, Enhanced mode)*
- `0x94` **Music Virtual Bass Classic** *(active by default at `75 Hz`)*
- `0x96` **Music Exciter** *(active by default at `1000 Hz`, 30% harmonic wet)*
- `0x8F` **Music Voice Cut** & `0x90` **Music Voice Remove** *(hardware vocal remover)*
- `0x8E` **Music Pitch Shifter Pro**, `0x95` **Music Delay**, `0x97` **Music Phase Invert**

### Hardware Vocal & Pitch Effects
- `0x85` **Mic Pitch Shifter**, `0x86` **Mic Auto-Tune**, `0x87` **Mic Voice Changer**, `0x88` **Mic Voice Changer Pro**

### 6× Hardware 10-Band Parametric EQs & 3× Hardware 3-Band DRCs
- **Parametric EQs (10 biquads each, PEQ / LowShelf / HighShelf / LowPass / HighPass / BandPass, Q6.10 Q-factor, Q8.8 dB gain)**:
  - `0x9B` **Music Out EQ** *(factory-enabled with a heavy V-curve: `-6 dB @ 3 kHz`, `+5.2 dB @ 8 kHz`, `+3 dB LowShelf @ 120 Hz`!)*
  - `0x9C` **Mic Bypass EQ**, `0x9D` **Mic Echo EQ**, `0x9E` **Mic Reverb EQ**, `0x9F` **Mic Out EQ**, `0xA0` **Rec Out EQ**
- **3-Band Dynamic Range Compressors**: `0x98` **Music DRC**, `0x99` **Mic DRC**, `0x9A` **Rec DRC**

### 16-Channel Internal Hardware Mixer (`0xA1`–`0xB0`, Q4.12 Gain + Mute)
- `Music Out Gain`, `Mic Bypass Gain`, `Mic Echo Gain`, `Mic Reverb Gain`, `Mic Out Gain`, `Rec Bypass Gain`, `Rec Effect Gain`, `Rec Music Gain`, `Rec Effect Remind Gain`, `Rec Out Gain`, `Key Remind Gain`, `Effect Remind Gain`, `I2S0 In Gain`, `I2S1 In Gain`, `USB In Gain`, `SPDIF In Gain`.

---

## 3. Honest Limits of the Stock GS3 Firmware vs. Hardware Upgrade Options

### What the GS3 Hardware Can vs. Cannot Do (Without Flashing Custom Firmware)
1. **Reverb Routing**: The 3 hardware Reverb engines (`Mic Reverb`, `Plate Reverb`, `Pro Reverb`) and `Mic Echo` are wired in the **Microphone / Monitoring / Recording** graph in the GS3's stock firmware — they process your mic input in pure hardware, not the USB music playback bus.
2. **Noise Cancellation Type**: `Mic Noise Suppressor` (`0x82`) and `Music Noise Suppressor` (`0x81`) are **real-time hardware downward expanders / noise gates** (excellent for silencing room hiss/fan floor between phrases, plus `Howling Detector` for feedback). They are *not* dual-mic beamforming or deep-learning AI voice isolation (which separates a barking dog/keyboard *during* speech).
3. **Volatility**: Live ACPWorkbench HID updates live in the BP1048B2's **SRAM** (safe and instant; unplugging reverts to factory flash defaults).
4. **Audio Resolution Ceiling**: Stock USB descriptors are UAC 1.0 (`16-bit / 48 kHz`).

### Hardware Upgrade Paths (If You Want More On-Chip Hardware DSP)

| Target Hardware | On-Chip Processor | What It Unlocks Over GS3 | Best For |
| :--- | :--- | :--- | :--- |
| **Analog Devices ADAU1701 / ADAU1452 (SigmaDSP)** | 28/56-bit fixed-point audio DSP (`SigmaStudio` graphical flow) | Build any custom audio graph (reverb/delay on *any* bus, multiband crossovers, dynamic EQ, persistent I²C EEPROM boot) | DIY hardware DSP boxes, active speakers, custom DAC+DSP boards |
| **XMOS XU316 (xCORE.ai)** | 16-core deterministic RISC + Vector/AI unit | **UAC 2.0 32-bit/384 kHz**, hardware multi-mic beamforming & **true on-chip AI/neural noise cancellation**, custom C firmware | Audiophile USB-C DAC + hardware AI ENC |
| **Teensy 4.0 / 4.1 + Audio Shield (SGTL5000)** | ARM Cortex-M7 @ **600 MHz** (FPU + DSP) | Open-source C++ USB Audio + real-time Freeverb/plate reverb, spectral noise reduction, full custom firmware via Arduino/PlatformIO | Rapid open-source programmable hardware audio DSP |
| **MVSILICON BP1048B2 Dev Board + SDK** | Same silicon as your GS3 (`288 MHz` + FFT) | Recompile the FreeRTOS C SDK to reroute hardware Pro Reverb onto the Music bus & enable single-mic spectral NS/AEC using the hardware FFT engine | Hacking deeper on the exact same chip family |
| **Off-the-Shelf Hardware-DSP Interfaces** *(RØDECaster Duo, Audient EVO / Yamaha ZG01, Creative Sound Blaster G6/X4)* | Dedicated DSP/SHARC/SB-Axx1 | Plug-and-play hardware studio reverb, compressor, noise gate/ENC, 24-bit/96–384 kHz | Turnkey broadcast / gaming / studio use without firmware dev |
