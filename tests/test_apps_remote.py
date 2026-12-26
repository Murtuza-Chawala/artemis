"""The proxy between a browser and TailRemote, without a machine."""

import http.client
import http.server
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from socketserver import ThreadingMixIn, UnixStreamServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

from artemis import remote                          # noqa: E402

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
    def __init__(self):
        self.added = []

    def add(self, port):
        self.added.append(port)
        return [("127.0.0.1", 50000)]


class Proxy(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        path = f"{self.dir.name}/s"
        self.backend, self.forwards = Server(path, Backend), Forwards()
        self.proxy = remote.Proxy(0, path, "SECRETCODE", self.forwards)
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
        self.assertEqual(self.forwards.added, [41887])
        self.assertIn("127.0.0.1 50000 typ host", json.loads(data)["sdp"])
        self.assertEqual(json.loads(data)["sessionID"], "x")

    def test_other_names_are_refused(self):
        for host in ("evil.example", "127.0.0.1", f"evil.example:{self.proxy.server_port}", f"192.0.2.1:{self.proxy.server_port}"):
            self.assertEqual(self.ask("GET", "/", host=host)[0], 403)
        self.assertEqual(Backend.seen, [])

    def test_short_links(self):
        path = remote.short_link(self.proxy.server_port, "SECRETCODE").split(str(self.proxy.server_port), 1)[1]
        status, _, answer = self.ask("GET", path)
        self.assertEqual((status, answer.getheader("Location")), (302, "/t/SECRETCODE"))
        self.assertNotIn("SECRETCODE", path)
        old = remote.short_link(1, "SECRETCODE", -5).split(":1", 1)[1]
        wrong = remote.short_link(1, "GUESS").split(":1", 1)[1]
        for bad in (old, wrong, path[:-1] + ("0" if path[-1] != "0" else "1")):
            self.assertEqual(self.ask("GET", bad)[0], 403)
        self.assertEqual(Backend.seen, [])

    def test_no_desktop(self):
        self.proxy.upstream = f"{self.dir.name}/gone"
        self.assertEqual(self.ask("GET", "/")[0], 502)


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
