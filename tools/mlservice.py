#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""mlservice.py - Panasonic DC-S9 temporary service mode USB bridge (Windows WinUSB).

Implements the exact USB transport and service packet protocol reverse-engineered
from Magic Lumix (USBTransport / ServicePackets / CameraService):
  - Device: VID 0x04DA / PID 0x2370 (Interface Class 0xFF, SubClass 0xA0, Prot 0xB0)
  - Control OUT: bmRequestType=0x40, bRequest=0, wValue=0, wIndex=0|1, len=0 (1500 ms)
  - Bulk OUT:    EP 0x01 (16-byte short or 31-byte CBW, 2000 ms)
  - Bulk IN:     EP 0x81 (2000 ms)

Subcommands:
    probe                   Strictly READ-ONLY handshake: check endpoints, speed,
                            SDCD641 identity, FW info, and RAM/EEPROM word 9340.
    enable-console --confirm
                            Verify stock FW0210 & 9340==0000, set ONLY RAM word
                            9340=1 (zero flash/EEPROM write), verify diff, then
                            prompt user to unplug & replug USB (camera stays ON).
    disable-console --confirm
                            Reset RAM word 9340=0 (RAM-only).

Pure ctypes against kernel32 / setupapi / winusb; no external packages required.
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import struct
import sys
import time

import mlusb

# Win32 / WinUSB constants
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x01
FILE_SHARE_WRITE = 0x02
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
FILE_FLAG_OVERLAPPED = 0x40000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

PIPE_TRANSFER_TIMEOUT = 0x03
DEVICE_SPEED = 0x01
SPEED_NAMES = {1: "Low (USB 1.0)", 2: "Full (USB 1.1)", 3: "High (USB 2.0)", 4: "SuperSpeed (USB 3.x)"}

EP_OUT = 0x01
EP_IN = 0x81

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
winusb = ctypes.WinDLL("winusb", use_last_error=True)


class WINUSB_SETUP_PACKET(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("RequestType", ctypes.c_ubyte),
        ("Request", ctypes.c_ubyte),
        ("Value", ctypes.c_ushort),
        ("Index", ctypes.c_ushort),
        ("Length", ctypes.c_ushort),
    ]


class USB_INTERFACE_DESCRIPTOR(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("bLength", ctypes.c_ubyte),
        ("bDescriptorType", ctypes.c_ubyte),
        ("bInterfaceNumber", ctypes.c_ubyte),
        ("bAlternateSetting", ctypes.c_ubyte),
        ("bNumEndpoints", ctypes.c_ubyte),
        ("bInterfaceClass", ctypes.c_ubyte),
        ("bInterfaceSubClass", ctypes.c_ubyte),
        ("bInterfaceProtocol", ctypes.c_ubyte),
        ("iInterface", ctypes.c_ubyte),
    ]


class WINUSB_PIPE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PipeType", ctypes.c_int),
        ("PipeId", ctypes.c_ubyte),
        ("MaximumPacketSize", ctypes.c_ushort),
        ("Interval", ctypes.c_ubyte),
    ]


k32.CreateFileW.restype = ctypes.c_void_p
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
k32.CloseHandle.restype = wt.BOOL
k32.CloseHandle.argtypes = [ctypes.c_void_p]

winusb.WinUsb_Initialize.restype = wt.BOOL
winusb.WinUsb_Initialize.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
winusb.WinUsb_Free.restype = wt.BOOL
winusb.WinUsb_Free.argtypes = [ctypes.c_void_p]
winusb.WinUsb_QueryInterfaceSettings.restype = wt.BOOL
winusb.WinUsb_QueryInterfaceSettings.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.POINTER(USB_INTERFACE_DESCRIPTOR)]
winusb.WinUsb_QueryPipe.restype = wt.BOOL
winusb.WinUsb_QueryPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_ubyte, ctypes.POINTER(WINUSB_PIPE_INFORMATION)]
winusb.WinUsb_QueryDeviceInformation.restype = wt.BOOL
winusb.WinUsb_QueryDeviceInformation.argtypes = [ctypes.c_void_p, wt.ULONG, ctypes.POINTER(wt.ULONG), ctypes.c_void_p]
winusb.WinUsb_SetPipePolicy.restype = wt.BOOL
winusb.WinUsb_SetPipePolicy.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, wt.ULONG, wt.ULONG, ctypes.c_void_p]
winusb.WinUsb_ControlTransfer.restype = wt.BOOL
winusb.WinUsb_ControlTransfer.argtypes = [
    ctypes.c_void_p, WINUSB_SETUP_PACKET, ctypes.c_void_p, wt.ULONG,
    ctypes.POINTER(wt.ULONG), ctypes.c_void_p,
]
winusb.WinUsb_WritePipe.restype = wt.BOOL
winusb.WinUsb_WritePipe.argtypes = [
    ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_void_p, wt.ULONG,
    ctypes.POINTER(wt.ULONG), ctypes.c_void_p,
]
winusb.WinUsb_ReadPipe.restype = wt.BOOL
winusb.WinUsb_ReadPipe.argtypes = [
    ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_void_p, wt.ULONG,
    ctypes.POINTER(wt.ULONG), ctypes.c_void_p,
]


