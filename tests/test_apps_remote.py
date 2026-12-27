"""The proxy between a browser and TailRemote, without a machine."""

import http.client
import http.server
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from socketserver import ThreadingMixIn, UnixStreamServer
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

from artemis import qemu, remote                    # noqa: E402

SDP = "\r\n".join(["v=0", "m=video 41887 UDP/TLS/RTP/SAVPF 116", "c=IN IP4 10.0.2.15",
                   "a=candidate:1 1 udp 2122260223 10.0.2.15 41887 typ host generation 0",
                   "a=candidate:2 1 udp 2122260000 10.0.2.15 80 typ host", "a=candidate:3 1 tcp 1 10.0.2.15 9 typ host",
                   "a=candidate:4 1 udp 5 attacker.example 41887 typ srflx", "a=end-of-candidates", ""])


class Answers(unittest.TestCase):
    def test_ports(self):
        self.assertEqual(remote.media_ports(SDP), [41887])          # not 80, which no viewer needs
        self.assertEqual(remote.media_ports("a=candidate:1 1 udp 1 1.2.3.4 99999 typ host"), [])

    def test_addresses(self):
        text = remote.readdress(SDP, {41887: [("127.0.0.1", 50000), ("192.0.2.7", 50001)]})
        found = [line for line in text.split("\r\n") if "candidate:" in line]
        self.assertEqual([line.split()[4:6] for line in found], [["127.0.0.1", "50000"], ["192.0.2.7", "50001"]])
        self.assertGreater(int(found[0].split()[3]), int(found[1].split()[3]))
        self.assertNotIn("attacker", text)


