# -*- coding: utf-8 -*-
"""Offline tests of usb_mode.py: python -X utf8 tools/test_usb_mode.py"""
import unittest

import usb_mode as u


class FakeConsole:
    def __init__(self, value=1, model="DC-S9", version="0210", stuck=False):
        self.value, self.model, self.version, self.stuck, self.sent = value, model, version, stuck, []

    def command(self, text, timeout=2.0, idle=0.25):
        self.sent.append(text)
        out = ""
        if text == "version":
            out = "Modelname: %s\r\nVersion: %s\r\n" % (self.model, self.version)
        elif text == "read_ow 9340":
            out = "%04x\r\n" % self.value
        elif text.startswith("write_ow 9340 ") and not self.stuck:
            self.value = int(text.split()[2], 16)
        return (text + "\r\n" + out + "\x1b[0m# ").encode()

    def writes(self):
        return [t for t in self.sent if t.startswith("write")]


class Tests(unittest.TestCase):
    def test_clears_and_reads_back(self):
        c = FakeConsole()
        self.assertTrue(u.clear_selector(c, True))
        self.assertEqual((c.value, c.writes()), (0, ["write_ow 9340 0000"]))

    def test_no_write_without_confirm(self):
        c = FakeConsole()
        self.assertFalse(u.clear_selector(c, False))
        self.assertEqual(c.writes(), [])

    def test_already_off(self):
        c = FakeConsole(0)
        self.assertTrue(u.clear_selector(c, True))
        self.assertEqual(c.writes(), [])

    def test_refuses_without_writing(self):
        for c in (FakeConsole(model="DC-S5"), FakeConsole(version="0200"), FakeConsole(0x1234)):
            with self.assertRaises(RuntimeError):
                u.clear_selector(c, True)
            self.assertEqual(c.writes(), [])

    def test_reports_a_write_that_did_not_stick(self):
        with self.assertRaises(RuntimeError):
            u.clear_selector(FakeConsole(stuck=True), True)

    def test_unreadable_reply(self):
        with self.assertRaises(RuntimeError):
            u.parse_selector(b"read_ow 9340\r\nerror\r\n")


if __name__ == "__main__":
    unittest.main()
