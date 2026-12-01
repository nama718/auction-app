"""Pin down auction clock boundaries without relying on thread timing or sleeps."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend.server import AuctionServer, MAX_EXTENSIONS


class DeadlineTests(unittest.TestCase):
    """Exercise the production bid decision with two funded bidders and a fixed clock."""

    def setUp(self):
        """Open one round at a known deadline; only the clock and send callback are fake."""
        self.server = AuctionServer("127.0.0.1", 0, [], duration=10, pause=0,
                                    min_increment=1, min_clients=1, anti_snipe=3)
        self.round = dict(auction_id=1, item="Watch", seller=None, start_price=10,
                          high_bid=10, high_bidder=None, accepted=0, extensions=0, ends_at=100.0)
        self.server.current = self.round
        self.server.accounts.update(alice=500, bob=500)

    def bid_at(self, now, nick, amount):
        """Capture the bidder's reply at the specified server time."""
        replies = []
        bidder = SimpleNamespace(nick=nick, role="bidder", send=replies.append)
        with patch("backend.server.time.monotonic", return_value=now):
            self.server._do_bid(bidder, dict(type="bid", id=amount, auction_id=1, amount=amount))
        self.assertEqual(len(replies), 1)
        return replies[0]

    def test_deadline_is_exclusive(self):
        """A bid just before closing counts; a bid exactly at closing cannot replace it."""
        self.server.anti_snipe = 0
        self.assertEqual(self.bid_at(99.999, "alice", 10)["type"], "bid_accepted")
        self.assertEqual(self.bid_at(100.0, "bob", 11)["reason"], "no_active_auction")
        self.assertEqual((self.round["high_bidder"], self.round["accepted"]), ("alice", 1))

    def test_extensions_stop_at_cap(self):
        """Bidders can still outbid each other after the cap but cannot postpone the close."""
        for index in range(MAX_EXTENSIONS + 1):
            old_end = self.round["ends_at"]
            reply = self.bid_at(old_end - 0.5, ("alice", "bob")[index % 2], 10 + index)
            extension = 3 if index < MAX_EXTENSIONS else 0
            self.assertEqual(reply["type"], "bid_accepted")
            self.assertEqual(reply["ends_in"], 0.5 + extension)
            self.assertEqual(self.round["ends_at"], old_end + extension)
        self.assertEqual(self.round["extensions"], MAX_EXTENSIONS)
        self.assertEqual(self.bid_at(self.round["ends_at"], "alice", 100)["reason"], "no_active_auction")
