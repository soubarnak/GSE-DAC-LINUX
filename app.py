#!/usr/bin/env python3
"""Launch the GSE-DAC (GS3 8888:1234) Linux Control & DSP Dashboard."""

from __future__ import annotations

import argparse
from pathlib import Path

from gse_dac.server import run_server


def main() -> None:
    parser = argparse.ArgumentParser(description="GSE-DAC (GS3 8888:1234) Control & DSP Dashboard")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    args = parser.parse_args()
    run_server(host=args.host, port=args.port, base_dir=Path(__file__).resolve().parent)


if __name__ == "__main__":
    main()
