"""ClaudeLive control surface: a small JSON-over-TCP server inside Live.

Socket I/O runs on background threads. Every Live API call runs on Live's
main thread, from update_display(), which Live calls about every 100 ms.

Requests are newline-delimited JSON objects:
    {"id": 1, "token": "...", "cmd": "get_song", "params": {}, "timeout": 30}
and each one gets a single reply line:
    {"id": 1, "ok": true, "result": ...}   or   {"id": 1, "ok": false, "error": "..."}

Only connections from this computer are accepted (127.0.0.1), and every
request must carry the token stored in the .token file next to this script.
"""
import binascii
import hmac
import importlib
import json
import os
import queue
import socket
import threading
import time
import traceback

from _Framework.ControlSurface import ControlSurface

from . import handlers

SCRIPT_VERSION = "0.1.0"
HOST = "127.0.0.1"
PORT = 9361
MAX_REQUEST_BYTES = 16 * 1024 * 1024
DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 600.0
TICK_BUDGET = 0.2  # seconds of queued work per update_display call


class _Request(object):
    __slots__ = ("cmd", "params", "done", "response", "cancelled")

    def __init__(self, cmd, params):
        self.cmd = cmd
        self.params = params
        self.done = threading.Event()
        self.response = None
        self.cancelled = False


class ClaudeLive(ControlSurface):
    def __init__(self, c_instance):
        ControlSurface.__init__(self, c_instance)
        self._requests = queue.Queue(maxsize=256)
        self._log_lines = queue.Queue()
        self._stopping = threading.Event()
        self._server = None
        self._clients = set()
        self._clients_lock = threading.Lock()
        self._token = self._load_token()
        self._ctx = handlers.Context(self, SCRIPT_VERSION)
        self._thread = threading.Thread(target=self._serve, name="ClaudeLive-server")
        self._thread.daemon = True
        self._thread.start()
        self.log_message("ClaudeLive %s starting" % SCRIPT_VERSION)

    # Live calls this about every 100 ms, on the main thread.
    def update_display(self):
        ControlSurface.update_display(self)
        self._flush_log()
        self._run_requests()

    def disconnect(self):
        self._stopping.set()
        server, self._server = self._server, None
        if server is not None:
            _close(server)
        with self._clients_lock:
            clients = list(self._clients)
            self._clients.clear()
        for conn in clients:
            _close(conn)
        while True:
            try:
                req = self._requests.get_nowait()
            except queue.Empty:
                break
            req.response = {"ok": False, "error": "ClaudeLive is shutting down"}
            req.done.set()
        self.log_message("ClaudeLive stopped")
        ControlSurface.disconnect(self)

    # ------------------------------------------------------------- main thread

    def _flush_log(self):
        while True:
            try:
                line, show = self._log_lines.get_nowait()
            except queue.Empty:
                return
            self.log_message(line)
            if show:
                self.show_message(line)

    def _run_requests(self):
        deadline = time.time() + TICK_BUDGET
        while True:
            try:
                req = self._requests.get_nowait()
            except queue.Empty:
                return
            if not req.cancelled:
                req.response = self._execute(req.cmd, req.params)
            req.done.set()
            if time.time() > deadline:
                return

    def _execute(self, cmd, params):
        if cmd == "reload":
            return self._reload()
        try:
            return {"ok": True, "result": handlers.dispatch(self._ctx, cmd, params)}
        except handlers.UserError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            tb = traceback.format_exc()
            self.log_message("ClaudeLive: %s failed:\n%s" % (cmd, tb))
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e), "traceback": tb[-3000:]}

    def _reload(self):
        try:
            importlib.reload(handlers)
            self._ctx = handlers.Context(self, SCRIPT_VERSION)
        except Exception as e:
            return {"ok": False, "error": "reload failed: %s: %s" % (type(e).__name__, e),
                    "traceback": traceback.format_exc()[-3000:]}
        self.log_message("ClaudeLive: handlers reloaded")
        return {"ok": True, "result": {"reloaded": True, "commands": sorted(handlers.COMMANDS)}}

    # ------------------------------------------------------- background threads

    def _log_async(self, line, show=False):
        self._log_lines.put((line, show))

    def _load_token(self):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".token")
        try:
            with open(path, "r") as f:
                token = f.read().strip()
            if len(token) >= 32:
                return token
        except (IOError, OSError):
            pass
        token = binascii.hexlify(os.urandom(24)).decode("ascii")
        try:
            with open(path, "w") as f:
                f.write(token)
        except (IOError, OSError) as e:
            self.log_message("ClaudeLive: can't write %s: %s" % (path, e))
        return token

    def _serve(self):
        server = None
        for _ in range(40):
            if self._stopping.is_set():
                return
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                server.bind((HOST, PORT))
                server.listen(8)
                break
            except (IOError, OSError):
                _close(server)
                server = None
                time.sleep(0.25)
        if server is None:
            self._log_async("ClaudeLive: port %d is busy - is another copy running?" % PORT, True)
            return
        server.settimeout(0.5)
        self._server = server
        self._log_async("ClaudeLive %s listening on %s:%d" % (SCRIPT_VERSION, HOST, PORT), True)
        while not self._stopping.is_set():
            try:
                conn, _addr = server.accept()
            except socket.timeout:
                continue
            except (IOError, OSError):
                break
            conn.settimeout(None)
            with self._clients_lock:
                self._clients.add(conn)
            t = threading.Thread(target=self._client_loop, args=(conn,), name="ClaudeLive-client")
            t.daemon = True
            t.start()
        _close(server)

    def _client_loop(self, conn):
        buf = bytearray()
        try:
            while not self._stopping.is_set():
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                while True:
                    nl = buf.find(b"\n")
                    if nl < 0:
                        break
                    line = bytes(buf[:nl])
                    del buf[:nl + 1]
                    if line.strip():
                        reply = self._handle_line(line)
                        conn.sendall((json.dumps(reply, default=str) + "\n").encode("utf-8"))
                if len(buf) > MAX_REQUEST_BYTES:
                    conn.sendall(b'{"ok": false, "error": "request too large"}\n')
                    break
        except (IOError, OSError):
            pass
        finally:
            with self._clients_lock:
                self._clients.discard(conn)
            _close(conn)

    def _handle_line(self, line):
        try:
            msg = json.loads(line.decode("utf-8"))
        except ValueError as e:
            return {"ok": False, "error": "invalid JSON: %s" % e}
        if not isinstance(msg, dict):
            return {"ok": False, "error": "a request must be a JSON object"}
        rid = msg.get("id")
        token = msg.get("token")
        if not isinstance(token, str) or not hmac.compare_digest(
                token.encode("utf-8"), self._token.encode("utf-8")):
            return {"id": rid, "ok": False, "error": "missing or wrong token"}
        try:
            timeout = min(max(float(msg.get("timeout") or DEFAULT_TIMEOUT), 1.0), MAX_TIMEOUT)
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT
        req = _Request(msg.get("cmd"), msg.get("params") or {})
        try:
            self._requests.put(req, timeout=5)
        except queue.Full:
            return {"id": rid, "ok": False, "error": "Live is busy (too many queued requests)"}
        if not req.done.wait(timeout):
            req.cancelled = True
            return {"id": rid, "ok": False,
                    "error": "no answer from Live's main thread within %.0f s "
                             "(is a dialog open in Live?)" % timeout}
        reply = dict(req.response)
        reply["id"] = rid
        return reply


def _close(sock):
    try:
        sock.close()
    except Exception:
        pass
