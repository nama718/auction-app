# Live Auction Over TCP
Computer networks group 9
A multi-user online auction built with Python sockets and threads. A central
server runs timed auctions; any number of clients connect, bid, and see every
new bid live. The server decides which bid is valid and announces the winner.
Users join as a **bidder** (bids on items) or an **auctioneer** (lists items for
sale). If no auctioneer lists anything, the server runs its built-in item list.

The normal way to use the app is the **desktop app** (`client_app.py`): a
standalone window with a live stage, a rolling price, the auctioneer's chant in
the final seconds and a gavel when the lot closes. `client_web.py` opens the
same interface in a browser tab. The original Tkinter window (`client_gui.py`)
and a command-line client still work and speak the same protocol.

The server's default sale is a house catalogue of eight lots, from a 1954 Leica
to a Bugatti Chiron Super Sport, and every bidder starts with $8,000,000 of
play money. Each house lot is shown with its photograph, a catalogue note and an
estimate. The photographs come from Wikimedia Commons under Creative Commons
licenses and are credited in [frontend/web/lots/CREDITS.md](frontend/web/lots/CREDITS.md).

## Requirements
- Python 3.8 or newer (3.12+ recommended). **No compile step and no third-party packages.**
- Works on Windows, macOS and Linux.
- The desktop app opens its window with Microsoft Edge (built into Windows 10
  and 11), Google Chrome, Chromium or Brave. If none is installed it opens your
  default browser instead.
- The Tkinter fallback ships with Python on Windows and macOS. On some Linux
  installs run `sudo apt install python3-tk` first.
- If `python` is not recognized, use `py` (Windows) or `python3` (macOS/Linux).

## Where to read the code

Start with the [code walkthrough](code-walkthrough.md) for a complete auction round, including what happens when two bids arrive together.

Follow a bid from the screen to the server and back:

1. [Desktop app interface](frontend/web/app.js): `placeBid` reads the displayed lot and amount and posts it to the local bridge.
2. [Local bridge](frontend/web.py): `Handler._send` hands the bid to that window's `AuctionClient`, and `Handler._stream` relays every server message back to the window as a Server-Sent Event.
3. [TCP client](frontend/client.py): `AuctionClient.bid` sends the request. The reader delivers replies and broadcasts to the interface.
4. [Auction server](backend/server.py): `AuctionServer._do_bid` validates and records the bid under the auction lock. The module header describes the wire messages.
5. [Evaluation suite](evaluation/suite.py): start with `test_functionality` for the two-bidder flow, then `load_test` for concurrency and latency measurements.

The Tkinter client in [frontend/gui.py](frontend/gui.py) follows the same path through `AuctionApp.place_bid`. [Protocol limits](protocol.py) are shared by the clients and the server. The root scripts are the launch commands shown below.

## Quick start (everything on one computer)

Open a separate terminal window for each step. Replace `path\to\auction-app` with
the folder where you unzipped the project (e.g. `cd C:\Users\you\Downloads\auction-app`).

**1. Server**
```
cd path\to\auction-app
python server.py --port 5000 --duration 30
```

**2. Bidder window (alice)**
```
cd path\to\auction-app
python client_app.py --nick alice
```

**3. Bidder window (bob)**
```
cd path\to\auction-app
python client_app.py --nick bob
```

**4. Auctioneer window (carol)**
```
cd path\to\auction-app
python client_app.py --nick carol --role auctioneer
```

Each window opens on a connect screen (name, role and server). It is
pre-filled with `127.0.0.1` and port `5000`, so just press **Enter the room**.
Closing a window disconnects that user. Every window runs its own local bridge
on a free port, so any number of them can share one computer.

To use a browser tab instead of a window, run `python client_web.py` and open
`http://127.0.0.1:8080`. Each tab is a separate user. The Tkinter window is still
available with `python client_gui.py --nick alice`.

Server options: `--duration` (seconds per item), `--pause` (seconds between
items), `--min-clients` (wait for this many bidders before each item),
`--balance` (play money each bidder starts with, default 8000000),
`--items "Watch:50,Book:5"` (name:starting price; the default is the house catalogue), `--anti-snipe 3`,
`--host` (interface to listen on, default `0.0.0.0` = all interfaces).

