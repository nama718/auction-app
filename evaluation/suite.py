#!/usr/bin/env python3
"""
eval_tests.py - Automated evaluation of the auction server.

Five groups of tests (these map to the "Evaluations" section of the report):
  1. FUNCTIONALITY - normal bidding works end to end.
  2. ROBUSTNESS    - crashes, garbage input and oversized messages do not hurt
                     the server or the other clients.
  3. AUCTIONEER    - the seller role: listing items, the queue, and its rules.
  4. BALANCES      - play money: limits, charging winners, paying auctioneers.
  5. LOAD          - N simulated bidders hammer one item at once; we check
                     correctness invariants and measure latency.

The server is started as a SEPARATE PROCESS (like in real use) so the numbers
are not distorted by sharing Python's GIL with the test bots.

USAGE
    python3 eval_tests.py              # everything (about 60 s)
    python3 eval_tests.py --quick      # smaller load test
Results are printed and saved to results.json.
"""

import argparse
import json
import random
import socket
import statistics
import subprocess
import sys
import threading
import time

from frontend.client import AuctionClient

PASSED, FAILED = [], []


def check(name, condition):
    """Record and print one PASS/FAIL line."""
    (PASSED if condition else FAILED).append(name)
    print(f"  [{'PASS' if condition else 'FAIL'}] {name}", flush=True)


