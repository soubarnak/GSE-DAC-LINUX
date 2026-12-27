"""Real-time audio level metering and diagnostic signal generator for the GS3 DAC."""

from __future__ import annotations

import math
import random
import struct
import subprocess
import threading
import time
from typing import Any


class AudioLevelMeter:
    """Captures stereo PCM from the GS3 monitor node via pw-record and computes live L/R RMS & Peak dBFS."""

    def __init__(self, target_node: str) -> None:
        self.target_node = target_node
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.lock = threading.Lock()
        self.levels: dict[str, Any] = {
            "left_rms_db": -60.0,
            "right_rms_db": -60.0,
            "left_peak_db": -60.0,
            "right_peak_db": -60.0,
            "clip": False,
            "active": False,
        }

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._proc:
            try:
                self._proc.terminate()
            except Exception:
                pass

    def get_levels(self) -> dict[str, Any]:
        with self.lock:
            return dict(self.levels)

    def _run(self) -> None:
        # 48kHz, S16_LE, stereo -> 192000 bytes/sec; read 1920 frames (~40ms = 25 fps)
        frame_bytes = 4
        chunk_frames = 1920
        chunk_bytes = chunk_frames * frame_bytes

        while not self._stop.is_set():
            cmd = [
                "pw-record",
                "--target",
                self.target_node,
                "-P",
                "{ stream.capture.sink = true }",
                "--rate",
                "48000",
                "--channels",
                "2",
                "--format",
                "s16",
                "--raw",
                "-",
            ]
            try:
                self._proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
                with self.lock:
                    self.levels["active"] = True

                assert self._proc.stdout is not None
                while not self._stop.is_set():
                    buf = self._proc.stdout.read(chunk_bytes)
                    if not buf or len(buf) < frame_bytes:
                        break
                    usable = (len(buf) // frame_bytes) * frame_bytes
                    samples = struct.unpack(f"<{usable // 2}h", buf[:usable])
                    n = len(samples) // 2
                    if n == 0:
                        continue

                    sum_l = 0.0
                    sum_r = 0.0
                    peak_l = 0
                    peak_r = 0
                    for i in range(0, len(samples), 2):
                        sl = samples[i]
                        sr = samples[i + 1]
                        al = -sl if sl < 0 else sl
                        ar = -sr if sr < 0 else sr
                        if al > peak_l:
                            peak_l = al
                        if ar > peak_r:
                            peak_r = ar
                        sum_l += sl * sl
                        sum_r += sr * sr

                    rms_l = math.sqrt(sum_l / n) / 32768.0
                    rms_r = math.sqrt(sum_r / n) / 32768.0
                    pk_l = peak_l / 32768.0
                    pk_r = peak_r / 32768.0

                    def to_db(v: float) -> float:
                        if v <= 1e-4:
                            return -60.0
                        return max(-60.0, min(0.0, 20.0 * math.log10(v)))

                    with self.lock:
                        self.levels = {
                            "left_rms_db": round(to_db(rms_l), 1),
                            "right_rms_db": round(to_db(rms_r), 1),
                            "left_peak_db": round(to_db(pk_l), 1),
                            "right_peak_db": round(to_db(pk_r), 1),
                            "clip": peak_l >= 32600 or peak_r >= 32600,
                            "active": True,
                        }
            except Exception:
                pass
            finally:
                with self.lock:
                    self.levels["active"] = False
                if self._proc:
                    try:
                        self._proc.terminate()
                        self._proc.wait(timeout=1.0)
                    except Exception:
                        pass
                    self._proc = None
            if not self._stop.is_set():
                time.sleep(1.5)


class TestToneGenerator:
    """Generates calibrated diagnostic signals (L/R/Stereo sine, sweep, pink/white noise) directly to GS3."""

    def __init__(self, default_target: str) -> None:
        self.default_target = default_target
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.running = False
        self.current_mode = ""

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            if self._proc:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
                self._proc = None
            self.running = False
            self.current_mode = ""

    def play(
        self,
        mode: str = "sine",
        freq: float = 440.0,
        channel: str = "both",
        duration: float = 3.0,
        volume: float = 0.25,
        target: str | None = None,
    ) -> dict[str, Any]:
        self.stop()
        time.sleep(0.05)
        self._stop.clear()
        volume = max(0.02, min(0.8, float(volume)))
        duration = max(0.5, min(15.0, float(duration)))
        freq = max(20.0, min(20000.0, float(freq)))
        sink = target or self.default_target

        self.running = True
        self.current_mode = f"{mode}:{channel}:{int(freq)}Hz"
        self._thread = threading.Thread(
            target=self._generate_and_play,
            args=(mode, freq, channel, duration, volume, sink),
            daemon=True,
        )
        self._thread.start()
        return {"ok": True, "mode": mode, "freq": freq, "channel": channel, "duration": duration}

    def _generate_and_play(
        self,
        mode: str,
        freq: float,
        channel: str,
        duration: float,
        volume: float,
        target: str,
    ) -> None:
        rate = 48000
        total_frames = int(rate * duration)
        fade_frames = int(rate * 0.02)
        amp = int(32767 * volume)

        cmd = [
            "pw-play",
            "--target",
            target,
            "--rate",
            str(rate),
            "--channels",
            "2",
            "--format",
            "s16",
            "--raw",
            "-",
        ]
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
            with self._lock:
                self._proc = proc
            assert proc.stdin is not None

            # Paul Kellet pink noise state
            b0 = b1 = b2 = b3 = b4 = b5 = b6 = 0.0
            phase = 0.0
            block = 2400  # 50ms chunks

            for start in range(0, total_frames, block):
                if self._stop.is_set():
                    break
                end = min(total_frames, start + block)
                buf = bytearray((end - start) * 4)
                pos = 0
                for i in range(start, end):
                    env = 1.0
                    if i < fade_frames:
                        env = i / fade_frames
                    elif i > total_frames - fade_frames:
                        env = (total_frames - i) / fade_frames

                    if mode == "sine":
                        val = math.sin(2.0 * math.pi * freq * i / rate)
                    elif mode == "sweep":
                        t = i / total_frames
                        f_inst = 40.0 * ((16000.0 / 40.0) ** t)
                        phase += 2.0 * math.pi * f_inst / rate
                        val = math.sin(phase)
                    elif mode == "white":
                        val = random.uniform(-1.0, 1.0) * 0.6
                    elif mode == "pink":
                        white = random.uniform(-1.0, 1.0)
                        b0 = 0.99886 * b0 + white * 0.0555179
                        b1 = 0.99332 * b1 + white * 0.0750759
                        b2 = 0.96900 * b2 + white * 0.1538520
                        b3 = 0.86650 * b3 + white * 0.3104856
                        b4 = 0.55000 * b4 + white * 0.5329522
                        b5 = -0.7616 * b5 - white * 0.0168980
                        val = (b0 + b1 + b2 + b3 + b4 + b5 + b6 + white * 0.5362) * 0.11
                        b6 = white * 0.115926
                    else:
                        val = math.sin(2.0 * math.pi * freq * i / rate)

                    sample = max(-32767, min(32767, int(val * amp * env)))
                    l_s = sample if channel in ("both", "left") else 0
                    r_s = sample if channel in ("both", "right") else 0
                    struct.pack_into("<hh", buf, pos, l_s, r_s)
                    pos += 4

                proc.stdin.write(buf)
                proc.stdin.flush()

            proc.stdin.close()
            proc.wait(timeout=2.0)
        except Exception:
            pass
        finally:
            with self._lock:
                self._proc = None
                self.running = False
                self.current_mode = ""