## Running across different computers / networks

The server listens on all network interfaces by default, so clients on other
machines only need the server's address and port.

**Same Wi-Fi / same local network (LAN)**
1. On the server computer, find its local IP address: run `ipconfig` and read
   the *IPv4 Address* (for example `192.168.1.25`). On macOS/Linux use
   `ifconfig` or `ip addr`.
2. Start the server there: `python server.py --port 5000 --duration 30`
3. The first time, Windows Firewall asks whether to allow Python. Click
   **Allow access** (private networks). If it was blocked, open an
   Administrator PowerShell and run:
   ```
   netsh advfirewall firewall add rule name="Auction" dir=in action=allow protocol=TCP localport=5000
   ```
4. On each other computer, start the GUI pointing at that IP:
   ```
   python client_app.py --host 192.168.1.25 --port 5000 --nick alice
   ```
   (or open **Server** on the connect screen and type the IP there).

**Different networks:** Use a private team VPN and connect to the server's VPN address. This classroom application uses plaintext TCP and nickname-based accounts. Keep it on a trusted network. For a single-computer demo, pass `--host 127.0.0.1` to the server.

**If a client cannot connect**: check that the server is running, the IP and
port are right, both machines are on the same network (or the VPN is up), and
the firewall allows TCP on the port. Test with
`Test-NetConnection 192.168.1.25 -Port 5000` in PowerShell.

## Using the desktop app
- **The stage** shows the lot's photograph, its catalogue note and estimate, the current bid
  and who leads, a countdown ring, and a price tape that plots every accepted
  bid of the lot. In the last three seconds the auctioneer's chant runs
  ("Going once", "Going twice", "Last call"), and the gavel falls when the lot
  closes. A late bid that extends the deadline shows **+ time added**.
- **Bidder:** the box pre-fills the minimum next bid. Type any amount (commas
  are fine) and press **Enter** or the bid button, or use the quick raises:
  **Min** bids the minimum at once, and the other chips add a raise sized to the
  price. **Space** raises your paddle at the minimum, and the arrow keys adjust
  the amount (hold Shift for bigger steps). Being outbid flashes the screen
  edges and shows who took the lead.
- **Auctioneer:** name the lot, set the starting price, drag the duration, and
  click **Add to queue**.
- **The rail** shows the queue, who is in the room and who leads, and a live
  activity feed. The top bar shows your balance (with any amount held by your
  leading bid) and the round trip of your last bid: browser to bridge to server
  over TCP and back.
- **Sound** is synthesised in the window and plays only in the window you are
  looking at. Press **M** or the speaker button to mute.
- When every lot is sold, **That's a wrap** lists each lot, its seller, winner
  and price, plus your own totals.

## Rules
- Roles: a bidder can bid but not list items. An auctioneer can list items but
  not bid, so nobody can bid on their own item. Listed items wait in a queue
  (max 20) behind the built-in items and run one after another; each listing
  has its own starting price and duration (5 to 300 seconds).
