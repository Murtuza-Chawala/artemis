"""Core logic that needs no VM. Run: python3 -m unittest discover -s tests"""

import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

from artemis import cli, config, create, doctor, guest, images, qemu, seed  # noqa: E402
from artemis.config import Problem  # noqa: E402

CONFIG = {"name": "one", "stage": "ready", "memory": 4, "cpus": 2, "gpu_mode": "venus", "render_node": "/dev/dri/renderD128",
          "resolution": [1600, 900], "mac": "52:54:00:00:00:01", "ssh_port": 2200, "uid": 1000}


class Home(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name, "home")
        runtime = Path(self.temporary.name, "run")
        runtime.mkdir()
        patch = mock.patch.dict(os.environ, {"ARTEMIS_HOME": str(self.home), "XDG_RUNTIME_DIR": str(runtime)})
        patch.start()
        self.addCleanup(patch.stop)

    def machine(self, name="one", **changes):
        (self.home / name).mkdir(parents=True, exist_ok=True)
        machine = guest.Machine(name)
        machine.save(**{**CONFIG, "name": name, **changes})
        return machine


class Names(Home):
    def test_names(self):
        for good in ("a", "arch", "my-vm-2"):
            self.assertEqual(config.check_name(good), good)
        for bad in ("", "-a", "a-", "A", "a/b", "..", "images", "a" * 41, "a\n"):
            with self.assertRaises(Problem, msg=bad):
                config.check_name(bad)

    def test_default(self):
        with self.assertRaisesRegex(Problem, "artemis create"):
            config.default_name()
        self.machine("one")
        self.assertEqual(config.default_name(), "one")
        self.machine("two")
        with self.assertRaisesRegex(Problem, "several"):
            config.default_name()
        config.set_default("two")
        self.assertEqual(guest.Machine.load().name, "two")

    def test_unfinished(self):
        self.machine(stage="drivers")
        guest.Machine.load("one")
        with self.assertRaisesRegex(Problem, "artemis create one"):
            guest.Machine.load("one", finished=True)

    def test_changes_from_two_commands_are_kept(self):
        first, second = self.machine(), guest.Machine("one")
        first.save(cpus=3)
        second.save(memory=5)
        self.assertEqual((guest.Machine("one").config["cpus"], guest.Machine("one").config["memory"]), (3, 5))

    def test_lock(self):
        machine = self.machine()
        with machine.lock(), self.assertRaisesRegex(Problem, "Another artemis"):
            with guest.Machine("one").lock():
                pass

    def test_runtime_directory_must_be_private(self):
        base = Path(os.environ["XDG_RUNTIME_DIR"], "artemis")
        base.mkdir()
        base.chmod(0o777)
        with self.assertRaisesRegex(Problem, "not private"):
            config.runtime_dir("/x")


class Images(Home):
    def test_checksum_formats(self):
        a, b = "a" * 64, "b" * 128
        self.assertEqual(images.find_checksum(f"{a} *x.img\n{'c' * 64} *y.img\n", "x.img"), a)
        self.assertEqual(images.find_checksum(f"{b}  x.img\n", "x.img"), b)
        self.assertEqual(images.find_checksum(f"# x.img: 3 bytes\nSHA256 (x.img) = {a}\n", "x.img"), a)
        for text in ("", f"{a}  other\n", f"{a[:-1]}  x.img\n", f"{a}  x.img.sig\n"):
            with self.assertRaises(Problem):
                images.find_checksum(text, "x.img")

    def serve(self, files):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, self.headers.get("Range")))
                data = files.get(self.path[1:])
                if data is None:
                    return self.send_error(404)
                begin = int((self.headers.get("Range") or "bytes=0-")[6:-1])
                self.send_response(206 if begin else 200)
                self.send_header("Content-Length", str(len(data) - begin))
                self.end_headers()
                self.wfile.write(data[begin:])

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        source = images.Distro("Test", f"http://127.0.0.1:{server.server_port}/", "x.img", "SUMS")
        patch = mock.patch.dict(images.DISTROS, {"test": source})
        patch.start()
        self.addCleanup(patch.stop)
        return requests

    def test_download_continues_and_is_reused(self):
        data = os.urandom(5000)
        checksum = hashlib.sha256(data).hexdigest()
        requests = self.serve({"x.img": data, "SUMS": f"{checksum}  x.img\n".encode()})
        part = images.directory() / f"test-{checksum[:16]}.part"
        part.write_bytes(data[:1234])
        with mock.patch.object(images, "say"):
            path = images.get("test")
            self.assertEqual(path.read_bytes(), data)
            self.assertIn(("/x.img", "bytes=1234-"), requests)
            count = len(requests)
            self.assertEqual(images.get("test"), path)
        self.assertEqual(requests[count:], [("/SUMS", None)])
        self.assertEqual(images.unused(), [path])
        self.machine(image=path.name)
        self.assertEqual(images.unused(), [])

    def test_wrong_checksum_is_deleted(self):
        self.serve({"x.img": b"bad", "SUMS": f"{'0' * 64}  x.img\n".encode()})
        with mock.patch.object(images, "say"), self.assertRaisesRegex(Problem, "doesn't match"):
            images.get("test")
        self.assertEqual([path for path in images.directory().iterdir() if path.suffix in (".part", ".qcow2")], [])