# ---- ServicePackets (byte-exact from MagicLumix 0x10009c310..0x10009d360) ----

def pkt_short(cmd: int) -> bytearray:
    buf = bytearray(16)
    buf[0] = 0x08
    buf[1] = 0x00
    buf[2] = 0xFF
    buf[3] = cmd & 0xFF
    buf[14] = sum(buf[1:14]) & 0xFF
    buf[15] = 0x00
    return buf


def decode_short(resp: bytes, expected_cmd: int) -> bytes:
    if len(resp) != 16:
        raise RuntimeError(f"short reply len={len(resp)} (expected 16): {resp.hex(' ')}")
    if resp[0] != 0x08 or resp[1] != 0x00 or resp[2] != 0xFF or resp[3] != (expected_cmd & 0xFF):
        raise RuntimeError(f"short reply header mismatch (expected 08 00 ff {expected_cmd:02x}): {resp.hex(' ')}")
    if resp[15] != 0x00:
        raise RuntimeError(f"short reply tail byte != 0x00: {resp.hex(' ')}")
    ck = sum(resp[1:14]) & 0xFF
    if resp[14] != ck:
        raise RuntimeError(f"short reply checksum 0x{resp[14]:02x} != calc 0x{ck:02x}: {resp.hex(' ')}")
    return resp[4:14]


def pkt_selector(value: int) -> bytes:
    if value not in (0, 1):
        raise ValueError("selector value must be 0 or 1")
    buf = pkt_short(0x34)
    struct.pack_into("<H", buf, 4, 0x9340)
    struct.pack_into("<H", buf, 6, value)
    buf[8] = 0x10
    buf[14] = sum(buf[1:14]) & 0xFF
    return bytes(buf)


def pkt_cbw(length: int) -> bytearray:
    buf = bytearray(31)
    buf[0:8] = b"USBC\x00\x01\x02\x03"
    struct.pack_into("<I", buf, 8, length)
    buf[12] = 0x80
    buf[14] = 0x0C
    buf[15] = 0xE5
    return buf


def pkt_config(bank: int, live: bool) -> bytes:
    if not ((bank == 0x10) or (bank == 0x11 and not live)):
        raise ValueError(f"unsupported config bank=0x{bank:02x} live={live}")
    buf = pkt_cbw(0x2000)
    buf[17] = 0x3E
    buf[18] = bank
    struct.pack_into("<H", buf, 19, 0x9000)
    struct.pack_into("<H", buf, 21, 0x2000)
    buf[23] = 0x02 if live else 0x00
    return bytes(buf)


def pkt_fw_block() -> bytes:
    buf = pkt_cbw(0x18)
    buf[17] = 0xA3
    return bytes(buf)


def validate_csw(csw: bytes, expected_len: int) -> None:
    if len(csw) != 13:
        raise RuntimeError(f"CSW len={len(csw)} (expected 13): {csw.hex(' ')}")
    if csw[0:8] != b"USBS\x00\x01\x02\x03":
        raise RuntimeError(f"CSW signature mismatch: {csw.hex(' ')}")
    if csw[12] != 0x00:
        raise RuntimeError(f"CSW status=0x{csw[12]:02x} (non-zero): {csw.hex(' ')}")
    residue = struct.unpack_from("<I", csw, 8)[0]
    if residue not in (0, expected_len):
        raise RuntimeError(f"CSW unexpected residue={residue} (expected 0 or {expected_len})")