- Money: every bidder starts with the server's `--balance` (default 8,000,000). A bid
  above your balance is refused. When an item ends, the winner is charged and
  the auctioneer who listed it is paid (built-in items are sold by "the
  house"). A winner who disconnects is still charged, and balances are kept for
  the whole server run, so reconnecting does not reset your money. Auctioneers
  start at 0 and earn by selling.
- Bids: a bid must beat the current high bid by at least the minimum increment
  (default 1), you cannot outbid yourself, and a bid in the last 3 seconds
  extends the auction by 3 seconds (up to 3 times) to stop last-second sniping.
- Dead connections: the server turns on TCP keepalive for every client, so a
  user whose laptop loses Wi-Fi (no goodbye is ever sent) is detected and
  removed after about a minute instead of staying "online" forever.

Quick demo: start the server, open two bidder GUIs and one auctioneer GUI, bid
back and forth, close one bidder window abruptly and watch the others keep going.

## Run the evaluation
```
cd path\to\auction-app
python eval_tests.py          # full run, about 60 seconds
python eval_tests.py --quick  # smaller load test
```
It starts its own server on a free port (no need to start yours), prints PASS/FAIL for each check, and saves the
load-test numbers to `results.json`. The full run includes 10, 25 and 50 local bidders. RTT measures bid-to-reply time on loopback; broadcast timing measures arrival at the client callback, before GUI rendering.

## What the network tests establish

A bid carries the auction ID the bidder saw. The server checks that ID, the price, the balance and its own monotonic deadline under one lock. Lock acquisition determines the winner of an equal-price race. Client timestamps are for measurements only. Each accepted bid increments the auction's sequence number once. The bidder's reply and the observers' updates carry the same sequence and remaining time, so the bidder can update its clock without requesting another snapshot.

The evaluation sends a join across two writes and a status command in the same write as the end of the join. TCP carries bytes and can choose different packet boundaries. The test checks that the server decodes both complete messages in order. A separate two-bidder race checks that only one equal-price offer wins, both screens' underlying messages agree on the extended deadline, and a late joiner gets the current price and sequence in its first snapshot.

Run the deterministic timing, client lifecycle and desktop-bridge checks with `python -m unittest discover -s evaluation -v`. The bridge tests drive the HTTP and event-stream side against a real auction server over TCP, including a window that closes without saying goodbye. They supplement the real TCP evaluation above. The deadline checks control the server clock so the exact closing instant can be tested without guessing when a thread will wake up.

**Reconnect demo:** Alice bids, Bob outbids her, then Alice disconnects and rejoins using her original nickname. Her feed shows her last accepted bid while the live card shows Bob leading. The server stores one receipt per nickname in memory. The load test also checks every bidder's ordered sequence of accepted updates, since agreeing on the winner alone could hide a missed price change.

### Local evaluation on Windows, November 23, 2026

The full suite passed 75 checks. Each load round ran for eight seconds using clients and a separate server process on one computer. RTT runs from the client sending its bid to receiving the server's decision. A rejection is a processed decision and counts toward throughput.

| Concurrent bidders | Replies measured | Accepted | Rejected | Median RTT | 95th percentile RTT |
|---:|---:|---:|---:|---:|---:|
| 10 | 714 | 669 | 45 | 0.94 ms | 1.86 ms |
| 25 | 1839 | 1512 | 327 | 1.19 ms | 3.12 ms |
| 50 | 3592 | 2632 | 960 | 1.11 ms | 2.78 ms |

These measurements cover loopback communication. A two-laptop rehearsal should record the network used, confirm both screens agree on the final winner and price, and measure client-side round-trip time if comparing LAN performance. One-way timing across separate machines needs synchronized clocks.

### Two-laptop rehearsal

Start the usual server on laptop A. From laptop B, replace the example address with A's LAN address:

```sh
python -m evaluation.measure_rtt --host 192.168.1.25 --samples 100
```

The probe joins as an auctioneer, places no bids, and measures 100 status requests on one TCP connection. Save the printed median and 95th percentile with the Wi-Fi setup and whether the room was idle or busy. These are application round trips measured on laptop B. They exclude initial connection setup and screen rendering. For a fair local comparison, run the same command on A with `--host 127.0.0.1`.

## Optional: command-line client
```
python client.py --host 127.0.0.1 --port 5000 --nick alice
python client.py --nick carol --role auctioneer     # then: list 20 Vintage Lamp
```
Type a whole number to bid, `status` to see the current item, `quit` to leave.

## Protocol summary
One JSON object per line, ending in `\n` (TCP is a byte stream, so the newline
marks message boundaries). Full message list and the reasoning behind the design
are documented in the header comment of `backend/server.py`.

Each active state and item start includes an integer auction_id. Bids must echo the ID of the displayed item; older clients must be updated. Results are announced when the queue drains, even with an auctioneer connected. Nicknames identify play-money balances on a trusted demo network; they do not authenticate returning users.

Client to server: `join` (with `role`), `bid`, `list_item` (auctioneers only),
`status`, `leave`.
Server to client: `welcome`, `item_start`, `state`, `queue`, `balance`, `bid_accepted`,
`bid_rejected`, `item_listed`, `list_rejected`, `new_high_bid`, `auction_end`,
`user_joined`, `user_left`, `all_done`, `error`.
