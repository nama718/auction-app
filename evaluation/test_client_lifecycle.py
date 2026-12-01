"""Exercise the reusable client against real loopback sockets."""
import socket
import threading
import unittest

from frontend.client import AuctionClient


class ClientLifecycleTests(unittest.TestCase):
    """A disconnected socket must never take ownership of the next session."""

    def test_refused_connection_can_close_and_retry(self):
        """Reuse one client after refusal and after a deliberate local close."""
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            host, port = listener.getsockname()
            received = threading.Event()
            client = AuctionClient(host, port, "alice",
                                   lambda msg, _: received.set() if msg.get("auction_id") == 2 else None)
            self.addCleanup(client.close)
            with self.assertRaises(OSError):
                client.connect()
            client.close()
            listener.listen()
            listener.settimeout(3)
            client.connect()
            first, _ = listener.accept()
            with first:
                with self.assertRaises(OSError):
                    client.connect()
                client.close()
                client.close()
                client.connect()
                second, _ = listener.accept()
                with second:
                    second.sendall(b'{"type":"state","auction_id":2}\n')
                    self.assertTrue(received.wait(3))
                    self.assertEqual(client.auction_id, 2)

    def test_peer_close_releases_session(self):
        """A remote EOF clears the round and produces a disconnect event."""
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(3)
            disconnected = threading.Event()
            client = AuctionClient(*listener.getsockname(), "alice",
                                   lambda msg, _: disconnected.set() if msg["type"] == "_disconnected" else None)
            self.addCleanup(client.close)
            client.connect()
            peer, _ = listener.accept()
            with peer:
                peer.shutdown(socket.SHUT_WR)
                self.assertTrue(disconnected.wait(3))
                self.assertIsNone(client.sock)
                with self.assertRaises(ConnectionError):
                    client.send({"type": "status"})
