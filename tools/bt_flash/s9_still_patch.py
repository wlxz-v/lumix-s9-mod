#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""s9_still_patch.py — Standalone RAM-only applier & restorer for JSON still-quality patch packs
(e.g., data/still_master_leica_v2_1.json) on LUMIX DC-S9 (FW 0210).

100% RAM-only (zero Flash/eMMC/EEPROM writes). Every address is preflight-checked against expected
stock bytes before writing, and readback-verified after writing.

Usage:
  python tools/bt_flash/s9_still_patch.py apply  --port COM4 data/still_master_leica_v2_1.json
  python tools/bt_flash/s9_still_patch.py restore --port COM4 data/still_master_leica_v2_1.json
  python tools/bt_flash/s9_still_patch.py status  --port COM4 data/still_master_leica_v2_1.json
"""
import argparse
import collections
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import mlconsole  # noqa: E402

EEPROM_LO = 0x10F810000
EEPROM_HI = 0x10F9163FF


def dq(con, va: int) -> int:
    a16 = va & ~0xF
    out = con.command(f"dq {a16:x} ", timeout=1.5, idle=0.08).decode("utf-8", "replace")
    m = mlconsole.DUMP_RE.search(out)
    assert m, f"dq 0x{a16:x} failed: {out!r}"
    return int(m.group(2 if (va & 8) == 0 else 3), 16)


def group_qwords(edits):
    """Merge 32-bit/16-bit/8-bit/64-bit edits into 8-byte aligned qword masks."""
    by_q = collections.defaultdict(list)
    for e in edits:
        va = int(e["va"], 16)
        assert not (EEPROM_LO <= va <= EEPROM_HI), f"Refusing EEPROM address: 0x{va:x}"
        kind = e.get("kind", "arm64")
        width = {"u8": 1, "u16": 2, "u32": 4, "arm64": 4, "u64": 8}[kind]
        exp = int(e["expected"], 16)
        pat = int(e["patched"], 16)
        qaddr = va & ~7
        shift = (va & 7) * 8
        mask = ((1 << (width * 8)) - 1) << shift
        by_q[qaddr].append((mask, exp << shift, pat << shift, e.get("note", "")))
    return sorted(by_q.items())


def main():
    ap = argparse.ArgumentParser(description="RAM-only applier/restorer for DC-S9 JSON patch packs")
    ap.add_argument("action", choices=("status", "apply", "restore"))
    ap.add_argument("patch", help="Path to JSON patch file (e.g. data/still_master_leica_v2_1.json)")
    ap.add_argument("--port", default="COM4", help="Serial port (default: COM4)")
    args = ap.parse_args()

    spec = json.loads(pathlib.Path(args.patch).read_text(encoding="utf-8"))
    qgroups = group_qwords(spec["edits"])
    print(f"=== {spec['name']} ({len(spec['edits'])} edits -> {len(qgroups)} qwords, action={args.action}) ===")

    con = mlconsole.Console(args.port, trace=False)
    try:
        con.command("", timeout=0.5, idle=0.1)
        n_stock = n_patched = n_other = 0
        plan = []
        for qaddr, items in qgroups:
            cur = dq(con, qaddr)
            all_stock = all((cur & m) == e for m, e, _, _ in items)
            all_pat   = all((cur & m) == p for m, _, p, _ in items)
            if all_pat:
                n_patched += 1
            elif all_stock:
                n_stock += 1
            else:
                n_other += 1
                raise RuntimeError(f"Preflight mismatch at 0x{qaddr:09x}: cur=0x{cur:016x}")

            target = cur
            for m, e, p, _ in items:
                target = (target & ~m) | (p if args.action == "apply" else e)
            if target != cur:
                plan.append((qaddr, target))

        print(f"[PREFLIGHT] stock={n_stock} patched={n_patched} other={n_other}")
        if args.action == "status":
            return

        for idx, (qaddr, val) in enumerate(plan, 1):
            con.command(f"eq {qaddr:x} {val:016x}", timeout=1.0, idle=0.05)
            if idx % 25 == 0 or idx == len(plan):
                print(f"  written {idx}/{len(plan)}")

        for qaddr, val in plan:
            got = dq(con, qaddr)
            assert got == val, f"Readback mismatch at 0x{qaddr:09x}: got=0x{got:016x} want=0x{val:016x}"

        print(f"[OK] Verified {len(plan)}/{len(plan)} qwords ({args.action})!")
        if args.action == "apply" and spec.get("post_action"):
            print(f"[NEXT] {spec['post_action']}")
    finally:
        con.close()


if __name__ == "__main__":
    main()