# ---- WinUSB Transport ----

class S9ServiceUSB:
    def __init__(self, path: str):
        self.path = path
        self.hdev = None
        self.hwu = None

    def open(self):
        h = k32.CreateFileW(
            self.path,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OVERLAPPED,
            None,
        )
        if not h or h == INVALID_HANDLE_VALUE:
            raise OSError(f"CreateFileW failed (err={ctypes.get_last_error()}) on {self.path}")
        self.hdev = h

        hwu = ctypes.c_void_p()
        if not winusb.WinUsb_Initialize(self.hdev, ctypes.byref(hwu)):
            err = ctypes.get_last_error()
            k32.CloseHandle(self.hdev)
            self.hdev = None
            raise OSError(f"WinUsb_Initialize failed (err={err}). Is WinUSB driver bound?")
        self.hwu = hwu

        # Timeouts matching MagicLumix (control 1500 ms, bulk 2000 ms)
        t_ctrl = wt.ULONG(1500)
        t_bulk = wt.ULONG(2000)
        winusb.WinUsb_SetPipePolicy(self.hwu, 0x00, PIPE_TRANSFER_TIMEOUT, 4, ctypes.byref(t_ctrl))
        winusb.WinUsb_SetPipePolicy(self.hwu, EP_OUT, PIPE_TRANSFER_TIMEOUT, 4, ctypes.byref(t_bulk))
        winusb.WinUsb_SetPipePolicy(self.hwu, EP_IN, PIPE_TRANSFER_TIMEOUT, 4, ctypes.byref(t_bulk))

    def close(self):
        if self.hwu:
            winusb.WinUsb_Free(self.hwu)
            self.hwu = None
        if self.hdev:
            k32.CloseHandle(self.hdev)
            self.hdev = None

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def info(self):
        iface = USB_INTERFACE_DESCRIPTOR()
        if not winusb.WinUsb_QueryInterfaceSettings(self.hwu, 0, ctypes.byref(iface)):
            raise OSError(f"WinUsb_QueryInterfaceSettings failed (err={ctypes.get_last_error()})")
        pipes = []
        for i in range(iface.bNumEndpoints):
            pi = WINUSB_PIPE_INFORMATION()
            if winusb.WinUsb_QueryPipe(self.hwu, 0, i, ctypes.byref(pi)):
                pipes.append((pi.PipeId, pi.PipeType, pi.MaximumPacketSize))
        spd = ctypes.c_ubyte(0)
        sz = wt.ULONG(1)
        speed_code = None
        if winusb.WinUsb_QueryDeviceInformation(self.hwu, DEVICE_SPEED, ctypes.byref(sz), ctypes.byref(spd)):
            speed_code = spd.value
        return {
            "interface_num": iface.bInterfaceNumber,
            "class": iface.bInterfaceClass,
            "subclass": iface.bInterfaceSubClass,
            "protocol": iface.bInterfaceProtocol,
            "pipes": pipes,
            "speed_code": speed_code,
            "speed_name": SPEED_NAMES.get(speed_code, f"Unknown({speed_code})"),
        }

    def control(self, w_index: int):
        if w_index not in (0, 1):
            raise ValueError("control wIndex must be 0 or 1")
        sp = WINUSB_SETUP_PACKET(0x40, 0x00, 0x0000, w_index, 0)
        xfer = wt.ULONG(0)
        if not winusb.WinUsb_ControlTransfer(self.hwu, sp, None, 0, ctypes.byref(xfer), None):
            raise OSError(f"WinUsb_ControlTransfer(wIndex={w_index}) failed (err={ctypes.get_last_error()})")

    def bulk_out(self, data: bytes):
        if len(data) not in (16, 31):
            raise ValueError(f"bulk_out length {len(data)} not in (16, 31)")
        buf = ctypes.create_string_buffer(data, len(data))
        xfer = wt.ULONG(0)
        if not winusb.WinUsb_WritePipe(self.hwu, EP_OUT, buf, len(data), ctypes.byref(xfer), None):
            raise OSError(f"WinUsb_WritePipe(0x01) failed (err={ctypes.get_last_error()})")
        if xfer.value != len(data):
            raise OSError(f"short write: {xfer.value} != {len(data)}")

    def bulk_in(self, max_len: int) -> bytes:
        buf = ctypes.create_string_buffer(max_len)
        xfer = wt.ULONG(0)
        if not winusb.WinUsb_ReadPipe(self.hwu, EP_IN, buf, max_len, ctypes.byref(xfer), None):
            raise OSError(f"WinUsb_ReadPipe(0x81) failed (err={ctypes.get_last_error()})")
        return buf.raw[:xfer.value]

    def exchange(self, pkt: bytes, expected_cmd: int) -> bytes:
        self.control(0)
        self.bulk_out(pkt)
        time.sleep(0.1)
        self.control(1)
        resp = self.bulk_in(0x400)
        if resp == b"\x08":
            self.control(1)
            resp = self.bulk_in(0x400)
        return decode_short(resp, expected_cmd)

    def read_cbw(self, cbw: bytes) -> bytes:
        expected_len = struct.unpack_from("<I", cbw, 8)[0]
        self.bulk_out(cbw)
        time.sleep(0.1)
        data = self.bulk_in(max(expected_len, 0x400))
        if len(data) != expected_len:
            raise RuntimeError(f"CBW data len={len(data)} != expected {expected_len}")
        csw = self.bulk_in(0x400)
        if len(csw) == 0:
            csw = self.bulk_in(0x400)
        validate_csw(csw, expected_len)
        return data


