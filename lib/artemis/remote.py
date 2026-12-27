"""The guest's whole desktop in a browser on this computer, through TailRemote.

TailRemote runs unmodified in the guest. Its page and signalling are plain HTTP,
but its pictures come over UDP, from a port that it picks for every viewer and
announces at an address that only exists inside the VM. So a small proxy runs on
the host while the desktop is in use. It passes the web page on through SSH, and
when TailRemote answers a viewer, it opens that one UDP port on 127.0.0.1 and
puts this address into the answer. Nothing listens beyond 127.0.0.1, with one
exception for Firefox: see Relay.
"""

import contextlib
import fcntl
import hmac
import http.client
import http.server
import json
import os
import re
import secrets
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

from . import apps
from . import config as cfg
from .config import Problem, say

GUEST_PORT = 7442
EVERY = "0.0.0.0"
VIEWERS = 4                             # UDP ports kept open, the newest ones
ANSWER_LIMIT = 1 << 20
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade"}


# The answer to a viewer

def media_ports(sdp):
    """The UDP ports that a WebRTC answer offers to send from."""
    return sorted({int(port) for port in re.findall(r"^a=candidate:\S+ \d+ udp \d+ \S+ (\d{1,5}) typ host", sdp, re.M | re.I)
                   if 1024 <= int(port) <= 65535})


def readdress(sdp, places):
    """The answer with the guest's address replaced by ones that this computer
    reaches. places maps the guest's ports to lists of address and port. Other
    ways are dropped."""
    lines = []
    for line in sdp.split("\r\n"):
        if line.lower().startswith("a=candidate:"):
            match = re.fullmatch(r"a=candidate:\S+ (\d+) udp \d+ \S+ (\d{1,5}) typ host.*", line, re.I)
            for number, (address, port) in enumerate(places.get(int(match[2]), []) if match else []):
                lines.append(f"a=candidate:{number + 1} {match[1]} udp {2122260223 - number * 256} {address} {port} typ host generation 0")
        else:
            lines.append(line)
    return "\r\n".join(lines)


def own_address():
    """An address of this computer that isn't 127.0.0.1, or None. No packet is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        with contextlib.suppress(OSError):
            sock.connect(("192.0.2.1", 9))
            address = sock.getsockname()[0]
            return None if address.startswith("127.") else address
    return None


class Relay:
    """Firefox never sends media to 127.0.0.1, neither over UDP nor TCP, only to
    addresses of the network. So while a Firefox shows the desktop, and only then,
    one UDP port is open at this computer's own address.

    It drops everything whose sender isn't that same address. Other computers can't
    pretend to be it: Linux discards packets from the network that carry one of its
    own addresses as their sender. What is let through still has to know the
    session's WebRTC password, and is encrypted."""

    def __init__(self, address, port):
        self.address, self.target = address, ("127.0.0.1", port)
        self.front = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.front.bind((address, 0))
        self.port = self.front.getsockname()[1]
        self.stop, self.stopped = os.pipe()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        backs, viewers = {}, {}         # viewer to socket, and the reverse
        with selectors.DefaultSelector() as ready, self.front:
            ready.register(self.front, selectors.EVENT_READ)
            ready.register(self.stop, selectors.EVENT_READ)
            while True:
                for key, _ in ready.select():
                    if key.fileobj == self.stop:
                        for back in viewers:
                            back.close()
                        return
                    with contextlib.suppress(OSError):
                        if key.fileobj is not self.front:
                            self.front.sendto(key.fileobj.recv(65535), viewers[key.fileobj])
                            continue
                        data, viewer = self.front.recvfrom(65535)
                        if viewer[0] != self.address:
                            continue
                        if viewer not in backs:
                            if len(backs) >= 8:
                                continue
                            back = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                            back.connect(self.target)
                            ready.register(back, selectors.EVENT_READ)
                            backs[viewer], viewers[back] = back, viewer
                        backs[viewer].send(data)

    def close(self):
        os.close(self.stopped)