def free_port():
    """Ask the OS for an unused TCP port so tests never collide."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class ServerProc:
    """Context manager: run server.py in a subprocess on a free port."""

    def __init__(self, items, duration, pause=0.3, min_clients=1, anti_snipe=0, balance=10**6):
        # Default balance is huge so older tests (and the load bots, whose
        # prices climb into the thousands) are never limited by money.
        """Prepare the command that starts server.py on a free port with these settings."""
        self.port = free_port()
        self.cmd = [sys.executable, "server.py", "--host", "127.0.0.1",
                    "--port", str(self.port), "--items", items,
                    "--duration", str(duration), "--pause", str(pause),
                    "--min-clients", str(min_clients), "--anti-snipe", str(anti_snipe),
                    "--balance", str(balance)]

    def __enter__(self):
        """Start the server process and wait until it accepts connections."""
        self.proc = subprocess.Popen(self.cmd, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        for _ in range(100):  # wait up to ~5 s for the port to accept connections
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return self
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("server did not start")

    def __exit__(self, *exc):
        """Stop the server process when the 'with' block ends."""
        self.proc.terminate()
        self.proc.wait(timeout=5)

    def alive(self):
        """True while the server process has not crashed."""
        return self.proc.poll() is None


class Probe:
    """A client that records every message so tests can wait for specific ones."""

    def __init__(self, port, nick, role="bidder"):
        """Connect a client that records every message it receives."""
        self.msgs = []
        self.cv = threading.Condition()
        self.client = AuctionClient("127.0.0.1", port, nick, self._on_msg, role)
        self.client.connect()

    def _on_msg(self, msg, _t):
        """Reader-thread callback: store the message and wake any waiting test."""
        with self.cv:
            self.msgs.append(msg)
            self.cv.notify_all()

    def wait(self, predicate, timeout=6.0):
        """Return the first recorded message matching predicate, or None."""
        deadline = time.time() + timeout
        with self.cv:
            while True:
                for m in self.msgs:
                    if predicate(m):
                        return m
                left = deadline - time.time()
                if left <= 0:
                    return None
                self.cv.wait(left)

    def wait_type(self, mtype, timeout=6.0, **fields):
        """Wait for a message of this type whose fields match (e.g. nick='bob')."""
        return self.wait(lambda m: m.get("type") == mtype
                         and all(m.get(k) == v for k, v in fields.items()), timeout)


# ------------------------------------------------------------ 1. FUNCTIONALITY
def test_functionality():
    """Group 1: normal bidding works end to end."""
    print("\n== 1. Functionality ==")
    with ServerProc("Test Item:10", duration=3, min_clients=3) as s:
        a, b, c = (Probe(s.port, n) for n in ("alice", "bob", "carol"))
        check("all three clients receive welcome", all(p.wait_type("welcome") for p in (a, b, c)))
        check("auction starts once 3 users joined", all(p.wait_type("item_start") for p in (a, b, c)))

        a.client.bid(12, 1)
        check("valid bid is accepted", a.wait_type("bid_accepted", id=1) is not None)
        check("other users are told about the new high bid",
              b.wait_type("new_high_bid", nick="alice", amount=12) is not None
              and c.wait_type("new_high_bid", nick="alice", amount=12) is not None)

        b.client.bid(11, 2)
        rej = b.wait_type("bid_rejected", id=2)
        check("bid below current high is rejected (too_low)", rej is not None and rej["reason"] == "too_low")

        b.client.bid(15, 3)
        check("higher bid takes the lead",
              b.wait_type("bid_accepted", id=3) is not None
              and a.wait_type("new_high_bid", nick="bob", amount=15) is not None)

        # After Bob outbids Alice, simulate her returning to check her receipt. The public leader alone
        # cannot tell Alice whether her own offer ever reached the server.
        a.client.close(abrupt=True)
        c.wait_type("user_left", nick="alice")
        a = Probe(s.port, "alice")
        welcome = a.wait_type("welcome") or {}
        receipt = welcome.get("last_accepted_bid") or {}
        check("outbid bidder recovers her private accepted bid after reconnect",
              receipt.get("id") == 1 and receipt.get("amount") == 12
              and receipt.get("item") == "Test Item" and receipt.get("seq") == 1)
        snapshot = a.wait_type("state") or {}
        check("historical receipt and current leader refer to the same round",
              snapshot.get("high_bidder") == "bob" and receipt.get("auction_id") == snapshot.get("auction_id"))
        dup = Probe(s.port, "alice")
        check("duplicate nickname is refused", dup.wait_type("error", code="nick_taken") is not None)

        ends = [p.wait_type("auction_end", timeout=8) for p in (a, b, c)]
        check("everyone is told the same winner and price",
              all(e and e["winner"] == "bob" and e["amount"] == 15 for e in ends))
        a.client.bid(99, 4)
        rej = a.wait_type("bid_rejected", id=4)
        check("bid after the auction ends is rejected", rej is not None and rej["reason"] == "no_active_auction")
        for p in (a, b, c):
            p.client.close()


# ---------------------------------------------------------------- 2. ROBUSTNESS
def test_stream_and_contention():
    """Exercise the wire directly, then race two real clients on one price."""
    with ServerProc("Headphones:20", duration=3, min_clients=2, anti_snipe=4) as server:
        # A TCP read can end inside a message or include several commands.
        # Join in two writes and put a status request after the second half.
        with socket.create_connection(("127.0.0.1", server.port), timeout=3) as sock:
            with sock.makefile("rb") as replies:
                sock.sendall(b'{"type":"jo')
                sock.sendall(b'in","nick":"observer","role":"auctioneer"}\n{"type":"status"}\n')
                check("split join frame accepted", json.loads(replies.readline())["type"] == "welcome")
                states = 0
                while states < 2:
                    states += json.loads(replies.readline())["type"] == "state"
                check("join snapshot and coalesced status both delivered", states == 2)

        players = [Probe(server.port, name) for name in ("north", "south")]
        try:
            starts = [p.wait_type("item_start") for p in players]
            gate = threading.Barrier(2)
            def offer(player):
                """Wait for the other bidder so both compete for the same price."""
                gate.wait(timeout=2)
                player.client.bid(25, 1)
            threads = [threading.Thread(target=offer, args=(p,)) for p in players]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            results = [p.wait(lambda m: m["type"] in ("bid_accepted", "bid_rejected")) for p in players]
            check("equal-price race produces one acceptance and one rejection",
                  sorted(r["type"] for r in results if r) == ["bid_accepted", "bid_rejected"])
            for i, reply in enumerate(results):
                if reply and reply["type"] == "bid_accepted":
                    seen = players[1-i].wait_type("new_high_bid")
                    check("bidder and observer receive identical committed state",
                          seen and all(reply[k] == seen[k] for k in ("amount", "seq", "auction_id", "ends_in")))
                    check("both clients see the anti-sniping extension", seen and seen["ends_in"] > starts[i]["ends_in"])
            late = Probe(server.port, "late")
            try:
                state = late.wait_type("state")
                check("late join recovers the winning bid and round sequence",
                      state and state["seq"] == 1 and state["high_bid"] == 25
                      and state["auction_id"] == starts[0]["auction_id"])
            finally:
                late.client.close()
        finally:
            for player in players:
                player.client.close()


def test_robustness():
    """Group 2: crashes, garbage and oversized input do not hurt the server."""
    print("\n== 2. Robustness ==")
    with ServerProc("Robust Item:10", duration=4, min_clients=3) as s:
        a, b, c = (Probe(s.port, n) for n in ("alice", "bob", "carol"))
        for p in (a, b, c):
            p.wait_type("item_start")

        c.client.bid(20, 1)
        c.wait_type("bid_accepted")
        c.client.close(abrupt=True)  # carol "crashes" while she is the high bidder
        check("others are told when a client crashes", a.wait_type("user_left", nick="carol") is not None)
        check("server keeps running after a client crash", s.alive())

        b.client.bid(21, 2)
        check("auction continues; the crashed user's bid still stands (21 > 20 needed)",
              b.wait_type("bid_accepted", id=2) is not None)

        # Garbage input over a raw socket (no AuctionClient, so we control the bytes).
        raw = socket.create_connection(("127.0.0.1", s.port), timeout=3)
        raw.sendall(b"this is not json\n")
        raw.sendall(b'{"type":"bid","amount":99}\n')
        # TCP can split two replies across reads. Consume both complete lines.
        reader = raw.makefile("rb")
        data = (reader.readline() + reader.readline()).decode()
        check("malformed JSON gets an error, not a crash", "bad_json" in data)
        check("bidding before joining is refused", "join_first" in data)

        # Cross the 4096-byte limit by one byte. Extra unread input can cause
        # Windows to reset the connection before delivering the final reply.
        raw.sendall(b"x" * 4097)
        got = b""
        try:
            while True:
                chunk = reader.read1(4096)
                if not chunk:
                    break
                got += chunk
        except OSError:
            pass
        check("oversized message gets error and disconnect", b"line_too_long" in got)
        reader.close()
        raw.close()

        for i, bad in enumerate(["lots", -5, True, 1.5], start=10):
            b.client.send({"type": "bid", "amount": bad, "id": i})
        results = [b.wait_type("bid_rejected", id=i) for i in range(10, 14)]
        check("invalid amounts (string, negative, bool, float) are rejected",
              all(r and r["reason"] == "invalid_amount" for r in results))

        check("server still alive after all abuse", s.alive())
        a.client.bid(30, 3)
        check("normal bidding still works afterwards", a.wait_type("bid_accepted", id=3) is not None)
        end = b.wait_type("auction_end", timeout=8)
        check("auction still finishes with correct winner", end is not None and end["winner"] == "alice"
              and end["amount"] == 30)
        for p in (a, b):
            p.client.close()


def test_keepalive():
    """Dead-connection detection: the server enables TCP keepalive on its sockets.

    We cannot unplug a cable in a test, so we check the part we control: that the
    option is switched on, with the short timers, on a real connected socket."""
    from backend import server  # the same helper the server applies to every accepted client
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    cli = socket.create_connection(listener.getsockname())
    srv_side, _ = listener.accept()
    server.enable_keepalive(srv_side, idle=20, interval=5, probes=2)
    ok = srv_side.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) != 0
    if hasattr(socket, "TCP_KEEPIDLE"):  # Linux exposes the timers, so verify them too
        ok = ok and (srv_side.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE) == 20
                     and srv_side.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL) == 5
                     and srv_side.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT) == 2)
    check("server turns on TCP keepalive (with short timers) to detect dead clients", ok)
    for sk in (cli, srv_side, listener):
        sk.close()


# ---------------------------------------------------------------- 3. AUCTIONEER
def test_auctioneer():
    """Group 3: listing items, the queue, and the auctioneer rules."""
    print("\n== 3. Auctioneer role ==")
    # min_clients=2: the built-in item waits in the queue until two bidders are in,
    # which gives us time to list an item behind it.
    with ServerProc("House Item:10", duration=3, min_clients=2) as s:
        carol = Probe(s.port, "carol", "auctioneer")
        w = carol.wait_type("welcome")
        check("auctioneer joins and is told its role", w is not None and w["role"] == "auctioneer")
        alice = Probe(s.port, "alice")
        w = alice.wait_type("welcome")
        check("default role is bidder", w is not None and w["role"] == "bidder")
        mallory = Probe(s.port, "mallory", "hacker")
        check("unknown role is refused", mallory.wait_type("error", code="invalid_role") is not None)

        carol.client.list_item("Antique Lamp", 20, 5, req_id=1)
        ok = carol.wait_type("item_listed", id=1)
        check("auctioneer can list an item (queued behind the default one)",
              ok is not None and ok["position"] == 2)
        q = alice.wait(lambda m: m.get("type") == "queue" and len(m["items"]) == 2)
        check("everyone is told about the updated queue",
              q is not None and q["items"][1]["item"] == "Antique Lamp" and q["items"][1]["seller"] == "carol")

        alice.client.send({"type": "list_item", "name": "Sneaky", "start_price": 5, "id": 2})
        rej = alice.wait_type("list_rejected", id=2)
        check("a bidder cannot list items", rej is not None and rej["reason"] == "not_auctioneer")

        bad = [("", 5, 10), ("x" * 41, 5, 10), ("Ok", -5, 10), ("Ok", 1.5, 10),
               ("Ok", True, 10), ("Ok", 5, 1), ("Ok", 5, 9999), (123, 5, 10)]
        for i, (n, p, d) in enumerate(bad, start=10):
            carol.client.list_item(n, p, d, req_id=i)
        results = [carol.wait_type("list_rejected", id=i) for i in range(10, 10 + len(bad))]
        check("invalid listings (name, price, duration) are rejected",
              all(r and r["reason"] == "invalid_item" for r in results))

        bob = Probe(s.port, "bob")  # second bidder: the default item can start now
        st = alice.wait_type("item_start", item="House Item")
        check("default item still runs when nobody lists first (seller is null)",
              st is not None and st["seller"] is None)
        carol.client.bid(50, 3)
        rej = carol.wait_type("bid_rejected", id=3)
        check("an auctioneer cannot bid", rej is not None and rej["reason"] == "auctioneer_cannot_bid")

        old_id = st["auction_id"]
        st = alice.wait_type("item_start", item="Antique Lamp", timeout=8)
        alice.client.bid(99, 90, auction_id=old_id)
        check("previous item bid rejected", alice.wait_type("bid_rejected", id=90, reason="stale_auction") is not None)
        check("listed item starts next with its seller, price and own duration",
              st is not None and st["seller"] == "carol" and st["start_price"] == 20 and st["ends_in"] == 5)
        alice.client.bid(20, 4)
        check("bidders can bid on a listed item", alice.wait_type("bid_accepted", id=4) is not None)

        # While the Lamp runs the queue is empty, so exactly MAX_QUEUE of 25 fit.
        for i in range(25):
            carol.client.list_item(f"Spam{i}", 5, req_id=100 + i)
        outcomes = [carol.wait(lambda m, i=i: m.get("id") == 100 + i
                               and m.get("type") in ("item_listed", "list_rejected"))
                    for i in range(25)]
        listed = sum(1 for o in outcomes if o and o["type"] == "item_listed")
        full = sum(1 for o in outcomes if o and o.get("reason") == "queue_full")
        check("queue is capped (20 accepted, 5 told queue_full)", listed == 20 and full == 5)

        end = bob.wait_type("auction_end", item="Antique Lamp", timeout=10)
        check("auction_end names the seller, winner and price",
              end is not None and end["seller"] == "carol" and end["winner"] == "alice" and end["amount"] == 20)
        check("server still alive", s.alive())
        for p in (alice, bob, carol):
            p.client.close()

    with ServerProc("Solo:5", duration=2, pause=0.2) as s:
        a = Probe(s.port, "alice")
        check("without auctioneers the session still ends with all_done",
              a.wait_type("all_done", timeout=8) is not None)
        a.client.close()


# ------------------------------------------------------------------ 4. BALANCES
def test_balances():
    """Group 4: play money is limited, charged and paid correctly."""
    print("\n== 4. Balances ==")
    # Everyone starts with 100. A house item runs first, then carol's lamp.
    with ServerProc("Gadget:10", duration=3, min_clients=2, balance=100) as s:
        carol = Probe(s.port, "carol", "auctioneer")
        check("auctioneer starts with 0", carol.wait_type("welcome")["balance"] == 0)
        carol.client.list_item("Lamp", 5, 5, req_id=1)
        alice, bob = Probe(s.port, "alice"), Probe(s.port, "bob")
        check("bidders start with the --balance amount",
              alice.wait_type("welcome")["balance"] == 100 and bob.wait_type("welcome")["balance"] == 100)
        alice.wait_type("item_start", item="Gadget")

        alice.client.bid(150, 1)
        rej = alice.wait_type("bid_rejected", id=1)
        check("a bid above your balance is refused (insufficient_funds)",
              rej is not None and rej["reason"] == "insufficient_funds" and rej["balance"] == 100)
        alice.client.bid(60, 2)
        # Separate TCP connections have no shared send order. This test needs
        # Alice to lead first so it can check that the outbid bidder pays nothing.
        alice_accepted = alice.wait_type("bid_accepted", id=2)
        bob.client.bid(80, 3)
        bob_accepted = bob.wait_type("bid_accepted", id=3)
        check("bids within the balance are accepted",
              alice_accepted is not None and bob_accepted is not None)

        b = bob.wait_type("balance", balance=20, timeout=6)
        check("the winner is charged the winning price (100 - 80 = 20)", b is not None)
        check("the outbid bidder is not charged",
              alice.wait_type("balance", timeout=0.5) is None)

        alice.wait_type("item_start", item="Lamp", timeout=6)
        bob.client.bid(21, 4)
        rej = bob.wait_type("bid_rejected", id=4)
        check("the reduced balance applies to the next item",
              rej is not None and rej["reason"] == "insufficient_funds" and rej["balance"] == 20)
        alice.client.bid(100, 5)  # alice can spend all of it: she was never charged
        check("bidding your entire balance is allowed", alice.wait_type("bid_accepted", id=5) is not None)
        alice.client.close(abrupt=True)  # she "crashes" while winning

        paid = carol.wait_type("balance", balance=100, timeout=8)
        check("the auctioneer is paid, even though the winner disconnected", paid is not None)
        published = carol.wait_type("all_done")
        alice2 = Probe(s.port, "alice")
        w = alice2.wait_type("welcome")
        check("results arrive with seller still connected", published is not None)
        check("winner reconnecting after final broadcast sees identical results",
              published is not None and alice2.wait_type("all_done", timeout=1) == published)
        check("balance survives disconnect and rejoin (cannot reset by reconnecting)",
              w is not None and w["balance"] == 0)
        check("server still alive", s.alive())
        for p in (alice2, bob, carol):
            p.client.close()


# -------------------------------------------------------------------- 5. LOAD
class Bot:
    """A simulated bidder that bids aggressively as soon as the item starts."""

    def __init__(self, port, idx):
        """Create a simulated bidder with counters for the latency statistics."""
        self.nick = f"bot{idx}"
        self.min_next = 1           # lowest bid we believe is currently legal
        self.pending = {}           # bid id -> time we sent it
        self.rtts = []              # bid -> accepted/rejected round trips (ms)
        self.bcast = []             # bid by another bot -> arrival here (ms)
        self.sequences = []          # own acceptances plus every other accepted bid
        self.accepted = []          # amounts the server accepted from us
        self.rejected = 0
        self.end = None
        self.started = threading.Event()
        self.finished = threading.Event()
        self.next_id = 0
        self.client = AuctionClient("127.0.0.1", port, self.nick, self._on_msg)

    def _on_msg(self, m, t):
        """Track the lowest legal price and record replies, broadcasts and the end."""
        kind = m.get("type")
        if kind in ("bid_accepted", "new_high_bid"):
            self.sequences.append(m["seq"])
        if kind == "item_start":
            self.min_next = m["start_price"]
            self.started.set()
        elif kind == "new_high_bid":
            self.min_next = m["amount"] + 1
            if m.get("client_ts"):
                self.bcast.append((t - m["client_ts"]) * 1000)
        elif kind == "bid_accepted":
            self.min_next = m["amount"] + 1
            self.accepted.append(m["amount"])
            self._reply(m)
        elif kind == "bid_rejected":
            self.rejected += 1
            self.min_next = max(self.min_next, m.get("minimum", 0))
            self._reply(m)
        elif kind == "auction_end":
            self.end = m
            self.finished.set()

    def _reply(self, m):
        """Match a bid_accepted or bid_rejected to the bid we sent; store the round trip."""
        sent = self.pending.pop(m.get("id"), None)
        if sent is not None:
            self.rtts.append((time.perf_counter() - sent) * 1000)

    def run(self):
        """Bid every 20-200 ms at (or just above) the lowest legal price. Many
        bots pick the same price at the same time, so many bids collide: that
        is the point, it stresses the server's locking."""
        if not self.started.wait(timeout=30):
            return
        while not self.finished.wait(random.uniform(0.02, 0.2)):
            self.next_id += 1
            self.pending[self.next_id] = time.perf_counter()
            try:
                self.client.bid(self.min_next + random.randint(0, 2), self.next_id)
            except OSError:
                break


