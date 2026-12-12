#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
set_timer.py - write schedules directly to the QUANGE UV toothbrush holder (WY020702)

Full protocol: ../docs/protocol.en.md (Chinese: ../docs/protocol.zh-CN.md)

Usage:
    # Verify the channel first: send "start now" and watch the indicator breathe
    python3 set_timer.py --start

    # One schedule: every day at 03:00 for 5 minutes (replaces everything else)
    python3 set_timer.py --at 03:00 --dur 5

    # Two schedules: 03:00 for five minutes, 15:30 for four
    python3 set_timer.py --at "03:00=5,15:30=4"

    # Query state (device reply plus next run time)
    python3 set_timer.py --query

    # Read the schedule table off the device (syncs time and log first, then DB 01 07)
    python3 set_timer.py --list

    # Read the next unread log records (each ACK consumes one, see protocol doc 5.3)
    python3 set_timer.py --logs

    # Drain the pending queue up to its end marker
    python3 set_timer.py --logs-all

    # Read the firmware version (DB 01 A4 -> BD 06 A2, read-only, never triggers an update)
    python3 set_timer.py --version

    # Print the frames that would be sent, without connecting
    python3 set_timer.py --at 03:00 --dur 5 --dry-run

    # If the advertising name does not match, address the device by MAC
    python3 set_timer.py -a AA:BB:CC:DD:EE:FF --query

Device matching:
    Three name prefixes are accepted by default: QUANGE / Hi- / kHID (same as
    phone.html), plus a fallback on the advertised 0x1812/0x180F services.
    Use -n to narrow it down; separate alternatives with |, e.g. -n "kHID" or
    -n "QUANGE|Hi-".

Frame formats:
    Set schedule  DB 08 08 <count> [HH MM 0D] * count
    Delete        DB 00 08 <remaining count> [entries to keep] * remaining count
    On/off        DB 02 04 01 / DB 02 04 00
    Query state   DB 04 02 <unix seconds, 4 bytes>
    Read log      DB 01 05 (streaming; each record needs DB 06 06 01 + its start timestamp)
    Read list     DB 01 07 (requires DB 04 02 and DB 01 05 first; on its own the device stays silent)