class CommandLine(Home):
    def options(self, **changes):
        base = {"seed": False, "passt": True, "share": False, "sound": None}
        extra = {key: changes.pop(key) for key in list(changes) if key in base}
        return qemu.command({**CONFIG, **changes}, Path("/m/a,b"), Path("/r"), "/proc/self/fd/9", **{**base, **extra})

    def after(self, argv, word):
        return [argv[index + 1] for index, item in enumerate(argv) if item == word]

    def test_gpu_modes(self):
        for mode, there, gone in (("venus", "venus=on", "native"), ("native", "drm_native_context=on", "venus=on")):
            device = next(item for item in self.after(self.options(gpu_mode=mode), "-device") if "gpu" in item)
            self.assertIn(there, device)
            self.assertNotIn(gone, device)
            self.assertIn("xres=1600,yres=900", device)
        off = self.options(gpu_mode="off", render_node=None)
        self.assertEqual(self.after(off, "-display"), ["none"])
        self.assertFalse(any("-gl-" in item for item in off))

    def test_listens_on_loopback_only(self):
        forwards = [{"guest": 80, "host": 8081, "proto": "tcp"}, {"guest": 53, "host": 5353, "proto": "udp"}]
        network = self.after(self.options(passt=False, forwards=forwards), "-netdev")[0]
        self.assertEqual(network, "user,id=net,hostfwd=tcp:127.0.0.1:2200-:22,hostfwd=tcp:127.0.0.1:8081-:80,hostfwd=udp:127.0.0.1:5353-:53")
        for item in self.options():
            self.assertNotIn("0.0.0.0", item)

    def test_disk_waits_for_the_drive_once_finished(self):
        disk = lambda **changes: next(item for item in self.after(self.options(**changes), "-drive") if "id=disk" in item)  # noqa: E731
        self.assertNotIn("unsafe", disk())
        self.assertIn("cache=unsafe", disk(stage="new"))
        self.assertIn("file=/m/a,,b/disk.qcow2", disk())

    def test_sandbox(self):
        self.assertTrue(self.after(self.options(), "-sandbox")[0].startswith("on,"))

    def test_secrets_stay_out_of_qemu(self):
        with mock.patch.dict(os.environ, {"API_TOKEN": "x", "MESA_DEBUG": "1", "HOME": "/h"}, clear=True):
            self.assertEqual(qemu.environment(), {"MESA_DEBUG": "1", "HOME": "/h"})

    def test_nameserver(self):
        self.assertEqual(qemu.nameserver("# x\nnameserver fe80::1\nnameserver 127.0.0.53\nnameserver 1.1.1.1\n"), "127.0.0.53")
        self.assertIsNone(qemu.nameserver("search x\n"))


