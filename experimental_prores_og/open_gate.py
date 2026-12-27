"""DC-S9 FW 0210 RAM-only ProRes open gate. Offline builder, no camera transport."""

import argparse
import hashlib
import json
import struct
import subprocess
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FIXED_BASE = 0x11E5AC000
SIXK_SITE = 0x11F0457A4
ISP_ACTIVE_SITE = 0x11CA94F44
OG_LABEL_LIST = 0x11E7D7FA4
OG_LABEL_DETAIL = 0x11E7DC4D4
RING128_ADDRESS = 0x11F0ED824
RING128_STOCK = 0x52A1FC00
RING128_PATCH = 0x52A10000

# index, QID, descriptor, mode, row, res_id, setup_id, setup, W, H, nominal Mb/s, setup kb/s
OG_PROFILES = (
    (1, 0x1DB, 0x10FA596D8, 0x3B9, 0x11E00D70C, 0, 0x3009, 0x11D566740, 5952, 3968, 1015, 1014727),
    (2, 0x1D4, 0x10FA59648, 0x3B5, 0x11E00D61C, 22, 0x3005, 0x11D5667A0, 4096, 2736, 482, 482000),
    (3, 0x1D8, 0x10FA59678, 0x464, 0x11E010394, 30, 0x3085, 0x11D567E20, 3840, 2560, 423, 423000),
)
# Section offsets from FIXED_BASE.
OG_UI, OG_ART, OG_FMT, OG_LIST, IMAGE_SIZE = 0x650, 0x980, 0x1400, 0x1450, 0x1AD0


