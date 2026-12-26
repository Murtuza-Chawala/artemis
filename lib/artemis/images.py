"""The distributions' official cloud images: where they are, and checking them."""

import contextlib
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import config as cfg
from .config import Problem, say

KEYS = Path(__file__).parent / "keys"   # the distributions' public signing keys


@dataclass(frozen=True)
class Distro:
    title: str
    base: str                           # directory with the image and its checksums
    image: str
    sums: str                           # file with the checksum
    signature: str = ""                 # detached signature of the checksums, or "inline"
    image_signature: str = ""           # or of the image itself


DISTROS = {
    "arch": Distro("Arch Linux", "https://geo.mirror.pkgbuild.com/images/latest/", "Arch-Linux-x86_64-cloudimg.qcow2",
                   "Arch-Linux-x86_64-cloudimg.qcow2.SHA256", image_signature="Arch-Linux-x86_64-cloudimg.qcow2.sig"),
    "ubuntu": Distro("Ubuntu 26.04 LTS", "https://cloud-images.ubuntu.com/releases/resolute/release/",
                     "ubuntu-26.04-server-cloudimg-amd64.img", "SHA256SUMS", signature="SHA256SUMS.gpg"),
    "fedora": Distro("Fedora 45", "https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/",
                     "Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2", "Fedora-Cloud-45-1.4-x86_64-CHECKSUM", signature="inline"),
    # The image with the backports kernel. Debian signs none of its cloud images.
    "debian": Distro("Debian 13", "https://cloud.debian.org/images/cloud/trixie-backports/latest/",
                     "debian-13-backports-generic-amd64.qcow2", "SHA512SUMS"),
}


def find_checksum(text, name):
    """The checksum of a file in the text of SHA256SUMS or a BSD-style list."""
    for line in text.splitlines():
        if match := re.fullmatch(r"([0-9a-f]{64}|[0-9a-f]{128}) [ *](\S+)", line.strip()):
            digest, file = match.groups()
        elif match := re.fullmatch(r"SHA(?:256|512) \((\S+)\) = ([0-9a-f]{64}|[0-9a-f]{128})", line.strip()):
            file, digest = match.groups()
        else:
            continue
        if file == name:
            return digest
    raise Problem(f"The published checksums don't list {name}. The distribution may have moved it; look for a newer Artemis.")


def fetch(url, limit=1 << 20):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as answer:
                return answer.read(limit)
        except (OSError, urllib.error.URLError) as error:
            last = error
            if isinstance(error, urllib.error.HTTPError) and error.code < 500:
                break
            time.sleep(1 + attempt)
    raise Problem(f"Can't download {url}: {getattr(last, 'reason', last)}")


def verify(distro, signature, data):
    """Check a signature by the distribution's key. data is a file, or None if
    the signature contains the signed text, which is then returned."""
    with tempfile.TemporaryDirectory(prefix="artemis-") as directory:
        given = Path(directory, "signature")
        given.write_bytes(signature)
        text = Path(directory, "text")
        command = ["gpgv", "--status-fd", "1", "--keyring", str(KEYS / f"{distro}.gpg")]
        command += ["--output", str(text), str(given)] if data is None else [str(given), str(data)]
        done = subprocess.run(command, capture_output=True, text=True, errors="replace")
        # An expired key still proves who signed the file.
        if not re.search(r"^\[GNUPG:\] VALIDSIG ", done.stdout, re.M) or re.search(r"^\[GNUPG:\] (BADSIG|REVKEYSIG|ERRSIG)", done.stdout, re.M):
            why = done.stderr.strip().splitlines()
            raise Problem(f"The signature of the {DISTROS[distro].title} image isn't valid ({why[-1] if why else 'no reason given'}). "
                          "Try again later or look for a newer Artemis. --skip-signature accepts the checksum alone.")
        return text.read_text() if data is None else None


def published_checksum(distro, signed):
    """The image's checksum from the distribution, with its signature checked."""
    source = DISTROS[distro]
    sums = fetch(source.base + source.sums)
    if signed and source.signature == "inline":
        return find_checksum(verify(distro, sums, None), source.image)
    if signed and source.signature:
        with tempfile.NamedTemporaryFile() as file:
            file.write(sums)
            file.flush()
            verify(distro, fetch(source.base + source.signature), file.name)
    return find_checksum(sums.decode(errors="replace"), source.image)


def digest(path, expected):
    """The file's checksum, of the kind that expected is."""
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256" if len(expected) == 64 else "sha512").hexdigest() \
            if hasattr(hashlib, "file_digest") else _digest(file, expected)


