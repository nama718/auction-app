#!/usr/bin/env python3
"""
client_app.py / client_web.py - Desktop and browser client for the auction
(standard library only).

The browser cannot open a raw TCP socket, so this module runs a small local
bridge. Each browser tab gets its own AuctionClient, which speaks the normal
newline-delimited JSON protocol to the auction server over TCP. The auction
server cannot tell this client apart from the Tkinter or command-line clients.

    browser tab  --HTTP POST-->  bridge  --TCP JSON line-->  auction server
    browser tab  <--SSE stream-- bridge  <--TCP JSON line--  auction server

USAGE
    python client_app.py --nick alice             # desktop app: its own window
    python client_web.py                          # same interface in a browser tab
    python client_web.py --nick alice             # pre-fill the connect screen
    python client_web.py --host 192.168.1.25 --port 5000 --web-port 8081

DESKTOP WINDOW
    client_app.py opens the interface with Edge or Chrome in "app" mode: a
    standalone window with no tabs or address bar and its own taskbar entry.
    Every window starts its own bridge on a free port, and closing the window
    disconnects from the auction server and ends the process.

ENDPOINTS (all on the bridge, never exposed beyond this computer by default)
    GET  /                        the single-page interface in frontend/web/
    GET  /api/config              the connect-screen defaults from the command line
    POST /api/connect             {host, port, nick, role} -> {session}
    GET  /api/events?session=ID   Server-Sent Events: one auction message per event
    POST /api/send                {session, type: "bid" | "list_item" | "status", ...}
    POST /api/leave               {session}

THREADING NOTE
    AuctionClient delivers messages on its own reader thread. That thread only
    puts each message into the session's queue.Queue. The SSE handler thread
    for the tab drains that queue and writes the events, so a message that
    arrives before the browser opens its stream is never lost. The same thread
    checks once a second whether the window closed, and if so disconnects that
    session from the auction server so its nickname is free again.
"""

import argparse
import json
import mimetypes
import os
import queue
import secrets
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from frontend.client import AuctionClient
from protocol import MAX_DURATION, MAX_ITEM_NAME, MIN_DURATION, NICK_RE

STATIC_DIR = Path(__file__).with_name("web")
MAX_BODY = 4096          # the largest action is a listing with a 40-character name
HEARTBEAT = 15           # seconds between SSE keep-alive comments
PEER_CHECK = 1           # seconds between checks that the window is still open
ORPHAN_TIMEOUT = 20      # close a session whose tab never opened its stream
# The Windows registry can map .js to text/plain; never rely on it for our own files.
CONTENT_TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}


class Session:
    """One browser tab and the TCP connection it owns."""

    def __init__(self, client):
        """Hold the client and the messages waiting for the tab to read them."""
        self.client = client
        self.events = queue.Queue()
        self.streaming = False   # True while a tab is reading /api/events
        self.closed = False


class Bridge:
    """Session table shared by every HTTP handler thread."""

    def __init__(self, defaults):
        """Start with no sessions; defaults pre-fill the connect screen."""
        self.defaults = defaults
        self.sessions = {}
        self.lock = threading.Lock()

    def open(self, host, port, nick, role):
        """Connect a new AuctionClient for one tab and return its session id."""
        sid = secrets.token_urlsafe(16)
        holder = {}

        def deliver(msg, _t):
            """Reader thread: hand the message to whichever tab owns this client."""
            session = holder.get("session")
            if session is not None:
                session.events.put(msg)

        client = AuctionClient(host, port, nick, deliver, role)
        session = holder["session"] = Session(client)
        client.connect()   # raises OSError when the server is unreachable
        with self.lock:
            self.sessions[sid] = session
        timer = threading.Timer(ORPHAN_TIMEOUT, self._close_if_orphan, args=(sid,))
        timer.daemon = True   # never keep the process alive on Ctrl+C
        timer.start()
        return sid

    def get(self, sid):
        """Look up a live session, or None."""
        with self.lock:
            return self.sessions.get(sid)

    def close(self, sid):
        """Say goodbye to the server and forget the session."""
        with self.lock:
            session = self.sessions.pop(sid, None)
        if session is not None and not session.closed:
            session.closed = True
            session.client.close()
            session.events.put(None)  # wake the SSE thread so it can finish

    def _close_if_orphan(self, sid):
        """A tab that connected but never streamed (closed early) must not hold a nickname."""
        session = self.get(sid)
        if session is not None and not session.streaming:
            self.close(sid)

    def close_all(self):
        """Shut every connection when the bridge stops."""
        with self.lock:
            sids = list(self.sessions)
        for sid in sids:
            self.close(sid)