class Forwards:
    """UDP ports for viewers. They aren't kept in the machine's settings: they end
    with the viewer, this proxy or the machine.

    In a container, published is the one port that the computer's 127.0.0.1 passes on
    under the same number. It is open at every address of the container, for the newest
    viewer: TailRemote serves only one at a time."""

    def __init__(self, machine, published=None):
        self.machine, self.published, self.open, self.lock = machine, published, [], threading.Lock()

    def add(self, port, firefox=False):
        """Open a guest's port. Returns the places where the browser reaches it."""
        from . import qemu
        with self.lock:
            while len(self.open) >= (1 if self.published else VIEWERS):
                self.remove(self.open[0])
            for attempt in range(5):
                entry = {"guest": port, "host": self.published or qemu.free_port("udp"), "proto": "udp"}
                if self.published:
                    entry["address"] = EVERY
                try:
                    qemu.add_forward(self.machine, entry)
                    break
                except Problem:         # another program took the port just now
                    if attempt == 4:
                        raise
            self.open.append(entry)
            places = [("127.0.0.1", entry["host"])]
            if firefox and self.published:      # Docker's containers can be reached at their own address
                places += [(address, entry["host"]) for address in [own_address()] if address]
            elif firefox and (address := own_address()):
                with contextlib.suppress(OSError):
                    entry["relay"] = Relay(address, entry["host"])
                    places.append((address, entry["relay"].port))
            return places

    def remove(self, entry):
        from . import qemu
        self.open.remove(entry)
        if "relay" in entry:
            entry["relay"].close()
        with contextlib.suppress(Problem, OSError, subprocess.SubprocessError):
            qemu.remove_forward(self.machine, entry)

    def close(self):
        with self.lock:
            for entry in list(self.open):
                self.remove(entry)


# The proxy

class Upstream(http.client.HTTPConnection):
    """HTTP over the socket that SSH connects to TailRemote."""

    def __init__(self, path):
        super().__init__("127.0.0.1", timeout=60)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120

    def log_message(self, *_):
        pass                            # addresses contain the access code

    def forward(self):
        server = self.server
        # Another web page can point its own name at 127.0.0.1, but not hide that name.
        if self.headers.get("Host") not in (f"127.0.0.1:{server.server_port}", f"localhost:{server.server_port}"):
            return self.reply(403, b"Open this desktop at its own address.\n")
        if self.headers.get("Transfer-Encoding"):
            return self.reply(411, b"")
        length = self.headers.get("Content-Length", "0")
        if not length.isdecimal():
            return self.reply(400, b"")
        upstream = Upstream(server.upstream)
        try:
            upstream.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
            for name, value in self.headers.items():
                if name.lower() not in HOP:
                    upstream.putheader(name, value)
            upstream.endheaders()
            left = int(length)
            while left:                 # files that are dropped on the page can be large
                block = self.rfile.read(min(left, 1 << 16))
                if not block:
                    return None
                upstream.send(block)
                left -= len(block)
            self.answer(upstream.getresponse())
        except (OSError, http.client.HTTPException):
            self.close_connection = True
            if not getattr(self, "answered", False):
                self.reply(502, b"The desktop doesn't answer. Run: artemis desktop\n")
        finally:
            upstream.close()

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = forward

    def answer(self, response):
        headers = [(name, value) for name, value in response.getheaders() if name.lower() not in HOP]
        if self.path.split("?")[0] == "/api/offer" and response.status == 200:
            data = self.reachable(response.read(ANSWER_LIMIT))
            headers = [(name, value) for name, value in headers if name.lower() != "content-length"]
            self.begin(response.status, headers, len(data))
            self.wfile.write(data)
            return
        self.begin(response.status, headers, None if response.length is None else response.length, response.length is None)
        while self.command != "HEAD" and (block := response.read1(1 << 16)):
            self.wfile.write(block)

    def reachable(self, data):
        """TailRemote's answer with addresses that the browser can reach."""
        try:
            answer = json.loads(data)
            sdp = answer["sdp"]
            firefox = "Firefox/" in self.headers.get("User-Agent", "")
            places = {port: self.server.forwards.add(port, firefox) for port in media_ports(sdp)[:1 if self.server.forwards.published else 2]}
        except (ValueError, KeyError, TypeError):
            return data
        answer["sdp"] = readdress(sdp, places)
        return json.dumps(answer).encode()

    def begin(self, status, headers, length, until_closed=False):
        self.answered = True
        self.send_response_only(status)
        for name, value in headers:
            if name.lower() != "content-length":
                self.send_header(name, value)
        if until_closed:
            self.close_connection = True
            self.send_header("Connection", "close")
        elif length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def reply(self, status, text, **headers):
        self.close_connection = True
        self.begin(status, [("Content-Type", "text/plain"), ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"),
                            ("Connection", "close"), *headers.items()], len(text))
        self.wfile.write(text)


