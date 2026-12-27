#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""usb_mode.py - show the USB identity of a connected DC-S9 and leave serial mode (Windows).

LUMIX Flow, LUMIX Tether and OmniCineControl need the camera's PTP identity. The mod tools use two others:

    04DA:2382   PTP, [USB Mode] PC(Tether)    remote-control apps work
    04DA:FFFE   serial console                 RAM word 9340 = 1; no PTP
    04DA:2370   service mode                   camera started with the three-key combination; no PTP

    python -X utf8 tools/usb_mode.py status              only looks at Windows' device list, sends nothing
    python -X utf8 tools/usb_mode.py restore             reads the selector, writes nothing
    python -X utf8 tools/usb_mode.py restore --confirm   sets it to 0 and reads it back

`mlservice.py disable-console` can only talk to 04DA:2370, so it cannot leave serial mode; this can.
"""
import argparse
import re
import sys

VID, PID_PTP, PID_SERVICE, PID_SERIAL = 0x04DA, 0x2382, 0x2370, 0xFFFE
SELECTOR = 0x9340
MEANING = {
    PID_PTP: "PTP / PC(Tether): remote-control apps can connect",
    PID_SERIAL: "serial console: remote-control apps CANNOT connect",
    PID_SERVICE: "service mode: remote-control apps CANNOT connect",
}
NEXT_STEPS = """Next:
  1. Unplug USB, switch the camera off, take the battery out for 30 seconds.
     (This also removes everything that was loaded over serial.)
  2. Switch on normally, WITHOUT Playback + AF-ON + Down.
  3. Set [USB Mode] to [PC(Tether)], then connect the phone or tablet.
  To check on the PC: `usb_mode.py status` should show 04DA:2382."""


def parse_selector(reply):
    """The value stands alone on a line; the echoed command also contains hex digits."""
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", reply.decode("utf-8", "replace"))
    found = re.findall(r"(?m)^[ \t]*([0-9A-Fa-f]{1,4})[ \t]*\r?$", text)
    if len(found) != 1:
        raise RuntimeError("cannot read the selector from the reply: %r" % text[:120])
    return int(found[0], 16)


def clear_selector(console, confirm):
    """-> True once the selector is 0. Writes only with confirm, and only over a value of exactly 1."""
    console.command("", timeout=1.0)
    identity = console.command("version", timeout=2.0).decode("utf-8", "replace")
    if not (re.search(r"Modelname:\s+DC-S9", identity) and re.search(r"Version:\s+0210", identity)):
        raise RuntimeError("this is not a DC-S9 with FW 0210; nothing was written")
    value = parse_selector(console.command("read_ow %x" % SELECTOR))
    print("selector 9340 = 0x%04X" % value)
    if value == 0:
        return True
    if value != 1:
        raise RuntimeError("unexpected selector value; nothing was written")
    if not confirm:
        print("Nothing written. Run again with --confirm to set it to 0.")
        return False
    console.command("write_ow %x %04x" % (SELECTOR, 0))
    value = parse_selector(console.command("read_ow %x" % SELECTOR))
    if value != 0:
        raise RuntimeError("the selector is still 0x%04X" % value)
    print("selector 9340 = 0x0000, read back")
    return True


def present_pids():
    import mlusb
    ids = [mlusb._vid_pid(p) for p in mlusb._interfaces(mlusb.USB_DEVICE_GUID)]
    # The serial driver may not publish the plain USB interface, so look at the COM ports too.
    pids = {i[1] for i in ids if i and i[0] == VID}
    return sorted(pids | ({PID_SERIAL} if serial_ports() else set()))


def serial_ports():
    """COM ports that are present now and belong to 04DA:FFFE."""
    import winreg
    import mlconsole
    present, out = {name for name, _device in mlconsole.list_ports()}, []
    root = r"SYSTEM\CurrentControlSet\Enum\USB\VID_%04X&PID_%04X" % (VID, PID_SERIAL)
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root) as key:
            for i in range(winreg.QueryInfoKey(key)[0]):
                try:
                    with winreg.OpenKey(key, winreg.EnumKey(key, i) + r"\Device Parameters") as sub:
                        port = winreg.QueryValueEx(sub, "PortName")[0]
                except OSError:
                    continue
                if port in present:
                    out.append(port)
    except OSError:
        pass
    return out


def cmd_status():
    pids = present_pids()
    if not pids:
        print("No Panasonic camera on USB. Switch it on, then plug in the cable.")
        return 1
    for pid in pids:
        print("%04X:%04X  %s" % (VID, pid, MEANING.get(pid, "unknown mode; check [USB Mode] on the camera")))
    if PID_SERIAL in pids:
        print("To leave it: python -X utf8 tools/usb_mode.py restore --confirm")
    elif PID_SERVICE in pids:
        print(NEXT_STEPS)
    return 0


def cmd_restore(port, confirm):
    ports = [port] if port else serial_ports()
    if len(ports) != 1:
        if not ports and PID_SERVICE in present_pids():
            print("The camera is in service mode, not serial mode; there is no console to talk to.")
            print(NEXT_STEPS)
        else:
            print("Expected one DC-S9 serial port, found %d. Run `status`, or give --port COMx." % len(ports))
        return 1
    import mlconsole
    console = mlconsole.Console(ports[0], trace=False)
    try:
        done = clear_selector(console, confirm)
    finally:
        console.close()
    if done:
        print(NEXT_STEPS)
    return 0


def main():
    ap = argparse.ArgumentParser(description="DC-S9 USB identity: show it, or leave serial mode")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p = sub.add_parser("restore")
    p.add_argument("--port", help="COMx; default: the port of 04DA:FFFE")
    p.add_argument("--confirm", action="store_true", help="write the selector; without it, only read")
    a = ap.parse_args()
    try:
        return cmd_status() if a.cmd == "status" else cmd_restore(a.port, a.confirm)
    except (OSError, RuntimeError) as exc:
        print("FAILED: %s" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