def check_action(msg):
    """Return an error code for a malformed browser action, or None when it is well formed.

    The auction server still enforces every rule. This keeps the bridge from
    forwarding message types the browser has no business sending.
    """
    kind = msg.get("type")
    if kind == "bid":
        amount, auction_id = msg.get("amount"), msg.get("auction_id")
        if type(amount) is not int or amount <= 0:
            return "invalid_amount"
        if auction_id is not None and type(auction_id) is not int:
            return "invalid_auction"
        return None
    if kind == "list_item":
        name, price, dur = msg.get("name"), msg.get("start_price"), msg.get("duration")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_ITEM_NAME:
            return "invalid_item"
        if type(price) is not int or price <= 0:
            return "invalid_item"
        if type(dur) is not int or not MIN_DURATION <= dur <= MAX_DURATION:
            return "invalid_item"
        return None
    if kind == "status":
        return None
    return "unknown_type"


class Handler(BaseHTTPRequestHandler):
    """Serves the static interface and the small JSON + SSE API."""

    server_version = "AuctionWeb/1.0"
    protocol_version = "HTTP/1.1"

    @property
    def bridge(self):
        """The Bridge shared by all handler threads."""
        return self.server.bridge

    def log_message(self, fmt, *args):
        """Keep the terminal quiet; the auction server already logs every action."""

    # --------------------------------------------------------------- GET
    def do_GET(self):
        """Route GET requests: the event stream, the defaults, or a static file."""
        url = urlparse(self.path)
        if url.path == "/api/events":
            sid = parse_qs(url.query).get("session", [""])[0]
            return self._stream(sid)
        if url.path == "/api/config":
            return self._json(HTTPStatus.OK, self.bridge.defaults)
        return self._static(url.path)

    def _static(self, path):
        """Serve one file from frontend/web/, refusing anything outside it."""
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        target = (STATIC_DIR / rel).resolve()
        if STATIC_DIR.resolve() not in target.parents or not target.is_file():
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
        body = target.read_bytes()
        kind = CONTENT_TYPES.get(target.suffix) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if kind.startswith("text/") or kind == "image/svg+xml":
            kind += "; charset=utf-8"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _stream(self, sid):
        """Hold the response open and write every auction message as an SSE event."""
        session = self.bridge.get(sid)
        if session is None or session.streaming:
            return self._json(HTTPStatus.NOT_FOUND, {"error": "no_session"})
        session.streaming = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        idle = 0.0
        try:
            while True:
                try:
                    msg = session.events.get(timeout=PEER_CHECK)
                except queue.Empty:
                    if self._peer_closed():
                        break
                    idle += PEER_CHECK
                    if idle >= HEARTBEAT:   # keeps proxies and the browser from timing out
                        idle = 0.0
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
                    continue
                idle = 0.0
                if msg is None:
                    break
                data = json.dumps(msg, separators=(",", ":"))
                self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
                self.wfile.flush()
                if msg.get("type") == "_disconnected":
                    break
        except OSError:
            pass   # the tab went away
        finally:
            self.bridge.close(sid)

    def _peer_closed(self):
        """True once the browser has closed its side of the event stream.

        After its GET the browser never sends anything on this connection, so the
        socket only becomes readable when the window closes or crashes (EOF/RST).
        A write alone may not notice: TCP can accept one write to a dead peer.
        """
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    # -------------------------------------------------------------- POST
    def do_POST(self):
        """Route POST requests to connect, send or leave."""
        msg = self._read_json()
        if msg is None:
            return
        path = urlparse(self.path).path
        if path == "/api/connect":
            return self._connect(msg)
        if path == "/api/send":
            return self._send(msg)
        if path == "/api/leave":
            self.bridge.close(str(msg.get("session", "")))
            return self._json(HTTPStatus.OK, {"ok": True})
        return self._json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def _read_json(self):
        """Parse a small JSON object body, answering 400 for anything else."""
        # Requiring JSON blocks plain cross-site form posts from other pages.
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "json_only"})
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if not 0 < length <= MAX_BODY:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "bad_length"})
            return None
        try:
            msg = json.loads(self.rfile.read(length))
        except (ValueError, RecursionError):
            msg = None
        if not isinstance(msg, dict):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "bad_json"})
            return None
        return msg

    def _connect(self, msg):
        """Open the TCP connection for a tab. The welcome arrives on the event stream."""
        host = str(msg.get("host", "")).strip()
        nick = str(msg.get("nick", "")).strip()
        role = msg.get("role", "bidder")
        port = msg.get("port")
        if not host:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid_host"})
        if type(port) is not int or not 1 <= port <= 65535:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid_port"})
        if not NICK_RE.match(nick):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid_nick"})
        if role not in ("bidder", "auctioneer"):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid_role"})
        try:
            sid = self.bridge.open(host, port, nick, role)
        except OSError as e:
            return self._json(HTTPStatus.BAD_GATEWAY, {"error": "unreachable", "detail": str(e)})
        return self._json(HTTPStatus.OK, {"session": sid})

    def _send(self, msg):
        """Forward one bid, listing or status request to the auction server."""
        session = self.bridge.get(str(msg.get("session", "")))
        if session is None:
            return self._json(HTTPStatus.NOT_FOUND, {"error": "no_session"})
        error = check_action(msg)
        if error:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": error})
        client = session.client
        try:
            if msg["type"] == "bid":
                client.bid(msg["amount"], msg.get("id"), auction_id=msg.get("auction_id"))
            elif msg["type"] == "list_item":
                client.list_item(msg["name"].strip(), msg["start_price"], msg["duration"], msg.get("id"))
            else:
                client.send({"type": "status"})
        except OSError:
            # A failed write cannot tell whether the server received the action.
            return self._json(HTTPStatus.BAD_GATEWAY, {"error": "send_failed"})
        return self._json(HTTPStatus.OK, {"ok": True})

    def _json(self, status, payload):
        """Write a small JSON response."""
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def make_server(bind, web_port, defaults):
    """Build the HTTP server with its Bridge attached (used by main and the tests)."""
    httpd = ThreadingHTTPServer((bind, web_port), Handler)
    httpd.daemon_threads = True
    httpd.bridge = Bridge(defaults)
    return httpd