def pct(values, p):
    """Return the p-th percentile of a list of numbers."""
    if not values:
        return float("nan")
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


def load_test(n_bots, duration):
    """Group 5: many bots bid at once; check the invariants and measure latency."""
    print(f"\n== 5. Load test: {n_bots} concurrent bidders, {duration}s ==")
    with ServerProc("Load Item:1", duration=duration, min_clients=n_bots) as s:
        bots = [Bot(s.port, i) for i in range(n_bots)]
        for b in bots:
            b.client.connect()
        threads = [threading.Thread(target=b.run, daemon=True) for b in bots]
        for t in threads:
            t.start()
        done = all(b.finished.wait(timeout=duration + 15) for b in bots)
        check(f"{n_bots} bots all saw the auction end", done)

        ends = [b.end for b in bots if b.end]
        all_acc = [a for b in bots for a in b.accepted]
        check("every bot got the identical auction_end message", len({json.dumps(e, sort_keys=True) for e in ends}) == 1)
        end = ends[0] if ends else {}
        # Matching winners can hide a missed update. Verify the exact order
        # seen by every bidder, including their own accepted replies.
        expected_sequence = list(range(1, end.get("accepted_bids", 0) + 1))
        check("every bidder saw every accepted bid exactly once and in order",
              bool(expected_sequence) and all(b.sequences == expected_sequence for b in bots))
        check("no lost or double-counted bids (server count == sum of bots' accepted)",
              end.get("accepted_bids") == len(all_acc))
        check("no two accepted bids share the same price", len(set(all_acc)) == len(all_acc))
        check("winning price equals the highest accepted bid", bool(all_acc) and end.get("amount") == max(all_acc))
        winner = next((b for b in bots if b.nick == end.get("winner")), None)
        check("winner is the bot that placed the winning bid", winner is not None and max(winner.accepted) == end.get("amount"))
        check("server still alive", s.alive())

        rtts = [x for b in bots for x in b.rtts]
        bc = [x for b in bots for x in b.bcast]
        total_bids = len(rtts)
        stats = {
            "bots": n_bots, "duration_s": duration,
            "bids_sent": total_bids,
            "bids_accepted": len(all_acc),
            "bids_rejected": sum(b.rejected for b in bots),
            "bids_per_sec": round(total_bids / duration, 1),
            "rtt_ms": {"median": round(statistics.median(rtts), 2), "p95": round(pct(rtts, 95), 2),
                       "p99": round(pct(rtts, 99), 2), "max": round(max(rtts), 2)},
            "broadcast_ms": {"median": round(statistics.median(bc), 2), "p95": round(pct(bc, 95), 2),
                             "p99": round(pct(bc, 99), 2), "max": round(max(bc), 2)},
        }
        print("  ", json.dumps(stats))
        for b in bots:
            b.client.close()
        return stats


def main():
    """Run all groups and write results.json."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="smaller load test")
    args = ap.parse_args()

    test_functionality()
    test_stream_and_contention()
    test_robustness()
    test_keepalive()
    test_auctioneer()
    test_balances()
    sizes = [(10, 5)] if args.quick else [(10, 8), (25, 8), (50, 8)]
    load = [load_test(n, d) for n, d in sizes]

    print(f"\nSUMMARY: {len(PASSED)} passed, {len(FAILED)} failed")
    for name in FAILED:
        print("  FAILED:", name)
    with open("results.json", "w") as f:
        json.dump({"passed": len(PASSED), "failed": FAILED, "load": load}, f, indent=2)
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
