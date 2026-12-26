"""Menu entries made from what a guest says, which may be hostile."""

import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

from artemis import export                          # noqa: E402
from artemis.config import Problem                  # noqa: E402

HOSTILE = [
    "x; touch /tmp/owned", "$(touch /tmp/owned)", "`touch /tmp/owned`", "x\nExec=touch /tmp/owned", "x\rExec=sh",
    '"; touch /tmp/owned; "', "%f %U %c", "\\", "\\nExec=sh", "x\u2028Exec=sh", "x\0y", "]\n[Desktop Action a]\nExec=sh",
    "\u202etxt.exe", "'", "&&", "|sh", "a" * 5000, "", "--help", "../../../.bashrc", "/etc/passwd",
]


def png(width=16, height=16, extra=b""):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    picture = zlib.compress(b"".join(b"\0" + b"\x20\x80\xc0\xff" * width for _ in range(height)))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + extra +
            chunk(b"IDAT", picture) + chunk(b"IEND", b""))


def parse(text):
    """A strict reader: one group, known keys, no key twice."""
    lines = text.splitlines()
    assert lines[0] == "[Desktop Entry]"
    values = {}
    for line in lines[1:]:
        key, value = line.split("=", 1)
        assert re.fullmatch(r"[A-Za-z-]+", key) and key not in values, line
        values[key] = value
    return values


def exec_words(value):
    """What a menu runs for an Exec line."""
    value = re.sub(r"\\(.)", lambda m: {"s": " ", "n": "\n", "t": "\t", "r": "\r"}.get(m[1], m[1]), value)
    words = re.findall(r'"((?:[^"\\]|\\.)*)"|([^\s"]+)', value)
    return [(re.sub(r"\\(.)", r"\1", quoted) or plain).replace("%%", "%") for quoted, plain in words]


class Export(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(prefix="artemis test ")
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)
        patch = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")})
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("ARTEMIS_HOME", None)
        self.machine = types.SimpleNamespace(name="arch", dir=root / "vm")
        self.program = {"id": "org.gnome.Calculator", "name": "Calculator", "comment": "Do sums", "categories": ["GNOME", "Utility"]}

    def test_entry(self):
        path = export.add(self.machine, self.program, png())
        values = parse(path.read_text())
        self.assertEqual(values["Name"], "Calculator (arch)")
        self.assertEqual(exec_words(values["Exec"])[1:], ["open", "--machine", "arch", "--from-menu", "org.gnome.Calculator"])
        self.assertEqual(values["Categories"], "Utility;")
        self.assertTrue(Path(values["Icon"]).is_file())
        if shutil.which("desktop-file-validate"):
            done = subprocess.run(["desktop-file-validate", str(path)], capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stdout), (0, ""))

    def test_hostile_text_stays_text(self):
        for text in HOSTILE:
            with self.subTest(text=text[:40]):
                program = {"id": "a", "name": text, "comment": text, "categories": [text, "Game"], "wmclass": text}
                values = parse(export.entry("arch", program))
                self.assertEqual(exec_words(values["Exec"])[1:], ["open", "--machine", "arch", "--from-menu", "a"])
                self.assertTrue(values["Name"].endswith(" (arch)"))
                self.assertLess(len(values["Name"]), 200)
                self.assertEqual(values["Categories"], "Game;")
                self.assertTrue(values["Name"].isprintable())

    def test_hostile_ids_are_refused(self):
        for ident in [*HOSTILE, "-x", " x", "x ", "a/b", "a%b", None, 5, ["a"]]:
            if ident == "x\0y" or ident != "a":
                with self.subTest(ident=str(ident)[:40]), self.assertRaises(Problem):
                    export.add(self.machine, {**self.program, "id": ident})
        self.assertEqual(list(export.menu().glob("*")) if export.menu().exists() else [], [])

    def test_launcher_paths_are_quoted(self):
        for path in ["/home/a b/artemis", '/x"y/artemis', "/x$HOME/`id`/artemis", "/x\\y/artemis", "/50%/%f/artemis"]:
            with self.subTest(path=path), mock.patch.object(export, "launcher", lambda: path):
                values = parse(export.entry("arch", self.program))
                self.assertEqual(exec_words(values["Exec"])[0], path)

    def test_foreign_files_are_left_alone(self):
        path = export.menu() / export.file_name("arch", self.program["id"])
        path.parent.mkdir(parents=True)
        path.write_text("[Desktop Entry]\nName=Mine\n")
        with self.assertRaises(Problem):
            export.add(self.machine, self.program)
        self.assertIn("Mine", path.read_text())
        self.assertEqual(export.forget("arch"), [])
        self.assertTrue(path.exists())

    def test_links_are_left_alone(self):
        target = Path(self.dir.name) / "bashrc"
        path = export.menu() / export.file_name("arch", self.program["id"])
        path.parent.mkdir(parents=True)
        for text in ("mine", export.entry("arch", self.program)):
            target.write_text(text)
            path.unlink(missing_ok=True)
            path.symlink_to(target)
            with self.assertRaises(Problem):
                export.add(self.machine, self.program)
            self.assertEqual(target.read_text(), text)

    def test_machines_do_not_mix(self):
        export.add(self.machine, self.program)
        export.add(types.SimpleNamespace(name="ubuntu", dir=self.machine.dir), self.program)
        export.add(self.machine, self.program)                  # again is fine
        self.assertEqual([one["machine"] for one in export.exported()], ["arch", "ubuntu"])
        self.assertEqual(export.forget("arch"), ["org.gnome.Calculator"])
        self.assertEqual([one["machine"] for one in export.exported()], ["ubuntu"])

    def test_forget_touches_only_our_entries_of_that_machine(self):
        self.assertEqual(export.forget("arch"), [])             # there is no menu directory yet
        mine = [export.add(self.machine, {**self.program, "id": ident}) for ident in ("a", "b")]
        other = export.add(types.SimpleNamespace(name="arch-2", dir=self.machine.dir), self.program)
        foreign = export.menu() / "artemis.arch.mine.desktop"
        foreign.write_text("[Desktop Entry]\nName=Mine\n")
        elsewhere = export.menu() / "firefox.desktop"
        elsewhere.write_text(mine[0].read_text())               # ours by its text, not by its name
        link = export.menu() / "artemis.arch.link.desktop"
        link.symlink_to(other)
        self.assertEqual(sorted(export.forget("arch")), ["a", "b"])
        self.assertEqual([path.exists() for path in (*mine, other, foreign, elsewhere, link)], [False, False, True, True, True, True])
        self.assertTrue(link.is_symlink())

    def test_icons(self):
        good = png()
        self.assertEqual(export.check_png(good), good)
        text = b"tEXtComment\0" + b"x" * 20
        extra = struct.pack(">I", len(text) - 4) + text + struct.pack(">I", zlib.crc32(text))
        self.assertEqual(export.check_png(png(extra=extra)), good)
        for bad in (b"", b"<svg/>", good[:-1], good[:40], png(5000, 1), good.replace(b"IDAT", b"IDAX"), b"\x89PNG\r\n\x1a\n",
                    good + b"\0" * export.ICON_LIMIT, "text"):
            self.assertIsNone(export.check_png(bad))

    def test_bad_icon_means_no_icon(self):
        values = parse(export.add(self.machine, self.program, b"<svg onload=x>").read_text())
        self.assertEqual(values["Icon"], "application-x-executable")


if __name__ == "__main__":
    unittest.main()