def open_single_s9() -> S9ServiceUSB:
    hits = [p for p in mlusb._interfaces(mlusb.USB_DEVICE_GUID) if mlusb._vid_pid(p) == (mlusb.VID, mlusb.PID)]
    if len(hits) != 1:
        raise RuntimeError(f"Expected exactly 1 S9 (04DA:2370), found {len(hits)}")
    return S9ServiceUSB(hits[0])


def read_probe_state(dev: S9ServiceUSB):
    info = dev.info()
    print(f"Interface : #{info['interface_num']} class=0x{info['class']:02X} "
          f"subclass=0x{info['subclass']:02X} prot=0x{info['protocol']:02X}")
    print(f"Endpoints : {[(hex(p[0]), p[1], p[2]) for p in info['pipes']]}")
    print(f"USB Speed : {info['speed_name']}")

    p02 = dev.exchange(bytes(pkt_short(0x02)), 0x03)
    model_id = p02[:7].decode("ascii", "replace")
    print(f"CMD 0x02  : {p02.hex(' ')}  (model_id={model_id!r})")

    p73 = dev.exchange(bytes(pkt_short(0x73)), 0x74)
    print(f"CMD 0x73  : {p73.hex(' ')}  (ascii={p73.decode('ascii', 'replace')!r})")

    a3 = dev.read_cbw(pkt_fw_block())
    print(f"CBW 0xA3  : {a3.hex(' ')}  (ascii={a3.decode('ascii', 'replace')!r})")

    cfg_live = dev.read_cbw(pkt_config(0x10, True))
    cfg_10 = dev.read_cbw(pkt_config(0x10, False))
    cfg_11 = dev.read_cbw(pkt_config(0x11, False))

    w_live = struct.unpack_from("<H", cfg_live, 0x680)[0]
    w_10 = struct.unpack_from("<H", cfg_10, 0x680)[0]
    w_11 = struct.unpack_from("<H", cfg_11, 0x680)[0]
    print(f"Word 9340 : live_RAM=0x{w_live:04X}, saved_0x10=0x{w_10:04X}, saved_0x11=0x{w_11:04X}")

    return {
        "info": info,
        "model_id": model_id,
        "p73": p73,
        "a3": a3,
        "cfg_live": cfg_live,
        "cfg_10": cfg_10,
        "cfg_11": cfg_11,
        "w_live": w_live,
        "w_10": w_10,
        "w_11": w_11,
    }


def cmd_probe(_args):
    with open_single_s9() as dev:
        read_probe_state(dev)
    print("PROBE OK (read-only, zero memory modified).")


