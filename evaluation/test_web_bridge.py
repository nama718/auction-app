"""Drive the desktop/browser bridge end to end: HTTP + SSE in front, real TCP behind."""
import http.client
import json
import threading
import time
import unittest

from backend.server import AuctionServer
from frontend.web import check_action, make_server


class EventStream:
    """Read Server-Sent Events from the bridge the way the page's EventSource does."""

    def __init__(self, port, session):
        """Open /api/events for one session and keep the response for reading."""
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        self.conn.request("GET", f"/api/events?session={session}")
        self.resp = self.conn.getresponse()

    def next(self):
        """Return the next event's JSON object, skipping keep-alive comments."""
        while True:
            line = self.resp.fp.readline()
            if not line:
                raise EOFError("stream closed")
            if line.startswith(b"data: "):
                return json.loads(line[6:])

    def wait_type(self, kind, limit=40):
        """Return the first event of the given type."""
        for _ in range(limit):
            msg = self.next()
            if msg.get("type") == kind:
                return msg
        raise AssertionError(f"no {kind} event")

    def close(self):
        """Drop the stream, as closing the window does (the response holds the socket too)."""
        self.resp.close()
        self.conn.close()


class WebBridgeTests(unittest.TestCase):
    """The bridge forwards real protocol traffic and refuses anything else."""

    def setUp(self):
        """Start an auction server and a bridge, both on free loopback ports."""
        self.server = AuctionServer("127.0.0.1", 0, [("Lamp", 10)], duration=30, pause=0.2,
                                    min_increment=1, min_clients=1, anti_snipe=0)
        self.server.start()
        self.addCleanup(self.server.stop)
        defaults = {"host": "127.0.0.1", "port": self.server.port, "nick": "", "role": "bidder"}
        self.httpd = make_server("127.0.0.1", 0, defaults)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.addCleanup(self.httpd.bridge.close_all)

    def request(self, method, path, body=None, content_type="application/json"):
        """Send one HTTP request to the bridge and return (status, parsed JSON or raw bytes)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        headers = {"Content-Type": content_type} if data is not None else {}
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        try:
            return resp.status, json.loads(raw)
        except ValueError:
            return resp.status, raw

    def join(self, nick, role="bidder"):
        """Connect a session and open its event stream; return (session, stream)."""
        status, data = self.request("POST", "/api/connect",
                                    {"host": "127.0.0.1", "port": self.server.port, "nick": nick, "role": role})
        self.assertEqual(status, 200, data)
        stream = EventStream(self.port, data["session"])
        self.addCleanup(stream.close)
        return data["session"], stream

    def test_bid_round_trip_over_tcp(self):
        """A bid posted by the page is accepted by the server and broadcast to others."""
        alice, a_events = self.join("alice")
        welcome = a_events.wait_type("welcome")
        self.assertEqual(welcome["balance"], 500)
        start = a_events.wait_type("item_start")
        _bob, b_events = self.join("bob")
        b_events.wait_type("welcome")

        status, _ = self.request("POST", "/api/send",
                                 {"session": alice, "type": "bid", "amount": 15,
                                  "auction_id": start["auction_id"], "id": 1})
        self.assertEqual(status, 200)
        accepted = a_events.wait_type("bid_accepted")
        self.assertEqual((accepted["amount"], accepted["id"]), (15, 1))
        seen = b_events.wait_type("new_high_bid")
        self.assertEqual((seen["nick"], seen["amount"]), ("alice", 15))

    def test_leaving_frees_the_nickname(self):
        """Closing a window must not leave its name stuck in the room."""
        session, events = self.join("carol", "auctioneer")
        events.wait_type("welcome")
        self.assertEqual(self.request("POST", "/api/leave", {"session": session})[0], 200)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and "carol" in self.server.clients:
            time.sleep(0.05)
        self.assertNotIn("carol", self.server.clients)
        _again, events = self.join("carol", "auctioneer")
        self.assertEqual(events.wait_type("welcome")["nick"], "carol")

    def test_closed_stream_disconnects_from_server(self):
        """When the tab or window goes away, the TCP connection is closed too."""
        _session, events = self.join("dave")
        events.wait_type("welcome")
        events.close()
        deadline = time.monotonic() + 5    # the bridge checks the stream every second
        while time.monotonic() < deadline and "dave" in self.server.clients:
            time.sleep(0.1)
        self.assertNotIn("dave", self.server.clients)

    def test_rejects_bad_requests(self):
        """Form posts, unknown actions, bad sessions and path tricks are refused."""
        self.assertEqual(self.request("POST", "/api/connect", b"nick=x",
                                      "application/x-www-form-urlencoded")[0], 415)
        self.assertEqual(self.request("POST", "/api/connect",
                                      {"host": "127.0.0.1", "port": self.server.port, "nick": "bad name"})[0], 400)
        self.assertEqual(self.request("POST", "/api/send", {"session": "nope", "type": "status"})[0], 404)
        self.assertEqual(self.request("GET", "/../backend/server.py")[0], 404)
        self.assertEqual(self.request("GET", "/%2e%2e/protocol.py")[0], 404)
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Live Auction", body)

    def test_unreachable_server_is_reported(self):
        """A wrong port is a clear error, not a hang."""
        self.server.stop()
        status, data = self.request("POST", "/api/connect",
                                    {"host": "127.0.0.1", "port": self.server.port, "nick": "erin"})
        self.assertEqual((status, data["error"]), (502, "unreachable"))

    def test_check_action(self):
        """Only well-formed bids, listings and status requests are forwarded."""
        self.assertIsNone(check_action({"type": "bid", "amount": 5, "auction_id": 1}))
        self.assertEqual(check_action({"type": "bid", "amount": 0}), "invalid_amount")
        self.assertEqual(check_action({"type": "bid", "amount": True}), "invalid_amount")
        self.assertEqual(check_action({"type": "bid", "amount": 5, "auction_id": "1"}), "invalid_auction")
        self.assertIsNone(check_action({"type": "list_item", "name": "Lamp", "start_price": 5, "duration": 30}))
        self.assertEqual(check_action({"type": "list_item", "name": "", "start_price": 5, "duration": 30}),
                         "invalid_item")
        self.assertEqual(check_action({"type": "list_item", "name": "Lamp", "start_price": 5, "duration": 2}),
                         "invalid_item")
        self.assertEqual(check_action({"type": "join"}), "unknown_type")


if __name__ == "__main__":
    unittest.main()