def branch(src, dst):
    delta = dst - src
    if delta % 4 or not -(1 << 27) <= delta < (1 << 27):
        raise RuntimeError("branch out of range")
    return 0x14000000 | ((delta // 4) & 0x3FFFFFF)


def assemble(source):
    """Require a closed .text section with no unresolved external references."""
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "module.s").write_text(source, encoding="utf-8")
        subprocess.run(
            ["clang", "--target=aarch64-none-elf", "-c", d / "module.s", "-o", d / "module.o"], check=True
        )
        rel = subprocess.check_output(["llvm-readobj", "--relocations", d / "module.o"], text=True)
        if "R_AARCH64" in rel:
            raise RuntimeError("unresolved relocation")
        subprocess.run(
            ["llvm-objcopy", "-O", "binary", "--only-section=.text", d / "module.o", d / "module.bin"],
            check=True,
        )
        return (d / "module.bin").read_bytes()


def recording(base):
    profiles = OG_PROFILES
    save = ["stp x9,x10,[sp,#-48]!", "stp x11,x12,[sp,#16]", "str x30,[sp,#32]", "mrs x12,nzcv"]
    restore = ["msr nzcv,x12", "ldr x30,[sp,#32]", "ldp x11,x12,[sp,#16]", "ldp x9,x10,[sp],#48"]
    lines = (
        [".text", ".balign 4", "og_base:", "og_aspect:"]
        + save
        + ["and w9,w0,#0xffff", "bl og_by_qid", "cbz w9,og_aspect_stock", "mov w0,#0x200"]
        + restore
        + ["ret", "og_aspect_stock:"]
        + restore
        + [".inst 0xa9be53f3", f"b og_base + {0x11C99C894 - base}", ".ltorg"]
    )
    entries = {
        0x11C99C890: base,
        0x11C784368: base + 0x50,
        0x11C7842C8: base + 0xA0,
        0x11CA8E04C: base + 0xF0,
        ISP_ACTIVE_SITE: base + 0x160,
        SIXK_SITE: base + 0x3E0,
    }
    for offset, name, site, stock_size, choices in [
        (0x50, "enc22", 0x11C784368, (5728, 3024), [(2, *profiles[1][8:10])]),
        (0xA0, "enc30", 0x11C7842C8, (5776, 3056), [(3, *profiles[2][8:10])]),
        (0xF0, "isp_size", 0x11CA8E04C, (5952, 3968), [(p[0], *p[8:10]) for p in profiles[1:]]),
    ]:
        lines += [f".org {offset}", f"og_{name}:"] + save + ["bl og_selected"]
        for index, w, h in choices:
            lines += [f"cmp w9,#{index}", f"b.eq og_{name}_{index}"]
        lines += [
            f"mov w0,#{stock_size[0]}",
            "str w0,[x1]",
            f"mov w0,#{stock_size[1]}",
            f"b og_{name}_done",
        ]
        for index, w, h in choices:
            lines += [
                f"og_{name}_{index}:",
                f"mov w0,#{w}",
                "str w0,[x1]",
                f"mov w0,#{h}",
                f"b og_{name}_done",
            ]
        lines += [f"og_{name}_done:"] + restore + [f"b og_base + {site + 12 - base}", ".ltorg"]
    # Active output setter. The original SP is 48 bytes above this frame.
    lines += (
        [".org 0x160", "og_422:"]
        + save
        + [
            "ldr x9,=0x11ca94f48",
            "cmp x30,x9",
            "b.ne og_422_done",
            "cmp w1,#1",
            "b.ne og_422_done",
            "cmp w2,#1",
            "b.ne og_422_done",
            "cbnz w3,og_422_done",
            "cmp w4,#2",
            "b.ne og_422_done",
            "ldr x9,=0x200000003",
            "cmp x5,x9",
            "b.ne og_422_done",
            "ldr w9,[sp,#0x984]",
            "cbnz w9,og_422_done",
            "ldr w9,[sp,#0x778]",
            "cbnz w9,og_422_done",
            "ldr w9,[sp,#0x930]",
            "cmp w9,#16",
            "b.ne og_422_done",
            "ldr x9,=0x121606810",
            "ldr x9,[x9]",
            "cbz x9,og_422_done",
            "ldr x9,=0x10f818bc6",
            "ldrh w9,[x9]",
            "cbnz w9,og_422_done",
            "bl og_selected",
        ]
    )
    for index, *_ in profiles:
        lines += [f"cmp w9,#{index}", f"b.eq og_422_{index}"]
    lines += ["b og_422_done"]
    for index, qid, desc, mode, row, res, sid, setup, w, h, mbps, kbps in profiles:
        lines += [
            f"og_422_{index}:",
            "ldr x9,=0x121692dc0",
            "ldr w9,[x9]",
            f"cmp w9,#{mode}",
            "b.ne og_422_done",
            "ldr x9,[sp,#0x100]",
            f"ldr x10,={(h << 32) | w}",
            "cmp x9,x10",
            "b.ne og_422_done",
            f"ldr x11,={row}",
            f"ldr x9,={(9 << 32) | mode}",
            "ldr x10,[x11]",
            "cmp x9,x10",
            "b.ne og_422_done",
            "ldr x9,[x11,#32]",
            f"ldr x10,={(1 << 32) | res}",
            "cmp x9,x10",
            "b.ne og_422_done",
            "ldr x9,[x11,#44]",
            f"ldr x10,={(sid << 32) | sid}",
            "cmp x9,x10",
            "b.ne og_422_done",
            "b og_422_common",
        ]
    lines += [
        "og_422_common:",
        "ldr x9,[x11,#8]",
        "ldr x10,=0x1000000000",
        "cmp x9,x10",
        "b.ne og_422_done",
        "ldr x9,[x11,#16]",
        "ldr x10,=0x200000003",
        "cmp x9,x10",
        "b.ne og_422_done",
        "mov w3,#1",
    ]
    lines += ["og_422_done:"] + restore + [f"b og_base + {0x11CA7F650 - base}", ".ltorg"]
    lines += [".org 0x3e0", "og_classifier:"] + save + ["cbnz w1,og_class_stock"]
    for off, value in [(0x30, 22), (0x34, 1), (0x50, 3), (0x5C, 2)]:
        lines += [f"ldr w9,[x0,#{off}]", f"cmp w9,#{value}", "b.ne og_class_done"]
    for index, qid, desc, mode, row, res, sid, setup, w, h, mbps, kbps in profiles:
        lines += [
            "ldr w9,[x0,#0x2c]",
            f"ldr w10,={(h << 16) | w}",
            "cmp w9,w10",
            f"b.ne og_class_next_{index}",
            "ldr w9,[x0,#0x180]",
            f"ldr w10,={kbps}",
            "cmp w9,w10",
            "b.ne og_class_done",
            "b og_class_new",
            f"og_class_next_{index}:",
        ]
    # New exact geometry/rate tuples enter the existing class-1/cache writer.
    # Stock recognized geometries still traverse their original bitrate ranges.
    lines += (
        ["og_class_done:"]
        + restore
        + [f"b og_base + {0x11F045364 - base}", "og_class_stock:"]
        + restore
        + [f"b og_base + {SIXK_SITE + 4 - base}", "og_class_new:"]
        + restore
        + [f"b og_base + {0x11F0455D0 - base}", ".ltorg"]
    )
    # Read the same active-format/QID fields as the captured 11C96D630 getter.
    # Both entries preserve x10/x11. Callers preserve LR, NZCV and x9.
    lines += [
        ".org 0x4f0",
        "og_selected:",
        "stp x10,x11,[sp,#-16]!",
        "ldr x10,=0x11652999a",
        "ldrb w9,[x10]",
        "cbnz w9,og_select_none",
        "ldr x10,=0x116527e42",
        "ldrb w9,[x10]",
        "cmp w9,#9",
        "b.ne og_select_none",
        "ldr x10,=0x11652892a",
        "ldrh w9,[x10]",
        "b og_qid_body",
        "og_by_qid:",
        "stp x10,x11,[sp,#-16]!",
        "og_qid_body:",
    ]
    for index, qid, *_ in profiles:
        lines += [f"cmp w9,#{qid}", f"b.eq og_qid_{index}"]
    lines += ["b og_select_none"]
    for index, qid, desc, mode, *_ in profiles:
        lines += [
            f"og_qid_{index}:",
            f"ldr x10,={desc}",
            "ldr x11,[x10]",
            f"ldr x9,={(9 << 32) | qid}",
            "cmp x11,x9",
            "b.ne og_select_none",
            "ldr x11,[x10,#8]",
            "cmp x11,#10",
            "b.ne og_select_none",
            "ldr w11,[x10,#32]",
            "cmp w11,#1",
            "b.ne og_select_none",
            "ldr w11,[x10,#40]",
            f"cmp w11,#{mode}",
            "b.ne og_select_none",
            f"mov w9,#{index}",
            "b og_select_return",
        ]
    lines += ["og_select_none:", "mov w9,#0", "og_select_return:", "ldp x10,x11,[sp],#16", "ret", ".ltorg"]
    source = "\n".join(lines) + "\n"

    code = assemble(source)
    return code + bytes(-len(code) % 16), entries


def badges(arena):
    """Build three type-11 vectors with a shared rate and coverage strip."""
    names = {
        0x1DB: ("6K", "24p", "FF OG 422"),
        0x1D4: ("C4K", "24p", "FF OG 422"),
        0x1D8: ("UHD", "24p", "FF OG 422"),
    }
    glyphs = {
        "C": "40 10 01 05 16 46 45 15 11 41",
        "4": "20 30 33 43 44 34 36 26 24 04 03/13 23 22",
        "K": "00 10 12 30 40 13 46 36 14 16 06",
        "U": "00 10 15 35 30 40 45 36 16 05",
        "H": "00 10 12 32 30 40 46 36 33 13 16 06",
        "D": "00 30 41 45 36 06/11 15 35 31",
        "6": "40 10 01 05 16 36 45 43 32 12 11 41/13 33 35 15",
        "2": "00 30 41 43 13 15 45 46 06 02 32 31 01",
        "p": "02 32 43 45 36 16 17 07/13 15 35 33",
        "F": "00 40 41 11 12 32 33 13 16 06",
        "O": "10 30 41 45 36 16 05 01/11 15 35 31",
        "G": "40 10 01 05 16 46 43 23 24 34 35 15 11 41",
    }

    def outlines(text, cx, cy, width):
        span = sum(3 if c == " " else 5 for c in text) - 1
        scale = min(1, width / span)
        x = cx - span * scale / 2
        for c in text:
            if c == " ":
                x += 3 * scale
                continue
            for line in glyphs[c].split("/"):
                yield [(x + int(i) * scale, cy + int(j) - 3) for i, j in line.split()]
            x += 5 * scale

    def path(contours):
        ops = bytearray()
        coords = []
        for contour in contours:
            px = py = None
            for i, (x, y) in enumerate(contour):
                if not (0 <= x <= 42 and 0 <= y <= 24):
                    raise ValueError("badge outside frame")
                if i and x == px:
                    ops.append(8)
                    coords.append(y)
                elif i and y == py:
                    ops.append(6)
                    coords.append(x)
                else:
                    ops.append(4 if i else 2)
                    coords.extend([x, y])
                px, py = x, y
            ops.append(0)
        data = ops + bytes(-len(ops) % 8) + struct.pack(f"<{len(coords)}f", *coords)
        data += bytes(-len(data) % 8)
        return data, len(ops)

    def rect(x, y, X, Y):
        return [(x, y), (X, y), (X, Y), (x, Y)]

    frame = [rect(1, 1, 41, 23)] + [
        r[::-1] for r in (rect(2, 2, 20.5, 11.5), rect(21.5, 2, 40, 11.5), rect(2, 12.5, 40, 22))
    ]
    shapes = {}
    for size, rate, area in names.values():
        shapes[size] = path(outlines(size, 11.25, 6.75, 16.5))
        shapes[rate] = path(outlines(rate, 30.75, 6.75, 16))
        shapes[area] = path(frame + list(outlines(area, 21, 17.25, 35.5)))
    data = bytearray()
    ptrs = {}
    for name, (vector, count) in shapes.items():
        address = arena + len(data)
        desc = address + len(vector)
        ptrs[name] = desc + 24
        data.extend(vector + struct.pack("<5Q", count, address, address + ((count + 7) & ~7), 7, desc))
    headers = {}
    for key, parts in names.items():
        addr = arena + len(data)
        headers[key] = addr
        data.extend(struct.pack("<4HI4x4Q", 11, 42, 24, 0, 3, addr + 24, *(ptrs[p] for p in parts)))
    return headers, bytes(data), names


def display(base, headers):
    """Keep named qualities on the firmware path. Fill only our three missing labels."""
    labels = {
        p[1]: (f"{p[8]} OG", f"{p[8]}x{p[9]} (OG),23.98p", "Apple ProRes 422", f"{p[10]} Mbps nominal")
        for p in OG_PROFILES
    }
    # The list BL passes layout, rectangle, menu kind (w3), row (x4),
    # node (x5), colour state (w7) and layer ([sp]). Preserve the stock
    # call for every other kind, found row and unknown node.
    src = f"""
.text
base:
    cmp w3,#0x1b
    b.ne stock
    ldrh w8,[x4]
    mov w9,#0xffff
    cmp w8,w9
    b.ne stock
    ldrh w8,[x5]
    adr x9,records
1:  ldrh w10,[x9]
    cbz w10,stock
    cmp w10,w8
    b.eq list
    add x9,x9,#10
    b 1b
stock:
    b base + {0x11E7D3DD0 - base}
list:
    adr x8,records
    sub x5,x9,x8
    mov w10,#10
    udiv w5,w5,w10
    adr x8,icons
    ldr x3,[x8,w5,uxtw #3]
    ldrb w6,[sp]
    // 11E76D054 centers an 84-pixel vector in the 64-pixel icon cell.
    ldrh w0,[x0,#8]
    sub w0,w0,#10
    ldrsh w8,[x1,#2]
    ldrsh w9,[x1,#6]
    add w1,w8,w9,asr #1
    sub w1,w1,#24
    mov w2,#0
    mov x5,#0
    ldr x4,palette
    and w7,w7,#255
    cmp w7,#0xf1
    b.eq 2f
    add x4,x4,#8
    cmp w7,#0xf3
    b.ne 3f
    add x4,x4,#16
    b 2f
3:  cmp w7,#0xf2
    b.eq 4f
    sub w7,w7,#2
    cmp w7,#1
    b.hi 2f
    add x4,x4,#8
    b 2f
4:  add x4,x4,#24
2:  ldr x4,[x4]
    str x30,[sp,#-16]!
    bl base + {0x11E803A40 - base}
    ldr x30,[sp],#16
    b base + {0x11E79FA20 - base}
.balign 8
palette: .quad 0x11e9dd9f0

.org 0x100
detail:
    // Before the header path reuses w21 and [sp+0x78]. The displaced
    // load and following compare overwrite w1 and NZCV on both paths.
    cmp w21,#0x1b
    b.ne resume
    mov w1,#0xffff
    cmp w27,w1
    ccmp w25,w1,#0,eq
    ccmp w26,w1,#0,eq
    b.ne resume
    ldr w0,[sp,#0x78]
    adr x9,records
5:  ldrh w1,[x9]
    cbz w1,resume
    cmp w1,w0
    b.eq draw
    add x9,x9,#10
    b 5b
draw:
    stp x19,x20,[sp,#-48]!
    stp x21,x22,[sp,#16]
    stp x24,x30,[sp,#32]
    add x19,x9,#4
    add x20,x9,#10
    mov w0,#0x24c5
    mov w1,#5
    bl base + {0x11E7B99D0 - base}
    and w21,w0,#0xffff
6:  mov w0,w23
    mov w1,w24
    mov w2,#0x48d2
    mov w3,#5
    mov w4,#0xec
    ldrh w5,[x19],#2
    adr x22,records
    add x5,x22,x5
    mov w6,#0
    bl base + {0x11E805B50 - base}
    add w24,w24,w21
    cmp x19,x20
    b.ne 6b
    ldp x24,x30,[sp,#32]
    ldp x21,x22,[sp,#16]
    ldp x19,x20,[sp],#48
resume:
    ldr w1,[sp,#0xa8]
    b base + {OG_LABEL_DETAIL + 4 - base}
.balign 8
records:
"""
    pool = bytearray()
    offsets = {}
    rows = bytearray()
    for qid, strings in labels.items():
        for value in strings:
            if value not in offsets:
                offsets[value] = 10 * len(labels) + 2 + len(pool)
                pool.extend((value + "\0").encode("utf-16le"))
        rows.extend(struct.pack("<5H", qid, *(offsets[v] for v in strings)))
    src += ".byte " + ",".join(map(str, rows + bytes(2) + pool)) + "\n.balign 16,0\n"
    src += "icons: .quad " + ",".join(str(headers[qid]) for qid in labels) + "\n.balign 16,0\n"
    sites = {
        OG_LABEL_LIST: branch(OG_LABEL_LIST, base) | 0x80000000,
        OG_LABEL_DETAIL: branch(OG_LABEL_DETAIL, base + 0x100),
    }
    return assemble(src), {a: struct.pack("<I", v) for a, v in sites.items()}, labels


def quality_list(raw):
    """Keep stock order outside the three full-frame slots. Omit the 43 All-Intra additions."""
    row = struct.Struct("<III")
    rows = list(row.iter_unpack(raw[: 142 * row.size]))
    for qid in (0x1D7, 0x1DD, 0x1E2, 0x1E0, 0x1E5):
        rows.remove((qid, 9, 0))
    # OG_PROFILES is in descending resolution order.
    slots = sorted(rows.index((p[1], 9, 0)) for p in OG_PROFILES)
    for slot, profile in zip(slots, OG_PROFILES):
        rows[slot] = (profile[1], 9, 0)
    return b"".join(row.pack(*entry) for entry in rows) + row.pack(0xFFFF, 0, 0)


def specification(name):
    path = REPO / "已过实拍" / "prores_menu_ram" / (name + ".json")
    spec = json.loads(path.read_text(encoding="utf-8"))
    digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
    if digest != SPEC_DIGESTS[name]:
        raise ValueError(f"unknown {name} specification")
    return spec


def mode_records():
    """Expected 0210 fields for the three donor modes. All changes are RAM only."""

    def words(*values):
        return struct.pack(f"<{len(values)}I", *values)

    hevc = words(0x2BB, 8, 0, 16, 2, 1, 200000000, 2, 0, 1, 0, 0x1053, 0x1053, 0x424F50, 72)
    checks = [(0x11E009BC0, hevc, hevc, "stock HEVC")]
    setup = [
        (0x11D566740 + i, words(old), words(new), "6K encoder setup")
        for i, old, new in [(4, 5728, 5952), (8, 3024, 3968), (64, 189, 248)]
    ]
    for idx, qid, desc, mode, row, res, sid, addr, w, h, rate, kbps in OG_PROFILES:
        source_res, profile, mbps, tag, layout = [
            (22, 2, 1015, 5194834, 68),
            (22, 3, 1522, 4932690, 67),
            (30, 2, 1034, 4672082, 82),
        ][idx - 1]
        original = words(
            mode, 9, 0, 16, 3, profile, mbps * 1000000, 2, source_res, 1, 0, sid, sid, tag, layout
        )
        updated = words(mode, 9, 0, 16, 3, 2, rate * 1000000, 2, res, 1, 0, sid, sid, 0x424F50, 68)
        setup.append((row, original, updated, "mode"))
        if idx != 1:
            sw, sh, preset, bps = (5728, 3024, 8, 1522451628) if idx == 2 else (5776, 3056, 7, 1034172228)

            def encoder(x, y, p, b, k):
                return words(
                    0, x, y, 22, 2, p, 10, 0, 12, 0, 1, b, k, 0, 1001, 1, y // 16, 0, 0, 0, 0, 0, 0, 0
                )

            setup.append(
                (
                    addr,
                    encoder(sw, sh, preset, bps, mbps * 1000),
                    encoder(w, h, 7, kbps * 1000, kbps),
                    "encoder setup",
                )
            )
        donor = words(qid, 9, 11, 0 if idx == 1 else 3, 1, 0, 1, 2, 2 if idx == 2 else 1, 1, 0x264, 0)
        setup.append((desc, donor, words(qid, 9, 10, 0, 1, rate, 1, 2, 1, 1, mode, 0), "menu"))
    return checks, setup


SPEC_DIGESTS = {
    "alli_add": "5b3a2384239a5a86984fda95b0cd3d1ed5e75307bc45dc780a4af7c373bcf3cc",
    "prores_add": "d9efa114cdaf73b593df37827772aad70352c66bb6e72dd66ddb37ec34ac7419",
}
STOCK_HOOKS = {
    0x11C99C890: 0xA9BE53F3,
    0x11C784368: 0x5282CC00,
    0x11C7842C8: 0x5282D200,
    0x11CA8E04C: 0x5282E800,
    0x11CA94F44: 0x97FFA9C3,
    0x11F0457A4: 0x34FFDE01,
}


def live_view(base):
    """Use the native split display for OG. Compact firmware badges encode a fixed codec and rate."""
    # The descriptor builder has already saved LR and loaded the quality ID
    # into w22. Preserve the compact visibility test and stock layout dispatch.
    code = assemble(f"""
.text
hud:
    b select_quality
    b draw
select_quality:
    cmp w22,#0x1db
    b.eq og
    cmp w22,#0x1d4
    b.eq og
    cmp w22,#0x1d8
    b.eq og
    tbnz w0,#6,expanded
    b hud + {0x11E8ACB58 - base}
expanded:
    b hud + {0x11E8ACB20 - base}
og:
    tbnz w0,#6,fields
    bl hud + {0x11E8A38C0 - base}
    tst w0,#0xff
    b.ne fields
    b hud + {0x11E8ACA8C - base}
fields:
    // FW 0210 row 1F1 (C4K ProRes 422, 23.98p), with resolution
    // resources from 13A (6K) and 232 (3840 wide).
    mov w27,#0x3d3c
    mov w8,#0x3d39
    cmp w22,#0x1db
    csel w27,w8,w27,eq
    mov w8,#0x46b2
    cmp w22,#0x1d8
    csel w27,w8,w27,eq
    mov w8,#0x4357
    fmov s8,w8
    mov w26,#0x33e4
    mov w25,#0x33f4
    mov w20,#0x4358
    mov w23,#0
    mov w24,#8
    b hud + {0x11E8ACCB0 - base}
draw:
    // A stock compact descriptor has zero split fields. Only use the
    // split renderer when the compact slot is empty and ProRes is set.
    cbz w20,empty
    b hud + {0x11E8ACE88 - base}
empty:
    mov w8,#0x4357
    cmp w25,w8
    b.ne hidden
    b hud + {0x11E8ACEDC - base}
hidden:
    b hud + {0x11E8ACE30 - base}
""")
    return code, (
        (0x11E8ACB1C, 0x363001E0, base),
        (0x11E8ACE84, 0x34FFFD74, base + 4),
    )


def fixed_layout():
    """Link the image and ordered firmware records for FW 0210."""
    record, entries = recording(FIXED_BASE)
    headers, art, _ = badges(FIXED_BASE + OG_ART)
    ui, sites, _ = display(FIXED_BASE + OG_UI, headers)
    image = bytearray(IMAGE_SIZE)

    def place(start, limit, data):
        if not 0 <= start < start + len(data) <= limit <= IMAGE_SIZE:
            raise ValueError("fixed section overflow")
        image[start : start + len(data)] = data

    place(0, OG_UI, record)
    place(OG_UI, OG_ART, ui)
    hud_offset = 0x1100
    hud, live_sites = live_view(FIXED_BASE + hud_offset)
    place(OG_ART, hud_offset, art)
    place(hud_offset, OG_FMT, hud)

    def words(value):
        return struct.pack("<I", value)

    def qword(value):
        return struct.pack("<Q", value)

    checks, setup = mode_records()
    gates = []
    pointers = []
    for name, dest in [("alli_add", OG_LIST), ("prores_add", OG_FMT)]:
        spec = specification(name)
        (blob,) = spec["blobs"]
        data = bytes.fromhex(blob["data_hex"])
        if len(data) != blob["len"] or hashlib.sha256(data).hexdigest() != blob["sha256"]:
            raise ValueError("menu blob changed")
        if dest == OG_FMT:
            place(OG_FMT, OG_LIST, data)
        else:
            place(OG_LIST, IMAGE_SIZE, quality_list(data))
        for q in spec["qwords"]:
            va, old, new = (int(q[k], 0) for k in ("va", "stock", "patch"))
            if new == int(blob["va"], 0):
                pointers.append((va, qword(old), qword(FIXED_BASE + dest), name))
                continue
            if va in (0x11C99E7D0, 0x11C99E7F8):
                if new & 0xFFFFFFFF != 0x7100201F:
                    raise ValueError("size gate mismatch")
                new = (new & ~0xFFFFFFFF) | 0x7100281F
            gates.append((va, qword(old), qword(new), q["name"]))
    if (len(pointers), len(gates)) != (12, 5):
        raise ValueError("unexpected unlock specification")
    gates.append((RING128_ADDRESS, words(RING128_STOCK), words(RING128_PATCH), "128 MiB ring"))
    hooks = [
        (
            v,
            words(STOCK_HOOKS[v]),
            words(branch(v, d) | (0x80000000 if v == ISP_ACTIVE_SITE else 0)),
            "recording",
        )
        for v, d in entries.items()
    ]
    for v, old in [(OG_LABEL_LIST, "8befff97"), (OG_LABEL_DETAIL, "e1ab40b9")]:
        hooks.append((v, bytes.fromhex(old), sites[v], "display"))
    for va, old, dest in live_sites:
        hooks.append((va, words(old), words(branch(va, dest)), "live view"))
    used = set(range(FIXED_BASE, FIXED_BASE + IMAGE_SIZE, 4))
    plan = checks + setup + gates + hooks + pointers
    for va, old, new, label in plan:
        if va % 4 or len(old) % 4 or len(old) != len(new) or not old:
            raise ValueError("invalid patch extent")
        slots = set(range(va, va + len(old), 4))
        if used & slots:
            raise ValueError("overlapping patch")
        used.update(slots)
        if va < 0x10F926000 or va + len(old) > 0x120000000:
            raise ValueError("outside RAM window")
    return bytes(image), tuple(plan)


class FixedGate:
    """Publish menu pointers last and detach them first on restore."""

    base = FIXED_BASE

    def __init__(self, before):
        self.image, records = fixed_layout()
        if not isinstance(before, bytes) or len(before) != len(self.image):
            raise ValueError("invalid scratch snapshot")
        if any(before) and any(
            (word ^ 0xFFFFFFFF).bit_count() > 4 for (word,) in struct.iter_unpack("<I", before)
        ):
            raise ValueError("scratch contains unfamiliar data")
        self.plan = ((self.base, before, self.image, "fixed image"), *records)

    @staticmethod
    def _check_access(target):
        if target.identity() != ("DC-S9", "0210"):
            raise RuntimeError("wrong model or firmware")
        if not target.quiescent():
            raise RuntimeError("recording or UI active")

    def _state(self, target):
        self._check_access(target)
        values = [target.read(va, len(old)) for va, old, _, _ in self.plan]
        if values == [old for _, old, _, _ in self.plan]:
            return "stock"
        if values == [new for _, _, new, _ in self.plan]:
            return "active"
        raise RuntimeError("mixed or unknown firmware state")

    def _replace(self, target, va, old, new, attempted=None):
        if target.read(va, len(old)) != old:
            raise RuntimeError(f"changed preimage at {va:#x}")
        self._check_access(target)
        # Only claim a site after checking its preimage. A write may land even if its ACK is lost.
        if attempted is not None:
            attempted.append((va, old, new))
        target.write(va, new)
        target.sync(va, len(new))
        if target.read(va, len(new)) != new:
            raise RuntimeError(f"read-back failed at {va:#x}")

    def apply(self, target, *, restore=False):
        """Publish pointers last, detach them first. Repeat operations are read-only."""
        initial = self._state(target)
        desired = "stock" if restore else "active"
        if initial == desired:
            return desired
        changes = [(va, old, new) for va, old, new, _ in self.plan if old != new]
        if restore:
            changes = [(va, new, old) for va, old, new in reversed(changes)]
        if self._state(target) != initial:
            raise RuntimeError("state changed during preflight")
        attempted = []
        try:
            for va, old, new in changes:
                self._replace(target, va, old, new, attempted)
            if self._state(target) != desired:
                raise RuntimeError("incomplete publication")
        except (Exception, KeyboardInterrupt):
            self._check_access(target)
            for va, old, new in reversed(attempted):
                current = target.read(va, len(old))
                if current == old:
                    continue
                if current != new:
                    raise RuntimeError(f"unknown partial write at {va:#x}, retain snapshot")
                self._replace(target, va, new, old)
            if self._state(target) != initial:
                raise RuntimeError("rollback verification failed")
            raise
        return desired


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="optional local output directory")
    args = parser.parse_args()
    template, _ = fixed_layout()
    manifest = {
        "model": "DC-S9",
        "firmware": "0210",
        "link": hex(FIXED_BASE),
        "allocation": len(template),
        "image_bytes": len(template),
        "sha256": hashlib.sha256(template).hexdigest(),
    }
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "og-fixed.ram").write_bytes(template)
        (args.out / "og-fixed.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"FW 0210: {len(template)} bytes, SHA-256 {manifest['sha256']}")
