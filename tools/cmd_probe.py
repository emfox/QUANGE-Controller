#!/usr/bin/env python3
"""Send raw frames to the device and log every notification it returns.

Default frames are read-only. Frames that change device state (factory reset,
serial write, sector erase, schedule overwrite/delete, log acknowledgement) are
refused unless --destructive is given, and then confirmed after the target MAC
has been printed. Use --dry-run to see exactly what would be sent, and
--frames to test a specific command.

Exit codes: 0 ok, 2 device not found, 3 every write failed, 130 interrupted.
"""

import argparse
import asyncio
import importlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path

CHAR = "1001"

# Read-only by default: version (A4), MAC/info (A2, A5). A2 only writes the MAC
# when the calibration block is still blank (see protocol doc 3.6).
DEFAULT = "DB01A4,DB01A2,DB01A5"

# frame[2] is the command the firmware dispatches on (protocol doc 3.6).
# These commands change device state; everything else in the table is a read.
# Sources: protocol doc 3.5 / 3.6 / 8.7.
DESTRUCTIVE = {
    0xA0: "factory-reset the device (erases log table, config and queue index; "
          "schedule reset to 08:00 / 20:00)",
    0xA3: "write a serial number into 0x43000 when that block is blank",
    0xA6: "erase sector 0x44000",
    0x08: "replace or delete the whole schedule table",
    0x06: "acknowledge a log record (consumes it for good)",
}


def bx():
    return importlib.import_module("blectx")


def destructive_reason(frame):
    if len(frame) < 3:
        return None
    return DESTRUCTIVE.get(frame[2])


def parse_frames(spec):
    frames = []
    for item in spec.split(","):
        item = item.strip().replace(" ", "")
        if not item:
            continue
        try:
            frame = bytes.fromhex(item)
        except ValueError:
            raise SystemExit(f"[x] not a hex frame: {item!r}")
        if len(frame) < 3:
            raise SystemExit(f"[x] frame too short to carry a command: {item!r}")
        frames.append(frame)
    if not frames:
        raise SystemExit("[x] no frames given")
    return frames


async def run(frames, gap, listen, name, address):
    out = []
    write_failed = 0

    def on_notify(ch, data):
        b = bytes(data)
        out.append({"t": round(time.time(), 3), "ch": bx().short_uuid(ch.uuid),
                    "data": b.hex().upper()})
        print(f"[RX] {bx().short_uuid(ch.uuid)} <- {b.hex(' ').upper()}", flush=True)

    client = await bx().connect(name, address, 8.0, 25.0,
                                on_disconnect=lambda _: print("[!] disconnected", flush=True))
    if client is None:
        return out, 0, 2

    # Print the peer before anything is written: a destructive frame must never
    # be sent to a device the user has not seen named.
    try:
        print(f"[*] target: {client.address}", flush=True)
    except Exception:
        pass

    try:
        for c in bx().notifiable(client):
            try:
                await client.start_notify(c, on_notify)
                print(f"[+] subscribe {bx().short_uuid(c.uuid)}", flush=True)
            except Exception as exc:
                print(f"[!] subscribe {bx().short_uuid(c.uuid)} failed: {exc}", flush=True)
        target = bx().find_char(client, CHAR)
        if target is None:
            print("[x] characteristic 1001 not found", flush=True)
            return out, len(frames), 2
        for f in frames:
            try:
                await client.write_gatt_char(target, f, response=False)
                print(f"[TX] {f.hex(' ').upper()}", flush=True)
            except Exception as exc:
                print(f"[!] write failed, stopping: {exc}", flush=True)
                write_failed += 1
                break
            await asyncio.sleep(gap)
        await asyncio.sleep(listen)
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
    return out, write_failed, 0


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--frames", default=DEFAULT,
                    help="comma separated hex frames (default: read-only %s)" % DEFAULT)
    ap.add_argument("--gap", type=float, default=1.5, help="seconds between frames")
    ap.add_argument("--listen", type=float, default=4.0,
                    help="seconds to wait after the last frame")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the frames and exit without connecting")
    ap.add_argument("--destructive", action="store_true",
                    help="allow frames that change device state (see the list in "
                         "docs/protocol.zh-CN.md 3.5/3.6)")
    ap.add_argument("--yes", action="store_true",
                    help="skip the interactive confirmation (for scripts)")
    ap.add_argument("-n", "--name", default=bx().DEFAULT_NAME_SPEC)
    ap.add_argument("-a", "--address", default=None)
    args = ap.parse_args()

    frames = parse_frames(args.frames)
    print(f"[*] {len(frames)} frames: " + ", ".join(f.hex().upper() for f in frames))

    blocked = [(f, destructive_reason(f)) for f in frames]
    blocked = [(f, why) for f, why in blocked if why]

    if args.dry_run:
        for f in frames:
            why = destructive_reason(f)
            print(f"[dry-run] {f.hex(' ').upper()}"
                  + (f"  <- would {why}" if why else ""))
        print("[dry-run] nothing was sent.")
        return 0

    if blocked and not args.destructive:
        for f, why in blocked:
            print(f"[x] {f.hex(' ').upper()} would {why}")
        print("[x] refusing to send. Re-run with --destructive if this is intended.")
        return 4
    if blocked and not args.address:
        print("[x] destructive frames also require -a <MAC>: the target must be named "
              "explicitly, never picked by name match.")
        return 4

    if blocked and not args.yes:
        if not sys.stdin.isatty():
            print("[x] destructive frames need --yes when stdin is not a terminal")
            return 4
        print(f"\n[!] {len(blocked)} frame(s) will modify the device:")
        for f, why in blocked:
            print(f"    {f.hex(' ').upper()}  {why}")
        typed = input(f"\nType {args.address} to continue (anything else aborts): ").strip()
        if typed.upper() != args.address.upper():
            print("[x] aborted, nothing was sent")
            return 4
        print(f"[*] confirmed target {args.address}")

    replies, failed, rc = asyncio.run(
        run(frames, args.gap, args.listen, args.name, args.address))
    if rc:
        return rc

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    outdir = Path(__file__).resolve().parent / "logs"
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / f"probe_{stamp}.json"
    path.write_text(json.dumps({"frames": [f.hex().upper() for f in frames],
                                "replies": replies}, indent=2), encoding="utf-8")
    print(f"[*] {len(replies)} notifications saved to {path}")
    if failed:
        return 3
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