class State(Home):
    def test_stale_process_id(self):
        machine = self.machine()
        file = machine.runtime / "qemu.pid"
        for text in ("", "nonsense", f"{os.getpid()} 1", "999999999 1"):
            file.write_text(text)
            self.assertFalse(machine.running, text)
        file.write_text(f"{os.getpid()} {qemu.birth(os.getpid())}")
        self.assertTrue(machine.running)

    def test_forward_is_remembered(self):
        machine = self.machine()
        port = machine.forward(8080)
        self.assertEqual(machine.forward(8080), port)
        self.assertEqual(guest.Machine("one").config["forwards"], [{"guest": 8080, "host": port, "proto": "tcp"}])
        machine.unforward(port)
        self.assertEqual(guest.Machine("one").config["forwards"], [])

    def test_ssh_checks_the_guest(self):
        words = self.machine().ssh_argv("-L", "1:127.0.0.1:2")
        self.assertIn("StrictHostKeyChecking=yes", words)
        self.assertEqual(words[-3:], ["-L", "1:127.0.0.1:2", "artemis@127.0.0.1"])


class Creating(Home):
    def test_seed(self):
        files = seed.documents("one", 1234, "ssh-ed25519 AAA artemis\n", "PRIVATE\n", "ssh-ed25519 BBB artemis\n", "52:54:00:00:00:01")
        self.assertTrue(files["user-data"].startswith("#cloud-config\n"))
        data = json.loads(files["user-data"].split("\n", 1)[1])
        self.assertEqual((data["users"][0]["name"], data["users"][0]["uid"], data["ssh_pwauth"]), ("artemis", 1234, False))
        self.assertEqual(data["ssh_keys"]["ed25519_private"], "PRIVATE\n")

    def test_gpu_mode(self):
        with mock.patch.object(qemu, "supports_native", return_value=True):
            self.assertEqual([create.mode_for(*case) for case in (("auto", "n"), ("auto", "n", True), ("auto", "n", False), ("venus", "n", True),
                                                                  ("off", None), ("native", "n", False))],
                             ["both", "native", "venus", "venus", "off", "venus"])
        with mock.patch.object(qemu, "supports_native", return_value=False):
            self.assertEqual(create.mode_for("auto", "n", True), "venus")

    def test_native_driver(self):
        venus = "Virtio-GPU Venus (AMD Radeon 8060S Graphics (RADV STRIX_HALO))"
        self.assertFalse(create.is_native([venus, "llvmpipe (LLVM 21, 256 bits)", ""]))
        self.assertTrue(create.is_native([venus, "AMD Radeon 8060S Graphics (RADV STRIX_HALO)"]))

    def test_sharing_everything_is_refused(self):
        for path in ("/", str(Path.home()), str(self.home), str(self.home.parent)):
            self.home.mkdir(exist_ok=True)
            with self.assertRaises(Problem, msg=path):
                create.share_directory(path)

    def test_doctor_knows_the_family(self):
        self.assertEqual(doctor.family('ID=cachyos\nID_LIKE=arch\n'), "arch")
        self.assertEqual(doctor.family('ID=ubuntu\nID_LIKE=debian\n'), "debian")
        self.assertEqual(doctor.family('ID=linuxmint\nID_LIKE="ubuntu debian"\n'), "debian")
        self.assertIsNone(doctor.family("ID=nixos\n"))


class Commands(Home):
    def test_parsing(self):
        options = cli.parser().parse_args(["create", "x", "--memory", "8", "--resolution", "2560x1440"])
        self.assertEqual((options.name, options.memory, options.resolution), ("x", 8, [2560, 1440]))
        for bad in (["create", "--memory", "0"], ["create", "--resolution", "big"], ["create", "--distro", "gentoo"], ["nothing"]):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                cli.parser().parse_args(bad)

    def test_problems_are_one_line(self):
        with mock.patch("sys.stderr") as errors:
            self.assertEqual(cli.main(["start"]), 1)
        self.assertEqual("".join(call.args[0] for call in errors.write.call_args_list), "artemis: There is no machine yet. Create one with: artemis create\n")

    def test_words_after_hyphens_reach_the_command(self):
        with mock.patch.object(cli, "run", side_effect=lambda options: self.assertEqual((options.name, options.rest), ("one", ["ls", "--", "-l"])) or 7):
            self.assertEqual(cli.main(["run", "one", "--", "ls", "--", "-l"]), 7)


if __name__ == "__main__":
    unittest.main()