def _digest(file, expected):            # Python 3.10
    found = hashlib.sha256() if len(expected) == 64 else hashlib.sha512()
    while block := file.read(1 << 20):
        found.update(block)
    return found.hexdigest()


def directory():
    path = cfg.home() / "images"
    path.mkdir(parents=True, exist_ok=True)
    return path


def record(path):
    """The note beside an image that its signature was found to be valid."""
    return path.with_suffix(".signed")


def delete(path):
    path.unlink()
    record(path).unlink(missing_ok=True)


def get(distro, skip_signature=False):
    """The path of the distribution's current image, downloaded if necessary. One
    that was accepted without its signature is checked before it is used again."""
    source = DISTROS[distro]
    signed = bool(source.signature or source.image_signature) and not skip_signature
    if signed and not shutil.which("gpgv"):
        say("gpgv (package gnupg) isn't installed, so only the checksum is verified, not the signature.")
        signed = False
    try:
        checksum = published_checksum(distro, signed)
    except Problem as problem:
        old = sorted(directory().glob(f"{distro}-*.qcow2"), key=os.path.getmtime)
        if "Can't download" in str(problem):
            if usable := [path for path in old if not signed or record(path).exists()]:
                say(f"{problem}\nUsing the image downloaded earlier.")
                return usable[-1]
            if old:
                raise Problem(f"{problem}\nThe image downloaded earlier was never checked against its signature, which needs the network too. "
                              "--skip-signature accepts it.") from None
        raise
    path = directory() / f"{distro}-{checksum[:16]}.qcow2"
    with cfg.lock(directory() / f".{distro}.lock", wait=3600):
        if path.exists():
            if signed and not record(path).exists():
                say(f"Checking the signature of the {source.title} image, which was accepted without it before")
                if digest(path, checksum) != checksum:
                    delete(path)
                    raise Problem(f"The {source.title} image was changed since its download, so it was deleted. Try again.")
                if source.image_signature:
                    verify(distro, fetch(source.base + source.image_signature), path)
                record(path).touch()
            return path
        part = path.with_suffix(".part")
        download(source.base + source.image, part, source.title)
        if digest(part, checksum) != checksum:
            part.unlink()
            raise Problem(f"The downloaded {source.title} image doesn't match its published checksum, so it was deleted. Try again.")
        if signed and source.image_signature:
            verify(distro, fetch(source.base + source.image_signature), part)
        part.chmod(0o444)
        record(path).unlink(missing_ok=True)
        part.rename(path)
        if signed:
            record(path).touch()
    say(f"Checked {source.title}: the checksum{' and signature match' if signed else ' matches'}.")
    return path


def download(url, path, title):
    """Fetch a file, continuing one that was interrupted."""
    for attempt in range(5):
        have = path.stat().st_size if path.exists() else 0
        request = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:
                if have and answer.status != 206:       # the server starts over
                    have = 0
                total = have + int(answer.headers.get("Content-Length") or 0)
                say(f"Downloading {title} ({cfg.size(total)})" + (f", continuing at {cfg.size(have)}" if have else ""))
                with open(path, "ab" if have else "wb") as file:
                    copy(answer, file, have, total)
                if not total or path.stat().st_size >= total:
                    return
        except urllib.error.HTTPError as error:
            if error.code == 416:       # nothing is left to fetch
                return
            if error.code < 500:
                raise Problem(f"Can't download {url}: {error}") from None
            last = error
        except OSError as error:
            last = error
        else:
            last = "the connection was closed"
        time.sleep(1 + attempt)
    raise Problem(f"Can't download {url}: {last}. Run the same command again to continue.")


def copy(answer, file, have, total):
    shown = 0
    terminal = sys.stderr.isatty()
    while block := answer.read(1 << 20):
        file.write(block)
        have += len(block)
        if terminal and total and time.monotonic() - shown > 0.2:
            shown = time.monotonic()
            print(f"\r  {have * 100 // total}%", end="", file=sys.stderr, flush=True)
    if terminal:
        print("\r      \r", end="", file=sys.stderr, flush=True)


def unused():
    """Downloaded images that no machine is built on."""
    used = {cfg.read_json(cfg.home() / name / "config.json").get("image") for name in cfg.names()}
    with contextlib.suppress(OSError):
        return [path for path in sorted((cfg.home() / "images").glob("*.qcow2")) if path.name not in used]
    return []