"""
import argparse
import asyncio
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import blectx as bx

HERE = os.path.dirname(os.path.abspath(__file__))
LOGDIR = os.path.join(HERE, "logs")
STAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
CHAR = "1001"
_fh = None


def log(msg):
    print(msg, flush=True)
    if _fh:
        _fh.write(msg + "\n")
        _fh.flush()


LOG_Q = None  # asyncio.Queue holding raw BD0805/BD0806 payloads as they arrive

# The device judges HH:MM in its own local time, which the protocol measurements
# pin to UTC+8 (protocol doc 3.2). Reply timestamps are unix seconds, so they are
# rendered in that zone by default instead of the host's -- otherwise a user
# outside CST sees a next-run that disagrees with the schedule table.
DEVICE_TZ = timezone(timedelta(hours=8))


def fmt_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, DEVICE_TZ).strftime("%Y-%m-%d %H:%M:%S")


def parse_device_tz(spec: str):
    m = re.fullmatch(r"([+-])(\d{1,2}):?(\d{2})", spec.strip())
    if not m:
        raise argparse.ArgumentTypeError("expected an offset like +08:00")
    sign = 1 if m.group(1) == "+" else -1
    return timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3))))


# ---------------- frame construction ----------------

# Firmware limit, not a vendor convention: the schedule payload has exactly four
# slots, and a fifth entry is silently dropped (measured 2026-11-01).
MAX_ITEMS = 4


def timer_frame(items):
    """items: [(hour, minute, duration), ...] -> the complete frame as bytes."""
    body = "".join(f"{h:02X}{m:02X}{d:02X}" for h, m, d in items)
    frame = bytes.fromhex(f"DB0808{len(items):02X}" + body)
    if len(items) > MAX_ITEMS:
        raise SystemExit(f"[x] {len(items)} entries: the firmware only has {MAX_ITEMS} slots")
    if len(frame) > 20:
        raise SystemExit(f"[x] {len(items)} entries make a {len(frame)}-byte frame; "
                         f"the documented write limit is 20 bytes")
    return frame


def parse_list_frame(b: bytes):
    """Decode a BD0D07/BD0D08 schedule table into [(h, m, d), ...]."""
    s = bytes(b).hex().upper()
    body = s[6:]
    out = []
    for i in range(0, len(body) - 5, 6):
        c = body[i:i + 6]
        h, m, d = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
        if h == 0xFF or m == 0xFF:
            continue
        if 0 <= h < 24 and 0 <= m < 60:
            out.append((h, m, d))
    return out


def validate(items, force=False):
    """Front-end validation matching phone.html and the mini program's addtime page.

    The vendor checks "gap of +/-59 minutes", i.e. 59 minutes or more passes (it is
    not a strict > 60). In addition, every schedule must fall within 23 hours
    (1380 minutes) of the first one.

    These mirror the mini program's addtime page, which is the only place they exist.
    Measured on real hardware: the firmware enforces NEITHER the 59-minute spacing NOR the
    23-hour window - two entries 30 minutes apart are stored verbatim. The rules are kept
    here on purpose so the CLI behaves like the vendor app. Use --force to bypass them.
    """
    if not items:
        raise SystemExit("[x] At least one schedule is required")
    if len(items) > MAX_ITEMS:
        raise SystemExit(f"[x] {len(items)} entries given: the firmware keeps only the "
                         f"first {MAX_ITEMS} and silently drops the rest. Truncate first.")
    for h, m, d in items:
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise SystemExit(f"[x] Invalid time {h:02d}:{m:02d}")
        if not (0 <= d <= 255):
            raise SystemExit(f"[x] Duration byte must fit in one byte, got {d}")
        if d not in (3, 4, 5, 6) and not force:
            raise SystemExit(f"[x] Duration {d} min: the vendor app only offers 3/4/5/6. "
                             f"The firmware accepts any byte -- use --force to send it.")
    if force:
        log("[!] --force: vendor UI rules (spacing, 23 h window, duration range) skipped")

    if force:
        return

    mins = sorted(h * 60 + m for h, m, _ in items)
    for i, cur in enumerate(mins):
        nxt = mins[i + 1] if i + 1 < len(mins) else mins[0] + 1440
        if nxt - cur < 59:
            raise SystemExit(
                f"[x] Two schedules must be at least 1 hour apart (vendor UI rule, "
                f"not a firmware limit; --force overrides): "
                f"{cur // 60:02d}:{cur % 60:02d} and {nxt % 1440 // 60:02d}:{nxt % 60:02d}")
    if mins[-1] - mins[0] > 1380:
        raise SystemExit("[x] All schedules must fall within 23 hours of the first one "
                         "(vendor UI rule, not a firmware limit; --force overrides)")


def parse_at(spec, default_dur=5):
    """'03:00=5,15:30=4' -> [(3,0,5),(15,30,4)]; bare times use `default_dur`."""
    out = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            hhmm, dur = part.split("=", 1)
        else:
            hhmm, dur = part, str(default_dur)
        try:
            hh, mm = hhmm.split(":")
            h, m, d = int(hh), int(mm), int(dur)
        except ValueError:
            raise SystemExit(f"[x] Cannot parse schedule entry {part!r}; "
                             f"use HH:MM or HH:MM=DURATION")
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise SystemExit(f"[x] Invalid time: {hhmm}")
        if not (0 <= d <= 255):
            raise SystemExit(f"[x] Invalid duration: {dur}")
        out.append((h, m, d))
    if not out:
        raise SystemExit("[x] No schedule entries parsed")
    return out


def status_frame():
    ts = int(time.time())
    return bytes.fromhex(f"DB0402{ts:08X}")


# ---------------- main flow ----------------

async def read_logs(client, target, wait=3.0, limit=20, drain=False):
    """Read the sterilization log.

    Read-once queue: ACKing a record with DB060601 + its start timestamp consumes it,
    and consumed records never return. This yields "the next N unacknowledged records",
    not "the newest N". Pass drain=True to keep going until the FFFFFFFF end marker.
    """
    global LOG_Q

    LOG_Q = asyncio.Queue()
    while not LOG_Q.empty():
        LOG_Q.get_nowait()

    log("=== Reading sterilization log ===")
    log("    read-once queue: ACK consumes a record for good; save the output if you")
    log("    need an archive (protocol doc 5.3)")
    if drain:
        log("    draining until the end marker; this can take a while")
    await client.write_gatt_char(target, status_frame(), response=False)
    log("[TX] time sync")
    await asyncio.sleep(1.0)
    await client.write_gatt_char(target, bytes.fromhex("DB0105"), response=False)
    log("[TX] log query")

    rows = []
    misses = 0
    cap = 500 if drain else limit
    for i in range(cap):
        try:
            data = await asyncio.wait_for(LOG_Q.get(), timeout=wait)
        except asyncio.TimeoutError:
            misses += 1
            if drain and misses < 2:
                continue
            log(f"    Timed out waiting for record {i+1}; stream finished")
            break
        misses = 0

        s = bytes(data).hex().upper()
        tsh = s[6:14]
        if tsh == "FFFFFFFF":
            log("    Device reply: no more records (queue empty)")
            break
        dur = int(s[14:18], 16)
        typ = int(s[18:20], 16)
        st = int(s[20:22], 16)
        tsv = int(tsh, 16)
        when = datetime.fromtimestamp(tsv) if tsv > 1600000000 else None
        rows.append((when, dur, typ, st))
        when_s = f"{when:%Y-%m-%d %H:%M:%S}" if when else "time unknown (clock reset)"
        log(f"    record {i+1}: {when_s}  duration {dur}s  "
            f"type {typ}  {'end' if st == 1 else 'start'}")

        ack = bytes.fromhex("DB060601" + tsh)
        await client.write_gatt_char(target, ack, response=False)
        log(f"[TX] ack {tsh}")
        await asyncio.sleep(0.6)   # docs: >= 0.5 s between adjacent frames

    log(f"[*] {len(rows)} records read in total")
    LOG_Q = None
    return rows


async def run(a):
    # Build the frames first. The list query has to replay the mini program's
    # initialisation order, because DB0107 alone gets no reply.
    if a.start:
        todo = [(bytes.fromhex("DB020401"), "start sterilizing now")]
    elif a.stop:
        todo = [(bytes.fromhex("DB020400"), "stop")]
    elif a.query:
        # The first frame after a connection is often dropped; read-only, so send twice.
        f = status_frame()
        todo = [(f, "query state (warm-up)"), (f, "query state")]
    elif a.version:
        # DB 01 A4 -> BD 06 A2, used to capture the firmware version. OTA died
        # with the backend, so this is read-only.
        f = bytes.fromhex("DB01A4")
        todo = [(f, "read firmware version (warm-up)"), (f, "read firmware version")]
    elif a.list:
        todo = [(status_frame(), "time sync"),
                (bytes.fromhex("DB0105"), "log query"),
                (bytes.fromhex("DB0107"), "read schedule table")]
    elif a.logs or a.logs_all:
        todo = []
    else:
        items = parse_at(a.at, a.dur)
        validate(items, a.force)
        todo = [(status_frame(), "time sync (warm-up)"),
                (timer_frame(items),
                 "set schedules " + ", ".join(f"{h:02d}:{m:02d}/{d}min" for h, m, d in items)),
                # A write may go unacknowledged (protocol 8.2), so the only proof
                # is a read-back. DB 01 07 only answers after 04 02 -> 01 05 -> 01 07.
                (status_frame(), "time sync before read-back"),
                (bytes.fromhex("DB0105"), "log query (read-back prerequisite)"),
                (bytes.fromhex("DB0107"), "read back schedule")]

    for f, d in todo:
        log(f"=== {d} ===")
        log(f"    frame: {f.hex(' ').upper()}  ({len(f)} bytes)")

    if a.dry_run:
        log("    (dry-run, nothing sent)")
        return 0

    os.makedirs(LOGDIR, exist_ok=True)
    global _fh
    _fh = open(os.path.join(LOGDIR, f"settimer_{STAMP}.log"), "a", encoding="utf-8")
    log(f"=== session @ {datetime.now():%Y-%m-%d %H:%M:%S} ===")

    got = []
    lists = []          # BD0D07 read-backs, for the --at verification

    def on_notify(ch, data):
        line = f"[reply] {bx.short_uuid(ch.uuid)} <- {bx.hexs(data)}"
        got.append((bx.short_uuid(ch.uuid), bytes(data)))
        log(line)
        h = bytes(data).hex().upper()
        if h.startswith("BD0D07"):
            lists.append(parse_list_frame(bytes(data)))
        if LOG_Q is not None and (h.startswith("BD0805") or h.startswith("BD0806")):
            LOG_Q.put_nowait(bytes(data))
        _decode(bytes(data))

    client = None
    try:
        client = await bx.connect(a.name, a.address, a.scan_time, a.connect_timeout,
                                  on_disconnect=lambda _: log("[!] Device disconnected"),
                                  allow_service_fallback=a.allow_service_fallback)
        if client is None:
            return 1

        for c in bx.notifiable(client):
            try:
                await client.start_notify(c, on_notify)
                log(f"[+] Subscribed to {bx.short_uuid(c.uuid)}")
            except Exception:
                log(f"[!] Subscribe to {bx.short_uuid(c.uuid)} failed "
                    f"(replies may be lost)")

        target = bx.find_char(client, CHAR)
        if target is None:
            log(f"[x] Characteristic {CHAR} not found")
            return 2

        if a.logs or a.logs_all:
            await read_logs(client, target, wait=3.0, limit=20, drain=a.logs_all)

        for frame, desc in todo:
            await client.write_gatt_char(target, frame, response=False)
            log(f"[TX OK] {desc} -> {bx.short_uuid(target.uuid)}")
            await asyncio.sleep(1.2 if len(todo) > 1 else 0.5)

        log(f"[*] Waiting {a.listen:.0f}s for replies ...")
        await asyncio.sleep(a.listen)

        if a.at:
            # Whole-table writes may not be acknowledged; the device's own copy is
            # the only evidence. Never report success without it.
            if not lists:
                log("[x] No BD0D07 read-back arrived: the write cannot be confirmed.")
                log("    Re-run --list after a few seconds to check.")
                return 3
            if lists[-1] == items:
                log(f"[*] Read-back verified: {len(items)} entries match the device.")
            else:
                log(f"[x] Read-back mismatch: wrote {items}, device holds {lists[-1]}")
                return 3
        elif not got and not (a.logs or a.logs_all):
            log("[!] No replies at all. Either replies arrive on 1001 (subscription "
                "refused), or this command does not answer.")
            log("    Tip: if you just sent --start/--stop, that may be normal.")
            return 3
        return 0
    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass
        if _fh is not None:
            _fh.close()
            _fh = None


def _decode(b: bytes):
    """Decode a reply according to ../docs/protocol.en.md"""
    s = b.hex().upper()
    pre = s[:6]
    try:
        if pre in ("BD1102", "BD0002", "BD0202", "BD0B02", "BD0E02"):
            st = s[6:8]
            bat = int(s[16:18], 16) if len(s) >= 18 else None
            log(f"    -> status   state byte=0x{st}  battery={bat}%")
            if st == "01":
                # Sterilizing: sub(8,12) = start timestamp, sub(12,16) = current timestamp
                a0 = int(s[8:12], 16) if len(s) >= 12 else 0
                a1 = int(s[12:16], 16) if len(s) >= 16 else 0
                log(f"    -> sterilizing, about {max(0, a0 - a1)}s remaining")
            else:
                # Idle: sub(18,26) is the next run as a unix timestamp.
                # Only the idle reply carries this field; reading it mid-cycle
                # yields garbage (often a 1970 date).
                if pre == "BD0E02" and len(s) >= 34:
                    nxt = int(s[18:26], 16)
                    if nxt > 1600000000:
                        log(f"    -> next run: {fmt_ts(nxt)} (device time, UTC+8)")
                    else:
                        log(f"    -> next run field=0x{s[18:26]} (unset or expired)")
                else:
                    log(f"    -> no next-run field in {pre} ({len(s)//2} bytes; "
                        f"only the 14-byte BD0E02 carries it)")
        elif pre in ("BD0D07", "BD0D08"):
            items = parse_list_frame(b)
            pretty = ", ".join(f"{h:02d}:{m:02d} / {d}min" for h, m, d in items) or "empty"
            log(f"    -> schedule table ({len(items)} entries): {pretty}")
            odd = [(h, m, d) for h, m, d in items if d not in (3, 4, 5, 6)]
            if odd:
                log("    -> note: duration outside 3-6 min (firmware accepts it): "
                    + ", ".join(f"{h:02d}:{m:02d}={d}" for h, m, d in odd))
        elif pre in ("BD0805", "BD0806"):
            log("    -> sterilization log record")
        elif pre == "BD06A2":
            # The payload is a plain ASCII string, e.g. 30 30 30 30 31 34 = "000014".
            # The mini program instead indexes hex[15:16] and hex[17:18], which lands
            # on the ASCII digits by accident - do not copy that.
            raw = bytes(b)[3:].rstrip(b"\x00")
            try:
                ver = raw.decode("ascii")
            except UnicodeDecodeError:
                ver = None
            if ver and ver.isprintable():
                log(f"    -> firmware version: {ver}  [raw hex: {s}]")
            else:
                log(f"    -> firmware reply is not ASCII  [raw hex: {s}]")
        elif pre == "BD05A1":
            log("    -> low battery warning")
        else:
            log(f"    -> unknown reply prefix {pre}")
    except Exception as e:
        log(f"    (parse failed: {e})")


def cli():
    global DEVICE_TZ
    ap = argparse.ArgumentParser(
        epilog="Device timestamps are shown in the device's own timezone (default "
               "+08:00); schedules are judged by the device in that zone too.")
    ap.add_argument("-n", "--name", default=bx.DEFAULT_NAME_SPEC,
                    help="advertising name prefix; separate alternatives with | "
                         "(defaults to QUANGE / Hi- / kHID, same as phone.html)")
    ap.add_argument("-a", "--address", default=None,
                    help="connect by MAC, skipping name matching")
    ap.add_argument("--dur", type=int, default=5,
                    help="default duration in minutes for entries without =N")
    ap.add_argument("--listen", type=float, default=6.0,
                    help="seconds to wait for replies")
    ap.add_argument("--scan-time", type=float, default=8.0,
                    help="scan duration in seconds")
    ap.add_argument("--connect-timeout", type=float, default=25.0,
                    help="connection timeout in seconds")
    ap.add_argument("--device-tz", type=parse_device_tz, default=DEVICE_TZ,
                    help="device timezone for rendering timestamps (default +08:00)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print frames without connecting or touching the filesystem")
    ap.add_argument("--force", action="store_true",
                    help="skip the vendor UI rules (spacing, 23 h window, duration "
                         "range) to probe firmware limits")
    ap.add_argument("--allow-service-fallback", action="store_true",
                    help="also match on the advertised 0x1812/0x180F services; off by "
                         "default because both are generic (HID, battery)")

    act = ap.add_mutually_exclusive_group(required=True)
    act.add_argument("--at", default=None, help='e.g. 03:00 or "03:00=5,15:30=4"')
    act.add_argument("--start", action="store_true",
                     help="start sterilizing now (channel check)")
    act.add_argument("--stop", action="store_true", help="stop")
    act.add_argument("--query", action="store_true", help="query state")
    act.add_argument("--version", action="store_true",
                     help="read firmware version (DB 01 A4 -> BD 06 A2)")
    act.add_argument("--list", action="store_true", help="read the schedule table")
    act.add_argument("--logs", action="store_true",
                     help="read the next 20 unread log records (ACK consumes them, so "
                          "already-read records never come back)")
    act.add_argument("--logs-all", action="store_true",
                     help="drain the unread log queue until the device reports it is empty")
    args = ap.parse_args()
    DEVICE_TZ = args.device_tz

    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(cli())
