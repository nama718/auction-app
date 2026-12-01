"""Measure status-request round trips against the auction server from this laptop."""

import argparse
import json
import socket
import statistics
import time
import uuid


def measure(host, port, samples):
    """Use one TCP connection and one outstanding request to match each reply."""
    elapsed = []
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with sock.makefile("rb") as stream:
            def receive(kind):
                """Skip unrelated broadcasts while waiting for the expected reply."""
                while True:
                    line = stream.readline()
                    if not line:
                        raise ConnectionError("Server closed the connection")
                    message = json.loads(line)
                    if message["type"] == "error":
                        raise ValueError(message["code"])
                    if message["type"] == kind:
                        return

            # An auctioneer can observe without triggering the minimum-bidder rule.
            join = dict(type="join", nick="probe_" + uuid.uuid4().hex[:8], role="auctioneer")
            sock.sendall((json.dumps(join) + "\n").encode())
            receive("welcome")
            receive("state")  # Join sends its own snapshot before our first request.
            for _ in range(samples):
                start = time.perf_counter()
                sock.sendall(b'{"type":"status"}\n')
                receive("state")
                elapsed.append((time.perf_counter() - start) * 1000)
            sock.sendall(b'{"type":"leave"}\n')
    return elapsed


def main():
    """Print a report-ready summary using only the client laptop's clock."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--samples", type=int, default=100)
    args = parser.parse_args()
    if not 1 <= args.samples <= 1000:
        parser.error("--samples must be between 1 and 1000")
    try:
        times = sorted(measure(args.host, args.port, args.samples))
    except (OSError, ValueError) as error:
        parser.exit(1, f"Measurement failed: {error}\n")
    print(json.dumps(dict(operation="status round trip", host=args.host, port=args.port,
                          samples=len(times), median_ms=round(statistics.median(times), 3),
                          p95_ms=round(times[(95 * len(times) - 1) // 100], 3)), indent=2))


if __name__ == "__main__":
    main()
