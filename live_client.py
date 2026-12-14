"""Client for the ClaudeLive Remote Script (newline-delimited JSON over TCP on 127.0.0.1)."""
import glob
import itertools
import json
import os
import re
import select
import socket
import threading
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9361


def find_user_library():
    """Live's User Library, read from the newest Library.cfg; falls back to Documents/Ableton."""
    appdata = os.environ.get("APPDATA")
    configs = []
    if appdata:
        for cfg in glob.glob(os.path.join(appdata, "Ableton", "Live *", "Preferences", "Library.cfg")):
            configs.append((os.path.getmtime(cfg), cfg))
    for _mtime, cfg in sorted(configs, reverse=True):
        try:
            text = Path(cfg).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = re.search(r'<UserLibrary>\s*<ProjectPath Value="([^"]+)"', text)
        if m:
            lib = Path(m.group(1)) / "User Library"
            if lib.is_dir():
                return lib
    return Path.home() / "Documents" / "Ableton" / "User Library"


def default_token_file():
    env = os.environ.get("CLAUDELIVE_TOKEN_FILE")
    if env:
        return Path(env)
    return find_user_library() / "Remote Scripts" / "ClaudeLive" / ".token"


class LiveError(Exception):
    def __init__(self, message, traceback=None):
        super().__init__(message)
        self.traceback = traceback


class LiveClient:
    def __init__(self, host=None, port=None, token_file=None, timeout=30.0):
        self.host = host or os.environ.get("CLAUDELIVE_HOST", DEFAULT_HOST)
        self.port = int(port or os.environ.get("CLAUDELIVE_PORT", DEFAULT_PORT))
        self.token_file = Path(token_file) if token_file else default_token_file()
        self.timeout = timeout
        self._sock = None
        self._buf = b""
        self._lock = threading.Lock()
        self._ids = itertools.count(1)

    def _token(self):
        try:
            return self.token_file.read_text(encoding="ascii").strip()
        except OSError:
            raise LiveError(
                f"Can't read the ClaudeLive token at {self.token_file}. Is the Remote Script installed "
                "and selected as a Control Surface in Live (Settings > Tempo & MIDI)?")

    def close(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._buf = b""

    def _alive(self):
        """False if Live closed our connection (e.g. Live was restarted)."""
        try:
            readable, _, _ = select.select([self._sock], [], [], 0)
            if readable:
                return self._sock.recv(1, socket.MSG_PEEK) != b""
            return True
        except OSError:
            return False

    def _connect(self):
        sock = socket.create_connection((self.host, self.port), timeout=5)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock, self._buf = sock, b""

    def call(self, cmd, params=None, timeout=None):
        timeout = float(timeout or self.timeout)
        with self._lock:
            rid = next(self._ids)
            msg = {"id": rid, "token": self._token(), "cmd": cmd, "params": params or {},
                   "timeout": timeout}
            data = (json.dumps(msg) + "\n").encode("utf-8")
            try:
                if self._sock is not None and not self._alive():
                    self.close()
                if self._sock is None:
                    self._connect()
                self._sock.sendall(data)
            except OSError as e:
                self.close()
                raise LiveError(
                    f"Can't reach Live on {self.host}:{self.port} ({e}). Open Live and select ClaudeLive "
                    "under Settings > Tempo & MIDI > Control Surface.")
            try:
                resp = self._read(rid, timeout + 10)
            except (OSError, ValueError) as e:
                self.close()
                raise LiveError(f"Lost the connection to Live while waiting for {cmd!r}: {e}")
        if not resp.get("ok"):
            raise LiveError(resp.get("error") or "unknown error", resp.get("traceback"))
        return resp.get("result")

    def _read(self, rid, timeout):
        self._sock.settimeout(timeout)
        while True:
            while b"\n" not in self._buf:
                chunk = self._sock.recv(1 << 16)
                if not chunk:
                    raise ConnectionError("Live closed the connection")
                self._buf += chunk
            line, self._buf = self._buf.split(b"\n", 1)
            if not line.strip():
                continue
            resp = json.loads(line.decode("utf-8"))
            if resp.get("id") in (rid, None):
                return resp
            # otherwise it's a late reply to an earlier request that timed out: skip it