def find_app_browser():
    """Return the path of a Chromium-based browser that supports --app windows, or None.

    Edge ships with every Windows 10/11 install, so Windows users always have one.
    """
    names = ["msedge", "chrome", "google-chrome", "google-chrome-stable", "chromium",
             "chromium-browser", "brave", "brave-browser"]
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    candidates = []
    if os.name == "nt":
        for base in filter(None, (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                                  os.environ.get("LOCALAPPDATA"))):
            candidates += [Path(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                           Path(base, "Google", "Chrome", "Application", "chrome.exe"),
                           Path(base, "BraveSoftware", "Brave-Browser", "Application", "brave.exe")]
    elif sys.platform == "darwin":
        for app, binary in (("Google Chrome", "Google Chrome"), ("Microsoft Edge", "Microsoft Edge"),
                            ("Chromium", "Chromium"), ("Brave Browser", "Brave Browser")):
            candidates.append(Path("/Applications", f"{app}.app", "Contents", "MacOS", binary))
    return next((str(p) for p in candidates if p.is_file()), None)


def open_app_window(url, width=1360, height=880):
    """Open url in its own chromeless window and return the process, or None.

    A private, throwaway profile makes the browser start a separate process for
    this window, so we can tell when the user closes it and shut down with it.
    """
    browser = find_app_browser()
    if browser is None:
        return None, None
    profile = tempfile.mkdtemp(prefix="auction-app-")
    args = [browser, f"--app={url}", f"--user-data-dir={profile}", f"--window-size={width},{height}",
            "--no-first-run", "--no-default-browser-check", "--disable-sync",
            "--disable-features=Translate,msEdgeSidebarV2", "--autoplay-policy=no-user-gesture-required"]
    try:
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        shutil.rmtree(profile, ignore_errors=True)
        return None, None
    return proc, profile


def main(app=False):
    """Parse options, start the bridge, and open the interface.

    app=True (client_app.py) opens a standalone desktop window and exits when it
    closes. app=False (client_web.py) opens a normal browser tab.
    """
    ap = argparse.ArgumentParser(description="Auction desktop app" if app else "Auction browser client")
    ap.add_argument("--host", default="127.0.0.1", help="auction server address")
    ap.add_argument("--port", type=int, default=5000, help="auction server port")
    ap.add_argument("--nick", default="")
    ap.add_argument("--role", choices=["bidder", "auctioneer"], default="bidder")
    # The app picks a free port per window so several people can run it on one computer.
    ap.add_argument("--web-port", type=int, default=0 if app else 8080,
                    help="local port for the interface (0 picks a free one)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a window or tab")
    args = ap.parse_args()

    defaults = {"host": args.host, "port": args.port, "nick": args.nick, "role": args.role}
    httpd = make_server("127.0.0.1", args.web_port, defaults)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    proc = profile = None
    if app and not args.no_browser:
        proc, profile = open_app_window(url)
        if proc is None:
            print("No Edge, Chrome or Chromium found; opening your default browser instead.", flush=True)
    if proc is not None:
        print(f"Live Auction is open in its own window. Close the window to quit.  ({url})", flush=True)
    else:
        print(f"Live Auction is running at {url}  (Ctrl+C to stop)", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
    try:
        if proc is not None:
            proc.wait()
        else:
            threading.Event().wait()
    except KeyboardInterrupt:
        if proc is not None:
            proc.terminate()
    finally:
        httpd.bridge.close_all()
        httpd.shutdown()
        httpd.server_close()
        if profile:
            # The browser may hold files for a moment after exiting.
            for _ in range(10):
                shutil.rmtree(profile, ignore_errors=True)
                if not os.path.exists(profile):
                    break
                time.sleep(0.3)


if __name__ == "__main__":
    main()
