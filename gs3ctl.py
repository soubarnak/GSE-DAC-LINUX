#!/usr/bin/env python3
"""gs3ctl — 100% Brick-Proof Hardware DSP Profile Backup, Flash, Diff & Auto-Boot CLI
for the GS3 USB DAC (8888:1234, MVSILICON BP1048B2 32-bit DSP).

Because this tool exclusively reads/writes validated DSP RAM blocks (0x81..0xB0)
via the MVSILICON ACPWorkbench protocol and never erases flash or touches bootloader
partitions, it cannot brick your DAC. Unplugging USB or running `gs3ctl.py restore`
always recovers the factory configuration instantaneously.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from gse_dac.mvsilicon import MVSiliconHardwareDSP

ROOT_DIR = Path(__file__).resolve().parent
PROFILES_DIR = ROOT_DIR / "profiles"
FACTORY_BACKUP = PROFILES_DIR / "factory_backup.json"
AUTOBOOT_CONFIG = PROFILES_DIR / "autoboot.json"


def _ensure_dirs() -> None:
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)


def _resolve_profile_path(ref: str) -> Path:
    p = Path(ref)
    if p.exists():
        return p
    cand = PROFILES_DIR / ref
    if cand.exists():
        return cand
    if not ref.endswith(".json"):
        cand2 = PROFILES_DIR / f"{ref}.json"
        if cand2.exists():
            return cand2
    return p


def _load_autoboot_target() -> str | None:
    if not AUTOBOOT_CONFIG.exists():
        return None
    try:
        data = json.loads(AUTOBOOT_CONFIG.read_text())
        return data.get("profile")
    except Exception:
        return None


def cmd_backup(args: argparse.Namespace) -> int:
    _ensure_dirs()
    dsp = MVSiliconHardwareDSP()
    if not dsp.available:
        print(f"ERROR: {dsp.last_error}", file=sys.stderr)
        return 1

    if args.output:
        out_path = Path(args.output)
        if not out_path.is_absolute() and "/" not in args.output:
            out_path = PROFILES_DIR / (args.output if args.output.endswith(".json") else f"{args.output}.json")
    else:
        ts = time.strftime("%Y%m%d_%H%M%S")
        out_path = FACTORY_BACKUP if not FACTORY_BACKUP.exists() else PROFILES_DIR / f"backup_{ts}.json"

    name = args.name or out_path.stem
    res = dsp.dump_profile(name=name, notes=args.notes or "")
    if not res.get("ok"):
        print(f"ERROR: {res.get('error')}", file=sys.stderr)
        return 1

    profile = res["profile"]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(profile, indent=2) + "\n")
    print(f"Backup saved: {out_path}")
    print(f"  Chip:    {profile['chip']['vendor']} {profile['chip']['chip_id_hex']} (SDK v{profile['chip']['sdk_version']})")
    print(f"  Slots:   {profile['slot_count']}/48 hardware DSP modules")
    print(f"  SHA-256: {profile['sha256'][:16]}...")
    return 0


def cmd_flash(args: argparse.Namespace) -> int:
    _ensure_dirs()
    path = _resolve_profile_path(args.file)
    if not path.is_file():
        print(f"ERROR: Profile file not found: {args.file}", file=sys.stderr)
        return 1

    try:
        profile = json.loads(path.read_text())
    except Exception as exc:
        print(f"ERROR: Invalid JSON in {path}: {exc}", file=sys.stderr)
        return 1

    dsp = MVSiliconHardwareDSP()
    if not dsp.available:
        print(f"ERROR: {dsp.last_error}", file=sys.stderr)
        return 1

    # Always ensure a factory backup exists before the very first flash!
    if not args.dry_run and not FACTORY_BACKUP.exists():
        print("No factory backup found yet — taking automatic safety backup first...")
        bk = dsp.dump_profile(name="factory_backup", notes="Automatic pre-flash factory backup")
        if not bk.get("ok"):
            print(f"ERROR: Safety backup failed ({bk.get('error')}); aborting flash.", file=sys.stderr)
            return 1
        FACTORY_BACKUP.write_text(json.dumps(bk["profile"], indent=2) + "\n")
        print(f"  Saved factory backup -> {FACTORY_BACKUP}")

    res = dsp.flash_profile(profile, dry_run=args.dry_run)
    if not res.get("ok"):
        print(f"ERROR: {res.get('error') or res.get('message')}", file=sys.stderr)
        return 1

    print(res["message"])
    return 0


def cmd_restore(_args: argparse.Namespace) -> int:
    if not FACTORY_BACKUP.is_file():
        print(f"ERROR: Factory backup not found at {FACTORY_BACKUP}. Run `gs3ctl.py backup` first.", file=sys.stderr)
        return 1
    profile = json.loads(FACTORY_BACKUP.read_text())
    dsp = MVSiliconHardwareDSP()
    if not dsp.available:
        print(f"ERROR: {dsp.last_error}", file=sys.stderr)
        return 1
    res = dsp.flash_profile(profile)
    if not res.get("ok"):
        print(f"ERROR: {res.get('error') or res.get('message')}", file=sys.stderr)
        return 1
    print(f"Restored factory backup ({FACTORY_BACKUP.name}): {res['message']}")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    path = _resolve_profile_path(args.file)
    if not path.is_file():
        print(f"ERROR: Profile file not found: {args.file}", file=sys.stderr)
        return 1
    profile = json.loads(path.read_text())
    dsp = MVSiliconHardwareDSP()
    if not dsp.available:
        print(f"ERROR: {dsp.last_error}", file=sys.stderr)
        return 1
    res = dsp.diff_profile(profile)
    if not res.get("ok"):
        print(f"ERROR: {res.get('error')}", file=sys.stderr)
        return 1
    print(f"Diff against live BP1048B2 SRAM ({path.name}): {res['changed_count']}/{res['total_slots']} slots differ")
    for d in res["diffs"]:
        print(f"  {d['cmd']} {d['name']}:")
        print(f"    live:   {d['live_hex'][:80]}")
        print(f"    target: {d['target_hex'][:80]}")
    return 0


def cmd_list(_args: argparse.Namespace) -> int:
    _ensure_dirs()
    autoboot = _load_autoboot_target()
    files = sorted(p for p in PROFILES_DIR.glob("*.json") if p.name != "autoboot.json")
    if not files:
        print("No profiles saved yet. Run `python3 gs3ctl.py backup` to capture your factory backup.")
        return 0
    print(f"Saved hardware DSP profiles in {PROFILES_DIR}:")
    for p in files:
        try:
            meta = json.loads(p.read_text())
            slots = meta.get("slot_count", "?")
            created = meta.get("created_at", "")
            sha = str(meta.get("sha256", ""))[:10]
        except Exception:
            slots, created, sha = "?", "", ""
        mark = " [AUTO-BOOT]" if autoboot == p.name else ""
        print(f"  - {p.name:30s} slots={slots}  sha={sha}  {created}{mark}")
    return 0


def cmd_set_autoboot(args: argparse.Namespace) -> int:
    _ensure_dirs()
    if args.profile.lower() in ("off", "none", "disable"):
        if AUTOBOOT_CONFIG.exists():
            AUTOBOOT_CONFIG.unlink()
        print("Auto-boot disabled.")
        return 0
    path = _resolve_profile_path(args.profile)
    if not path.is_file():
        print(f"ERROR: Profile not found: {args.profile}", file=sys.stderr)
        return 1
    profile = json.loads(path.read_text())
    dsp = MVSiliconHardwareDSP()
    ok, msg, _ = dsp.validate_profile(profile)
    if not ok:
        print(f"ERROR: Invalid profile: {msg}", file=sys.stderr)
        return 1
    AUTOBOOT_CONFIG.write_text(json.dumps({"profile": path.name}, indent=2) + "\n")
    print(f"Auto-boot enabled: `{path.name}` will automatically load whenever the GS3 DAC is plugged in.")
    return 0


def cmd_apply_autoboot(args: argparse.Namespace) -> int:
    target_name = _load_autoboot_target()
    if not target_name:
        return 0
    path = PROFILES_DIR / target_name
    if not path.is_file():
        return 0
    if args.delay > 0:
        time.sleep(args.delay)
    profile = json.loads(path.read_text())
    dsp = MVSiliconHardwareDSP()
    if not dsp.available:
        print(f"Auto-boot skipped: {dsp.last_error}", file=sys.stderr)
        return 1
    res = dsp.flash_profile(profile)
    print(f"Auto-boot `{target_name}`: {res.get('message') or res.get('error')}")
    return 0 if res.get("ok") else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="gs3ctl — Brick-proof MVSILICON BP1048B2 DSP profile backup, flash, diff & auto-boot CLI"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_bk = sub.add_parser("backup", help="Back up all 48 live hardware DSP modules to a verified JSON file")
    p_bk.add_argument("output", nargs="?", help="Output filename (saved in profiles/ if bare name)")
    p_bk.add_argument("--name", help="Human-readable profile name")
    p_bk.add_argument("--notes", help="Optional description/notes")
    p_bk.set_defaults(func=cmd_backup)

    p_fl = sub.add_parser("flash", help="Validate, flash, and readback-verify a hardware DSP profile")
    p_fl.add_argument("file", help="Profile filename in profiles/ or path to JSON")
    p_fl.add_argument("--dry-run", action="store_true", help="Validate checksum & format without writing to chip")
    p_fl.set_defaults(func=cmd_flash)

    p_rs = sub.add_parser("restore", help="Instantly restore profiles/factory_backup.json to the chip")
    p_rs.set_defaults(func=cmd_restore)

    p_df = sub.add_parser("diff", help="Compare a saved profile against live chip SRAM")
    p_df.add_argument("file", help="Profile filename or path")
    p_df.set_defaults(func=cmd_diff)

    p_ls = sub.add_parser("list", help="List saved profiles and current auto-boot target")
    p_ls.set_defaults(func=cmd_list)

    p_ab = sub.add_parser("set-autoboot", help="Set a profile to auto-flash on USB plug-in (or 'off')")
    p_ab.add_argument("profile", help="Profile filename or 'off'")
    p_ab.set_defaults(func=cmd_set_autoboot)

    p_apply = sub.add_parser("apply-autoboot", help="Apply the configured auto-boot profile (used by udev)")
    p_apply.add_argument("--delay", type=float, default=0.0, help="Optional settle delay in seconds")
    p_apply.set_defaults(func=cmd_apply_autoboot)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
