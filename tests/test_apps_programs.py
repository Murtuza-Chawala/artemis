"""The program list, and the script in the guest that makes it and starts programs."""

import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

from artemis import apps, windows                   # noqa: E402
from artemis.config import Problem                  # noqa: E402

spec = importlib.util.spec_from_file_location("programs", ROOT / "guest/programs.py")
guest = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(guest)


class Lists(unittest.TestCase):
    def test_hostile_lists(self):
        for found in (None, 5, "x", {}, [None, 5, [], {}, {"id": 5, "name": "x"}, {"id": "a"}, {"id": "../x", "name": "x"}]):
            self.assertEqual(apps.checked(found), [])
        one, = apps.checked([{"id": "a", "name": "A\nExec=x\u202e", "comment": None, "categories": [5, "Game"], "wmclass": 7, "extra": "x"}])
        self.assertEqual(one, {"id": "a", "name": "A Exec=x", "comment": "", "categories": ["Game"], "wmclass": "", "terminal": False})
        self.assertLessEqual(len(apps.checked([{"id": f"a{n}", "name": "x"} for n in range(6000)])), apps.PROGRAMS)

    def test_match(self):
        known = [{"id": ident, "name": name} for ident, name in
                 (("org.gnome.Calculator", "Calculator"), ("org.gnome.TextEditor", "Text Editor"), ("a.Files", "Files"), ("b.Files", "Files"))]
        for word in ("org.gnome.Calculator", "calculator", "CALC", "Calculator"):
            self.assertEqual(apps.match(known, word)["id"], "org.gnome.Calculator")
        self.assertEqual(apps.match(known, "texteditor")["id"], "org.gnome.TextEditor")
        self.assertIsNone(apps.match(known, "vkcube"))
        with self.assertRaises(Problem):
            apps.match(known, "files")


class Guest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        (self.root / "applications/kde").mkdir(parents=True)
        self.env = {"XDG_DATA_HOME": str(self.root / "none"), "XDG_DATA_DIRS": str(self.root), "HOME": str(self.root), "PATH": os.environ["PATH"]}

    def add(self, name, text):
        (self.root / "applications" / name).write_text("[Desktop Entry]\nType=Application\n" + text)

    def script(self, *words, **options):
        return subprocess.run([sys.executable, "-B", str(ROOT / "guest/programs.py"), *words], env=self.env, capture_output=True, text=True, timeout=20, **options)

    def test_list(self):
        self.add("good.desktop", "Name=Good\\sone\nExec=sh %U\nCategories=Game;Utility;\n[Desktop Action x]\nName=Other\nExec=bad")
        self.add("kde/nested.desktop", "Name=Nested\nExec=sh")
        self.add("hidden.desktop", "Name=Hidden\nExec=sh\nNoDisplay=true")
        self.add("missing.desktop", "Name=Missing\nExec=sh\nTryExec=/nonexistent")
        self.add("broken.desktop", "\0\0")
        found = {one["id"]: one for one in json.loads(self.script("list").stdout)}
        self.assertLessEqual({"good", "kde-nested"}, set(found))
        self.assertFalse({"hidden", "missing", "broken"} & set(found))
        self.assertEqual((found["good"]["name"], found["good"]["categories"]), ("Good one", ["Game", "Utility"]))

    def test_speaks_wayland(self):
        for text, expected in (("\tlibwayland-client.so.0 => /lib/x (0x1)\n", True), ("\tlibX11.so.6 => /lib/x (0x1)\n", False), ("", False)):
            with mock.patch.object(guest.subprocess, "run", return_value=types.SimpleNamespace(stdout=text)):
                self.assertEqual(guest.speaks_wayland("sh"), expected)

    def test_command(self):
        entry = {"Name": "It", "Exec": 'app "a b" --x=%u %% %i %c %f', "Icon": "pic"}
        self.assertEqual(guest.command(entry, "/x.desktop", ["one two"]),
                         ["app", "a b", "--x=one two", "%", "--icon", "pic", "It", "one two"])
        self.assertEqual(guest.command({"Name": "It", "Exec": "app"}, "/x", ["y"]), ["app", "y"])

    def test_run(self):
        self.add("hello.desktop", "Name=Hello\nExec=sh -c \"echo $XDG_SESSION_TYPE; exit 3\"")
        done = self.script("run", "hello")
        self.assertEqual((done.returncode, done.stdout), (3, "wayland\n"))
        self.assertIn(windows.STARTED, done.stderr)
        self.assertEqual(windows.ENDED.search(done.stderr)[1], "3")
        done = self.script("run", "nonexistent-program")
        self.assertEqual(done.returncode, 127)
        self.assertNotIn(windows.STARTED, done.stderr)


class Commands(unittest.TestCase):
    def machine(self, **config):
        return types.SimpleNamespace(runtime=Path("/run/x"), config={"gpu_mode": "native", **config},
                                     ssh_argv=lambda *extra: ["ssh", *extra, "artemis@127.0.0.1"])

    def command(self, known, *words, **config):
        with mock.patch.object(windows, "waypipe", lambda: "/bin/waypipe"), mock.patch.object(windows, "options_of", lambda _: known):
            return windows.command(self.machine(**config), *words)

    def test_words_survive_two_shells(self):
        nasty = ["a b", "$(x)", "`x`", "'", '"', ";", "", "é", "-x", "a\nb"]
        argv = self.command(set(), "app", nasty)
        remote = argv[argv.index("artemis@127.0.0.1") + 1:]
        self.assertEqual(shlex.split(" ".join(remote))[3:], ["app", *nasty])

    def test_options_depend_on_versions(self):
        self.assertEqual(self.command(set(), "app")[:2], ["/bin/waypipe", "ssh"])
        argv = self.command({"--secctx", "--remote-socket"}, "app")
        self.assertLess(argv.index("--secctx"), argv.index("ssh"))

    def test_outcome(self):
        for text, returned, expected in (("artemis: started\nartemis: ended 3\n", 0, 3), ("artemis: started\nartemis: ended 0\n", 0, 0),
                                         ("There is no program named x.\n", 0, 127), ("", 255, 255), ("artemis: started\n", 0, 0)):
            with self.subTest(text=text), tempfile.NamedTemporaryFile("w") as file:
                file.write(text)
                file.flush()
                self.assertEqual(windows.outcome(types.SimpleNamespace(returncode=returned), file.name), expected)

    def test_messages(self):
        with tempfile.NamedTemporaryFile("w+") as file:
            file.write('[1.2 ERR waypipe-server(1) x.rs:1] noise\nartemis: started\nIt broke\nartemis: ended 1\nError: "src/main.rs:1544: noise"\n')
            file.flush()
            self.assertEqual(windows.messages(file.name), "It broke")


if __name__ == "__main__":
    unittest.main()