class Proxy(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, upstream, forwards, address="127.0.0.1"):
        super().__init__((address, port), Handler)
        self.upstream, self.forwards = upstream, forwards

    def handle_error(self, request, address):
        pass                            # browsers drop connections all the time


# Starting and stopping

def state_file(machine):
    return machine.runtime / "desktop.json"


def serving(machine):
    """What the running proxy says about itself, or None."""
    try:
        with open(machine.runtime / "desktop.lock", "a") as file:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return None                     # nobody holds it
    except BlockingIOError:
        return cfg.read_json(state_file(machine)) or None


def serve(machine, published=None):
    """Run the proxy until the machine is off or "artemis desktop --stop"."""
    from . import qemu
    code = sys.stdin.readline().strip()
    with open(machine.runtime / "desktop.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        upstream = machine.runtime / "desktop.sock"
        upstream.unlink(missing_ok=True)
        tunnel = subprocess.Popen(machine.ssh_argv("-N", "-o", "ExitOnForwardFailure=yes", "-L", f"{upstream}:127.0.0.1:{GUEST_PORT}"),
                                  stdin=subprocess.DEVNULL)
        forwards = Forwards(machine, published)
        try:
            for _ in range(100):
                if upstream.exists() or tunnel.poll() is not None:
                    break
                time.sleep(0.1)
            port = machine.config.get("desktop_port", 0)
            if published:
                server = Proxy(published, upstream, forwards, EVERY)
            else:
                if not port or not qemu.port_free(port):
                    port = 0
                server = Proxy(port, upstream, forwards)
                if server.server_port != port:
                    machine.save(desktop_port=server.server_port)   # the same address next time
            signal.signal(signal.SIGTERM, lambda *_: tunnel.terminate())
            threading.Thread(target=server.serve_forever, daemon=True).start()
            state = state_file(machine)
            cfg.write_json(state, {"pid": os.getpid(), "port": server.server_port, "code": code})
            tunnel.wait()               # ends with the machine
        finally:
            tunnel.terminate()
            forwards.close()
            for path in (upstream, state_file(machine)):
                path.unlink(missing_ok=True)


def start(machine, published=None):
    """Start the guest's desktop and the proxy if needed. Returns port and code."""
    if "tailremote" not in machine.config.get("helpers", []):
        raise Problem(f"The desktop isn't installed in {machine.name}. Run: artemis create {machine.name}")
    if machine.config.get("gpu_mode") == "off":     # TailRemote gets no picture from OpenGL in software
        machine.run(["systemctl", "--user", "set-environment", "WLR_RENDERER=pixman"], timeout=30)
    width, height = machine.config.get("resolution", (1920, 1080))
    done = machine.run([f"{apps.GUEST}/desktop.sh", "start", f"{int(width)}x{int(height)}"], timeout=60, check=False)
    code = done.stdout.strip()
    if done.returncode or not re.fullmatch(r"[A-Za-z0-9]{12,64}", code):
        from .export import clean
        raise Problem(f"The desktop in {machine.name} didn't start: {clean(done.stderr, 400) or 'it gave no reason'}")
    known = serving(machine)
    if known and known.get("code") != code:     # the desktop was restarted
        stop_proxy(machine)
        known = None
    if not known:
        from .export import launcher
        environment = {**os.environ, "ARTEMIS_HOME": str(cfg.home())}
        with open(machine.runtime / "desktop.log", "w") as log:
            process = subprocess.Popen([sys.executable, launcher(), "desktop", "--machine", machine.name, "--serve",
                                        *(["--published", str(published)] if published else [])], stdin=subprocess.PIPE,
                                       stdout=log, stderr=log, start_new_session=True, cwd="/", env=environment, text=True)
        process.stdin.write(code + "\n")
        process.stdin.close()
        for _ in range(150):
            if (known := serving(machine)) or process.poll() is not None:
                break
            time.sleep(0.1)
    if not known:
        raise Problem(f"The desktop can't be reached: {(machine.runtime / 'desktop.log').read_text(errors='replace').strip()[-400:]}")
    return known["port"], known["code"]


def stop_proxy(machine):
    if known := serving(machine):
        with contextlib.suppress(OSError):
            os.kill(known["pid"], signal.SIGTERM)
        for _ in range(50):
            if not serving(machine):
                break
            time.sleep(0.1)


# Command

def register(commands):
    from .cli import machine_option, number
    parser = commands.add_parser("desktop", help="use the guest's whole desktop in a browser")
    parser.add_argument("--no-open", action="store_true", help="only print the address")
    parser.add_argument("--stop", action="store_true", help="close the desktop and the programs on it")
    parser.add_argument("--json", action="store_true", help="for scripts")
    parser.add_argument("--published", type=number(1024, 65535), metavar="PORT",
                        help="only in a container: use this port, TCP and UDP, which it publishes at 127.0.0.1 under the same number")
    parser.add_argument("--serve", action="store_true", help="used by Artemis itself")
    machine_option(parser)
    parser.set_defaults(handler=desktop_command)


def desktop_command(options):
    from .guest import Machine
    machine = Machine.load(options.machine, finished=True)
    if options.serve:
        return serve(machine, options.published)
    if options.stop:
        stop_proxy(machine)
        if machine.running:
            machine.run([f"{apps.GUEST}/desktop.sh", "stop"], timeout=30)
        return say("The desktop is closed.")
    apps.ready(machine)
    port, code = start(machine, options.published)
    address = f"http://127.0.0.1:{port}/t/{code}"
    if options.json:
        print(json.dumps({"machine": machine.name, "url": address}))
    elif options.no_open or not open_browser(address):
        print(address)
        say("Open this address on this computer. It contains the access code, so don't share it.")
    else:
        say(f"The desktop of {machine.name} is open in your browser. Its address, with \"--no-open\", works until the desktop closes.")


def open_browser(address, wait=20):
    """Open an address that contains the access code. Every user of a computer can
    read the arguments of every program, so the browser is started with another
    one, which works once. True when the browser has asked for it."""
    opener = shutil.which("xdg-open")
    if not opener or not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return False
    path = "/" + secrets.token_urlsafe(24)
    with socket.create_server(("127.0.0.1", 0)) as server:
        subprocess.Popen([opener, f"http://127.0.0.1:{server.getsockname()[1]}{path}"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return redirect_once(server, path, address, wait)


def redirect_once(server, path, address, wait):
    """Answer the first request for path with a redirect to address."""
    end = time.monotonic() + wait
    while (left := end - time.monotonic()) > 0:
        server.settimeout(left)
        try:
            client, _ = server.accept()
        except OSError:
            return False
        with client, contextlib.suppress(OSError):      # browsers also open connections they don't use
            client.settimeout(1)
            line = client.makefile("rb").readline(4096).decode("latin-1").split(" ")
            if len(line) == 3 and line[0] == "GET" and hmac.compare_digest(line[1].encode(), path.encode()):
                client.sendall(f"HTTP/1.1 302 Found\r\nLocation: {address}\r\nCache-Control: no-store\r\n"
                               "Referrer-Policy: no-referrer\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
                client.shutdown(socket.SHUT_WR)
                while client.recv(4096):                # so that the answer isn't cut off
                    pass
                return True
            client.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    return False