class Backend(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen = []

    def log_message(self, *_):
        pass

    def address_string(self):
        return "unix"

    def do_GET(self):
        self.seen.append((self.command, self.path, self.rfile.read(int(self.headers.get("Content-Length") or 0))))
        data = json.dumps({"sdp": SDP, "sessionID": "x"}).encode() if self.path == "/api/offer" else b"page" * 50000
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Set-Cookie", "tr_auth=1; HttpOnly")
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET


class Server(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True

    def get_request(self):
        request, _ = super().get_request()
        return request, ("unix", 0)


class Forwards:
    published = None

    def __init__(self):
        self.added = []

    def add(self, port, firefox=False):
        self.added.append((port, firefox))
        return [("127.0.0.1", 50000)]


class Proxy(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        path = f"{self.dir.name}/s"
        self.backend, self.forwards = Server(path, Backend), Forwards()
        self.proxy = remote.Proxy(0, path, self.forwards)
        Backend.seen.clear()
        for server in (self.backend, self.proxy):
            threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

    def ask(self, method, path, body=None, host=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.proxy.server_port, timeout=5)
        self.addCleanup(connection.close)
        connection.request(method, path, body, {"Host": host or f"127.0.0.1:{self.proxy.server_port}", **headers})
        answer = connection.getresponse()
        return answer.status, answer.read(), answer

    def test_listens_here_only(self):
        self.assertEqual(self.proxy.server_address[0], "127.0.0.1")

    def test_passes_pages_on(self):
        status, data, answer = self.ask("GET", "/t/abc?x=1")
        self.assertEqual((status, len(data), answer.getheader("Set-Cookie")), (200, 200000, "tr_auth=1; HttpOnly"))
        self.ask("POST", "/api/file", b"z" * 300000)
        self.assertEqual([(one[0], one[1], len(one[2])) for one in Backend.seen], [("GET", "/t/abc?x=1", 0), ("POST", "/api/file", 300000)])

    def test_answer_is_made_reachable(self):
        status, data, _ = self.ask("POST", "/api/offer", b"{}")
        self.assertEqual(status, 200)
        self.assertEqual(self.forwards.added, [(41887, False)])
        self.ask("POST", "/api/offer", b"{}", **{"User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:162.0) Gecko/20100101 Firefox/162.0"})
        self.assertEqual(self.forwards.added[1:], [(41887, True)])
        self.assertIn("127.0.0.1 50000 typ host", json.loads(data)["sdp"])
        self.assertEqual(json.loads(data)["sessionID"], "x")

    def test_other_names_are_refused(self):
        for host in ("evil.example", "127.0.0.1", f"evil.example:{self.proxy.server_port}", f"192.0.2.1:{self.proxy.server_port}"):
            self.assertEqual(self.ask("GET", "/", host=host)[0], 403)
        self.assertEqual(Backend.seen, [])

    def test_no_desktop(self):
        self.proxy.upstream = f"{self.dir.name}/gone"
        self.assertEqual(self.ask("GET", "/")[0], 502)


class Ports(unittest.TestCase):
    """Which ports are opened for a viewer."""

    def setUp(self):
        self.opened, self.closed = [], []
        for name, value in (("add_forward", lambda _, entry: self.opened.append(entry)), ("remove_forward", lambda _, entry: self.closed.append(entry))):
            patch = mock.patch.object(qemu, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.forwards = remote.Forwards(None)
        self.addCleanup(self.forwards.close)

    def test_only_loopback_by_default(self):
        with mock.patch.object(remote, "own_address", side_effect=AssertionError), mock.patch.object(remote, "Relay", side_effect=AssertionError):
            places = self.forwards.add(41887)
        self.assertEqual(places, [("127.0.0.1", self.opened[0]["host"])])
        self.assertNotIn("address", self.opened[0])

    def test_firefox_gets_its_own_way_which_ends_with_the_viewer(self):
        with mock.patch.object(remote, "own_address", return_value="127.0.0.5"):
            places = self.forwards.add(41887, firefox=True)
        self.assertEqual([address for address, _ in places], ["127.0.0.1", "127.0.0.5"])
        self.forwards.close()
        self.assertEqual(self.closed, self.opened)

    def test_a_container_uses_only_the_port_that_it_publishes(self):
        forwards = remote.Forwards(None, 7450)
        self.addCleanup(forwards.close)
        self.assertEqual([forwards.add(port) for port in (2000, 2001)], [[("127.0.0.1", 7450)]] * 2)
        self.assertEqual([(entry["address"], entry["host"]) for entry in self.opened], [("0.0.0.0", 7450)] * 2)
        self.assertEqual([entry["guest"] for entry in self.closed], [2000])
        with mock.patch.object(remote, "own_address", return_value="172.18.0.2"), mock.patch.object(remote, "Relay", side_effect=AssertionError):
            self.assertEqual(forwards.add(2005, firefox=True), [("127.0.0.1", 7450), ("172.18.0.2", 7450)])

    def test_old_ports_are_closed(self):
        for port in range(2000, 2000 + remote.VIEWERS + 3):
            self.forwards.add(port)
        self.assertEqual([entry["guest"] for entry in self.closed], [2000, 2001, 2002])


class Start(unittest.TestCase):
    def test_draws_in_software_only_without_a_gpu(self):
        for mode, expected in (("off", 2), ("venus", 1)):
            machine = mock.Mock(config={"helpers": ["tailremote"], "gpu_mode": mode})
            machine.run.return_value = mock.Mock(returncode=0, stdout="a" * 20, stderr="")
            with mock.patch.object(remote, "serving", return_value={"port": 7450, "code": "a" * 20}):
                self.assertEqual(remote.start(machine), (7450, "a" * 20))
            self.assertEqual(machine.run.call_count, expected)
            self.assertEqual("WLR_RENDERER=pixman" in machine.run.call_args_list[0].args[0], mode == "off")


class Handoff(unittest.TestCase):
    ADDRESS = "http://127.0.0.1:7443/t/SECRETCODE"

    @staticmethod
    def get(port, path):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", path)
        answer = connection.getresponse()
        connection.close()
        return answer.status, answer.getheader("Location")

    def test_works_once(self):
        found = []
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            thread = threading.Thread(target=lambda: found.append(remote.redirect_once(server, "/right", self.ADDRESS, 10)))
            thread.start()
            socket.create_connection(("127.0.0.1", port)).close()
            self.assertEqual(self.get(port, "/wrong"), (404, None))
            self.assertEqual(self.get(port, "/right"), (302, self.ADDRESS))
            thread.join(5)
        self.assertEqual(found, [True])
        with self.assertRaises(OSError):
            self.get(port, "/right")

    def test_the_code_is_no_argument(self):
        def start(argv, **_):
            self.assertNotIn("SECRET", " ".join(argv))
            port, path = argv[1].removeprefix("http://127.0.0.1:").split("/", 1)
            threading.Thread(target=self.get, args=(int(port), "/" + path)).start()

        with mock.patch.object(remote.shutil, "which", return_value="/bin/xdg-open"), mock.patch.dict(os.environ, {"DISPLAY": ":0"}), \
                mock.patch.object(remote.subprocess, "Popen", side_effect=start) as started:
            self.assertTrue(remote.open_browser(self.ADDRESS, 10))
        started.assert_called_once()

    def test_gives_up(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            self.assertFalse(remote.redirect_once(server, "/x", self.ADDRESS, 0.1))


class Relays(unittest.TestCase):
    def test_only_this_computer(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as target, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as viewer, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as stranger:
            for sock, address in ((target, "127.0.0.1"), (viewer, "127.0.0.5"), (stranger, "127.0.0.6")):
                sock.settimeout(2)
                sock.bind((address, 0))
            relay = remote.Relay("127.0.0.5", target.getsockname()[1])
            stranger.sendto(b"no", ("127.0.0.5", relay.port))
            viewer.sendto(b"hello", ("127.0.0.5", relay.port))
            data, back = target.recvfrom(100)
            self.assertEqual(data, b"hello")
            target.sendto(b"video", back)
            self.assertEqual(viewer.recvfrom(100), (b"video", ("127.0.0.5", relay.port)))
            relay.close()
            for _ in range(100):                    # the port is free again
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as test:
                    try:
                        test.bind(("127.0.0.5", relay.port))
                        return
                    except OSError:
                        time.sleep(0.02)
            self.fail("The relay still listens.")


if __name__ == "__main__":
    unittest.main()