def cmd_set_selector(value: int, confirm: bool):
    if not confirm:
        print("Refusing to send RAM selector packet without --confirm.", file=sys.stderr)
        sys.exit(2)
    with open_single_s9() as dev:
        st = read_probe_state(dev)
        if st["model_id"] != "DSCD641":
            raise RuntimeError(f"Model ID {st['model_id']!r} != 'DSCD641'. Aborting.")
        if st["w_live"] not in (0, 1) or st["w_10"] not in (0, 1) or st["w_11"] not in (0, 1):
            raise RuntimeError(
                f"Unexpected selector 9340 values (live=0x{st['w_live']:04X}, "
                f"saved_0x10=0x{st['w_10']:04X}, saved_0x11=0x{st['w_11']:04X}). Aborting."
            )
        saved_on = st["w_10"] != 0 or st["w_11"] != 0
        if value == 1 and saved_on:
            raise RuntimeError(
                f"Saved EEPROM selector already has 0x9340=1 (0x{st['w_10']:04X}/0x{st['w_11']:04X}). "
                "Run 'disable-console --confirm' (or 'write_ow 9340 0' over serial) and power off normally to restore."
            )
        if st["w_live"] == value:
            if value == 1:
                print("RAM word 9340 is ALREADY 0x0001! Keep camera ON (do NOT power off), unplug and reconnect USB cable.")
            elif saved_on:
                print("RAM word 9340 is already 0x0000, while saved EEPROM holds 0x0001. Unplug USB and power OFF normally with the switch to save 0x0000 back to flash.")
            else:
                print("RAM word 9340 is ALREADY 0x0000.")
            return

        print(f"Sending RAM-only selector(0x9340 <- 0x{value:04X}, bank=0x10)...")
        ack = dev.exchange(pkt_selector(value), 0x01)
        print(f"Selector ACK: {ack.hex(' ')}")
        if ack != b"\x00" * 10:
            raise RuntimeError(f"Unexpected non-zero selector ACK: {ack.hex(' ')}")

        # Post-write verification identical to CameraService.enableConsole
        after_live = dev.read_cbw(pkt_config(0x10, True))
        expected_live = bytearray(st["cfg_live"])
        expected_live[0x680] = value & 0xFF
        expected_live[0x681] = 0x00
        if after_live != bytes(expected_live):
            diffs = [i for i in range(len(after_live)) if after_live[i] != expected_live[i]]
            raise RuntimeError(f"Live RAM diff mismatch at offsets: {diffs[:16]}")

        after_10 = dev.read_cbw(pkt_config(0x10, False))
        after_11 = dev.read_cbw(pkt_config(0x11, False))
        if after_10 != st["cfg_10"] or after_11 != st["cfg_11"]:
            raise RuntimeError("Saved config bank changed unexpectedly!")

        print(f"VERIFIED: ONLY RAM byte 0x680 (word 9340) = 0x{value:04X}; saved EEPROM banks 0x10 & 0x11 UNCHANGED (0 bytes modified).")
        if value == 1:
            print(
                "\nNEXT STEP: Keep the camera ON (do NOT switch power OFF before clearing 9340 back to 0 over serial — "
                "normal power-off flushes eep_ow to flash). Unplug and reconnect its USB cable to enumerate COMx."
            )
        elif saved_on:
            print(
                "\nNEXT STEP: Unplug USB and turn the camera OFF normally with the power switch "
                "(do NOT pull the battery first — normal power-off saves 0x9340=0 back to flash), then power back on."
            )


def main():
    p = argparse.ArgumentParser(description="Panasonic DC-S9 temporary service mode WinUSB bridge")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe", help="Read-only handshake & config bank check")
    p_en = sub.add_parser("enable-console", help="Set RAM word 9340=1 (RAM-only, zero flash writes)")
    p_en.add_argument("--confirm", action="store_true", help="Required safety flag")
    p_dis = sub.add_parser("disable-console", help="Reset RAM word 9340=0 (RAM-only)")
    p_dis.add_argument("--confirm", action="store_true", help="Required safety flag")

    args = p.parse_args()
    if args.cmd == "probe":
        cmd_probe(args)
    elif args.cmd == "enable-console":
        cmd_set_selector(1, args.confirm)
    elif args.cmd == "disable-console":
        cmd_set_selector(0, args.confirm)


if __name__ == "__main__":
    main()
