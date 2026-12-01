/* Live Auction: browser client.
 *
 * The page talks only to the local bridge (frontend/web.py):
 *   POST /api/connect  -> the bridge opens a TCP connection to the auction server
 *   GET  /api/events   -> every server message arrives here as a Server-Sent Event
 *   POST /api/send     -> bids, listings and status requests go back over TCP
 *
 * State handling mirrors frontend/gui.py so both clients behave the same:
 * the server is the referee, and the page only displays what it announced.
 */
"use strict";

const $ = (id) => document.getElementById(id);
const RING = 2 * Math.PI * 88;   // circumference of the countdown arc (r = 88)
const MIN_DURATION = 5, MAX_DURATION = 300, MAX_ITEM_NAME = 40;
const NICK_RE = /^[A-Za-z0-9_-]{1,16}$/;

const ERRORS = {
  nick_taken: "That name is already in the room. Pick another one.",
  invalid_nick: "Use 1 to 16 letters, digits, _ or -.",
  invalid_role: "The server did not accept that role.",
  line_too_long: "The server closed the connection (message too long).",
  invalid_port: "Port must be a number from 1 to 65535.",
  invalid_host: "Enter the server address.",
};
const REJECTIONS = {
  too_low: "Too low",
  already_highest: "You already have the highest bid",
  no_active_auction: "No lot is open right now",
  invalid_amount: "Enter a whole number above 0",
  auctioneer_cannot_bid: "Auctioneers cannot bid",
  insufficient_funds: "Not enough balance",
  stale_auction: "That lot has already closed",
  own_item: "You cannot bid on your own lot",
};
const LIST_REJECTIONS = {
  not_auctioneer: "Only auctioneers can list lots",
  invalid_item: "Check the name, price and duration",
  queue_full: "The queue is full. Wait for a lot to finish.",
};

/* ------------------------------------------------------------------ state */
let session = null;      // bridge session id for this tab
let stream = null;       // EventSource
let joined = false;
let reqId = 0;
let s = freshState();

function freshState() {
  return {
    nick: "", role: "bidder",
    item: null, seller: null, auctionId: null,
    startPrice: 0, highBid: 0, highBidder: null,
    active: false, ended: null,
    deadline: null, total: 1,      // deadline is a performance.now() timestamp in ms
    minIncrement: 1, minNext: 1,
    balance: 0, users: new Map(), queue: [],
    trace: [], lotStart: 0, lotEnd: null,   // accepted prices of this lot, for the trace
  };
}

/* ------------------------------------------------------------------ helpers */
const money = (n) => "$" + Number(n || 0).toLocaleString("en-US");
// Accepts "3,250,000", "$3250000" or "3 250 000": people type big prices with separators.
const wholeNumber = (text) => {
  const digits = String(text).replace(/[\s,$]/g, "");
  return /^\d{1,12}$/.test(digits) ? parseInt(digits, 10) : 0;
};
const grouped = (n) => Number(n).toLocaleString("en-US");
// "$2.25M", "$250K", "$9,500": short forms for chips, the queue and estimates.
function compact(n) {
  const trim = (v) => String(Number(v.toFixed(2)));
  if (n >= 1e6) return `$${trim(n / 1e6)}M`;
  if (n >= 1e4) return `$${trim(n / 1e3)}K`;
  return money(n);
}
// Round a raise to a figure an auctioneer would call: 1, 2.5 or 5 times a power of ten.
function niceStep(x) {
  if (!(x > 0)) return s.minIncrement;
  const p = Math.pow(10, Math.floor(Math.log10(x)));
  const m = x / p;
  const nice = m < 1.75 ? 1 : m < 3.75 ? 2.5 : m < 7.5 ? 5 : 10;
  return Math.max(s.minIncrement, Math.round(nice * p));
}
const priceBase = () => Math.max(s.highBid, s.startPrice, 1);
// What the bid box offers: the opening price, then the current bid plus the smallest
// quick raise, a figure a room bidder would actually call out (never below the minimum).
const suggestedBid = () => (s.highBidder ? Math.max(s.minNext, s.highBid + raises()[0]) : s.minNext);
// The next figure on the 1 - 2.5 - 5 - 10 ladder above a nice number.
function nextNice(x) {
  const p = Math.pow(10, Math.floor(Math.log10(x)));
  const m = Math.round((x / p) * 10) / 10;
  return Math.round((m < 2.5 ? 2.5 : m < 5 ? 5 : 10) * p);
}
// Three distinct raises: about 1% of the price, one rung up, and three rungs up.
const raises = () => {
  const small = niceStep(priceBase() * 0.01);
  const mid = nextNice(small);
  return [small, mid, nextNice(nextNice(mid))];
};
const clock = () => new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;

// House lots carry catalogue notes (catalog.js). An auctioneer's own listing never does,
// even if it happens to share a name with a house lot.
const lotInfo = (name, seller) => (!seller && typeof CATALOG !== "undefined" && CATALOG[name]) || null;

function hue(name) {
  let h = 0;
  for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) % 360;
  return h;
}
function avatar(name, cls = "") {
  const el = document.createElement("span");
  el.className = `avatar ${cls}`.trim();
  el.style.setProperty("--hue", hue(name));
  el.textContent = name.slice(0, 1);
  return el;
}
function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function post(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  let data = {};
  try { data = await res.json(); } catch { /* empty body */ }
  return { ok: res.ok, data };
}

/* ------------------------------------------------------------------ connect screen */
const form = $("connect-form");
const seg = form.querySelector(".segmented");
let chosenRole = "bidder";

function setRole(role) {
  chosenRole = role;
  seg.dataset.value = role;
  seg.querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.role === role)));
}
seg.addEventListener("click", (e) => {
  const b = e.target.closest("button[data-role]");
  if (b) setRole(b.dataset.role);
});
seg.addEventListener("keydown", (e) => {
  if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
    setRole(chosenRole === "bidder" ? "auctioneer" : "bidder");
    seg.querySelector(`[data-role="${chosenRole}"]`).focus();
    e.preventDefault();
  }
});

function updateServerSummary() {
  $("server-summary").textContent = `${$("host").value.trim() || "127.0.0.1"}:${$("port").value.trim() || "5000"}`;
}
$("host").addEventListener("input", updateServerSummary);
$("port").addEventListener("input", updateServerSummary);

function connectMsg(text, muted = false) {
  const m = $("connect-msg");
  m.textContent = text;
  m.classList.toggle("muted", muted);
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (session) return;
  const nick = $("nick").value.trim();
  const host = $("host").value.trim() || "127.0.0.1";
  const portText = $("port").value.trim() || "5000";
  if (!NICK_RE.test(nick)) return connectMsg(ERRORS.invalid_nick);
  const port = wholeNumber(portText);
  if (port < 1 || port > 65535) return connectMsg(ERRORS.invalid_port);

  s = freshState();
  s.nick = nick;
  s.role = chosenRole;
  joined = false;
  connectMsg("Connecting…", true);
  $("connect-btn").disabled = true;

  let res;
  try {
    res = await post("/api/connect", { host, port, nick, role: chosenRole });
  } catch {
    res = { ok: false, data: { error: "bridge_down" } };
  }
  if (!res.ok) {
    $("connect-btn").disabled = false;
    if (res.data.error === "unreachable") return connectMsg(`Could not reach ${host}:${port}. Is the server running?`);
    if (res.data.error === "bridge_down") return connectMsg("The local web client stopped. Restart client_web.py.");
    return connectMsg(ERRORS[res.data.error] || `Could not connect (${res.data.error}).`);
  }
  session = res.data.session;
  openStream(session);
});

function openStream(sid) {
  const es = (stream = new EventSource(`/api/events?session=${encodeURIComponent(sid)}`));
  es.onmessage = (e) => {
    if (sid !== session) return;          // a late event from a connection we left
    let msg;
    try { msg = JSON.parse(e.data); } catch { return; }
    handle(msg);
  };
  es.onerror = () => {
    // The bridge closes the stream when the TCP connection ends; never auto-retry.
    es.close();
    if (sid === session) dropConnection(joined ? "Disconnected from the server." : "The server closed the connection.");
  };
}

function closeSession() {
  if (stream) stream.close();
  stream = null;
  const sid = session;
  session = null;
  joined = false;
  if (sid) post("/api/leave", { session: sid }).catch(() => {});
}

function dropConnection(text) {
  closeSession();
  showConnect();
  connectMsg(text);
}

window.addEventListener("pagehide", () => {
  if (!session) return;
  const blob = new Blob([JSON.stringify({ session })], { type: "application/json" });
  navigator.sendBeacon("/api/leave", blob);
});

/* ------------------------------------------------------------------ screens */
function showConnect() {
  $("room").hidden = true;
  $("connect").hidden = false;
  $("results").hidden = true;
  $("connect-btn").disabled = false;
  document.body.dataset.mood = "idle";
  document.title = "Live Auction";
  clearRoom();
  showPhoto(null);
  $("nick").focus();
}

function showRoom() {
  $("connect").hidden = true;
  const room = $("room");
  room.hidden = false;
  room.classList.remove("entering");
  void room.offsetWidth;            // restart the entrance animation
  room.classList.add("entering");
  document.title = `${s.nick} · Live Auction`;
  const av = $("me-avatar");
  av.style.setProperty("--hue", hue(s.nick));
  av.textContent = s.nick.slice(0, 1);
  $("me-nick").textContent = s.nick;
  $("me-role").textContent = s.role;
  $("bid-dock").hidden = s.role !== "bidder";
  $("list-dock").hidden = s.role !== "auctioneer";
  connectMsg("");
  render();
  (s.role === "bidder" ? $("bid-amount") : $("list-name")).focus();
}

function clearRoom() {
  $("feed").replaceChildren();
  $("queue").replaceChildren();
  $("people").replaceChildren();
  $("list-hint").textContent = "";
  $("bid-hint").textContent = "";
  $("verdict").hidden = true;
  lastItemKey = null;
  peopleKey = "";
  seenPeople.clear();
}

/* ------------------------------------------------------------------ actions */
async function send(body, onSent) {
  if (!session) return;
  let res;
  try {
    res = await post("/api/send", { session, ...body });
  } catch {
    res = { ok: false, data: { error: "send_failed" } };
  }
  if (res.ok) return onSent && onSent();
  if (res.data.error === "send_failed" || res.data.error === "no_session") {
    // A failed write cannot tell whether the server received the action.
    dropConnection("Connection lost. Reconnect to check the outcome.");
  }
}

function placeBid() {
  if (!session || !s.active || s.role !== "bidder") return;
  const amount = wholeNumber($("bid-amount").value);
  if (amount <= 0) return hint("bid-hint", "Enter a whole number above 0", "bad");
  if (amount > s.balance) return hint("bid-hint", `Not enough balance (you have ${money(s.balance)})`, "bad");
  if (amount < s.minNext) return hint("bid-hint", `The minimum bid is ${money(s.minNext)}`, "bad");
  reqId += 1;
  hint("bid-hint", "Sending…", "");   // set before the request: the server's reply may arrive first
  sentAt.set(reqId, performance.now());
  send({ type: "bid", amount, auction_id: s.auctionId, id: reqId });
}

function setBid(amount) {
  $("bid-amount").value = grouped(Math.max(s.minNext, amount));
  syncBidButton();
}

$("bid-dock").addEventListener("submit", (e) => { e.preventDefault(); placeBid(); });
$("bid-dock").addEventListener("click", (e) => {
  const step = e.target.closest("[data-step]");
  if (step) {
    const cur = wholeNumber($("bid-amount").value) || s.minNext;
    setBid(cur + Number(step.dataset.step) * niceStep(priceBase() * 0.01));
    return;
  }
  const chip = e.target.closest("[data-raise]");
  if (chip) {
    const slot = Number(chip.dataset.raise);
    const raise = slot === 0 ? 0 : raises()[slot - 1] || 0;
    setBid(slot === 0 ? s.minNext : s.highBid + raise);
    if (slot === 0) placeBid();   // "Min" bids immediately, like the desktop client
  }
});
let lastTyped = 0;   // performance.now() of the last keystroke in the bid box
$("bid-amount").addEventListener("input", () => { lastTyped = performance.now(); syncBidButton(); });
$("bid-amount").addEventListener("blur", () => {
  const n = wholeNumber($("bid-amount").value);
  if (n > 0) $("bid-amount").value = grouped(n);
});
$("bid-amount").addEventListener("keydown", (e) => {
  if (e.key === "ArrowUp" || e.key === "ArrowDown") {
    e.preventDefault();
    const cur = wholeNumber($("bid-amount").value) || s.minNext;
    setBid(cur + (e.key === "ArrowUp" ? 1 : -1) * niceStep(priceBase() * 0.01) * (e.shiftKey ? 10 : 1));
  }
});

function syncBidButton() {
  const amount = wholeNumber($("bid-amount").value);
  $("bid-btn").textContent = amount > 0 && s.active ? `Bid ${money(amount)}` : "Place bid";
}

$("list-dur").addEventListener("input", () => { $("list-dur-out").textContent = durLabel($("list-dur").value); });
function durLabel(sec) {
  sec = Number(sec);
  return sec < 60 ? `${sec}s` : `${Math.floor(sec / 60)}m${sec % 60 ? ` ${sec % 60}s` : ""}`;
}

$("list-dock").addEventListener("submit", (e) => {
  e.preventDefault();
  const name = $("list-name").value.trim();
  const price = wholeNumber($("list-price").value);
  const duration = wholeNumber($("list-dur").value);
  if (!name || name.length > MAX_ITEM_NAME) return hint("list-hint", `The name must be 1 to ${MAX_ITEM_NAME} characters`, "bad");
  if (price <= 0) return hint("list-hint", "Starting price must be a whole number above 0", "bad");
  if (duration < MIN_DURATION || duration > MAX_DURATION) return hint("list-hint", `Duration must be ${MIN_DURATION} to ${MAX_DURATION} seconds`, "bad");
  reqId += 1;
  hint("list-hint", "Sending…", "");
  send({ type: "list_item", name, start_price: price, duration, id: reqId });
});

$("leave-btn").addEventListener("click", () => {
  closeSession();
  showConnect();
  connectMsg("");
});
$("results-close").addEventListener("click", () => { $("results").hidden = true; });
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("results").hidden) $("results").hidden = true;
});

function hint(id, text, tone) {
  const h = $(id);
  h.textContent = text;
  h.className = `dock-hint ${tone || ""}`.trim();
}

/* ------------------------------------------------------------------ message intake */
function handle(msg) {
  const t = msg.type;
  if (!joined) {
    if (t === "welcome") {
      joined = true;
      s.role = msg.role || s.role;
      s.balance = msg.balance || 0;
      const auct = new Set(msg.auctioneers || []);
      s.users = new Map((msg.users || []).map((u) => [u, auct.has(u) ? "auctioneer" : "bidder"]));
      showRoom();
      renderPeople();
      log(`You joined as ${s.nick}.`, "muted");
      const r = msg.last_accepted_bid;
      if (r) log(`Your last accepted bid: ${money(r.amount)} on ${r.item} (lot ${r.auction_id}, bid #${r.seq}).`, "muted");
    } else if (t === "error") {
      dropConnection(ERRORS[msg.code] || `Server error: ${msg.code}`);
    } else if (t === "_disconnected") {
      dropConnection("The server closed the connection.");
    }
    return;
  }

  switch (t) {
    case "state": onState(msg); break;
    case "item_start": onItemStart(msg); break;
    case "bid_accepted": {
      const was = s.deadline;
      s.highBid = msg.amount;
      s.highBidder = s.nick;
      s.minNext = msg.amount + s.minIncrement;
      setDeadline(msg.ends_in, was);
      pushTrace(msg.amount, s.nick);
      const rtt = takeRtt(msg.id);
      log(`You bid ${money(msg.amount)}. You're in the lead.`, "good");
      hint("bid-hint", rtt === null ? "You have the highest bid" : `Accepted in ${fmtMs(rtt)} · you have the highest bid`, "good");
      bumpPrice();
      flash("lead");
      sfx("lead");
      break;
    }
    case "bid_rejected": {
      if ("minimum" in msg) s.minNext = Math.max(s.minNext, msg.minimum);
      const why = REJECTIONS[msg.reason] || msg.reason;
      let extra = "minimum" in msg ? ` (minimum ${money(msg.minimum)})` : "";
      if ("balance" in msg) { s.balance = msg.balance; extra = ` (you have ${money(msg.balance)})`; }
      takeRtt(msg.id);
      log(`Bid rejected: ${why}${extra}`, "bad");
      hint("bid-hint", `${why}${extra}`, "bad");
      sfx("reject");
      break;
    }
    case "new_high_bid": {
      const was = s.deadline;
      const iLed = s.highBidder === s.nick;
      s.highBid = msg.amount;
      s.highBidder = msg.nick;
      s.minNext = msg.amount + s.minIncrement;
      setDeadline(msg.ends_in, was);
      pushTrace(msg.amount, msg.nick);
      log(`${msg.nick} bid ${money(msg.amount)}`, "bid");
      if (iLed && msg.nick !== s.nick) {
        toast(`Outbid by ${msg.nick} · ${money(msg.amount)}`, "warn");
        hint("bid-hint", `${msg.nick} outbid you. Minimum is now ${money(s.minNext)}.`, "bad");
        flash("outbid");
        sfx("outbid");
        if (navigator.vibrate) navigator.vibrate([40, 60, 40]);
        requestAnimationFrame(() => restart($("leader"), "shake"));
      } else {
        hint("bid-hint", "", "");
        sfx("bid");
      }
      bumpPrice();
      break;
    }
    case "auction_end": onEnd(msg); break;
    case "balance":
      s.balance = msg.balance;
      log(`Your balance is now ${money(s.balance)}`, "muted");
      break;
    case "queue":
      s.queue = msg.items || [];
      renderQueue();
      break;
    case "item_listed":
      hint("list-hint", `Listed ${msg.item}. It is #${msg.position} in the queue.`, "good");
      $("list-name").value = "";
      $("list-price").value = "";
      $("list-name").focus();
      log(`You listed ${msg.item}`, "good");
      toast(`${msg.item} is in the queue`, "good");
      break;
    case "list_rejected": {
      const why = LIST_REJECTIONS[msg.reason] || msg.reason;
      hint("list-hint", why, "bad");
      log(`Listing rejected: ${why}`, "bad");
      break;
    }
    case "user_joined":
      s.users.set(msg.nick, msg.role || "bidder");
      renderPeople();
      log(`${msg.nick} joined`, "muted");
      break;
    case "user_left":
      s.users.delete(msg.nick);
      renderPeople();
      log(`${msg.nick} left`, "muted");
      break;
    case "all_done":
      log("Every lot is closed. Thanks for bidding!", "warn");
      showResults(msg.results || []);
      break;
    case "error":
      log(`Error: ${msg.code}`, "bad");
      break;
    case "_disconnected":
      dropConnection("Disconnected from the server.");
      return;
  }
  render();
}

function setDeadline(endsIn, previous) {
  const next = performance.now() + endsIn * 1000;
  // Anti-sniping: a late bid pushes the deadline out. Make that visible.
  if (previous !== null && next - previous > 1500) { flashExtended(); lastChant = ""; }
  s.deadline = next;
  s.total = Math.max(s.total, endsIn);
}

function onState(msg) {
  if (msg.item === null || msg.item === undefined) {
    if (!s.ended) { s.item = null; s.active = false; s.deadline = null; }
    return;
  }
  s.auctionId = msg.auction_id;
  s.minIncrement = msg.min_increment;
  s.item = msg.item;
  s.seller = msg.seller || null;
  s.startPrice = msg.start_price;
  s.highBid = msg.high_bid;
  s.highBidder = msg.high_bidder;
  s.minNext = s.highBidder ? s.highBid + s.minIncrement : s.startPrice;
  s.total = Math.max(s.active ? s.total : 0, msg.ends_in, 1);
  s.deadline = performance.now() + msg.ends_in * 1000;
  if (!s.trace.length || s.trace[0].lot !== msg.auction_id) resetTrace(msg.auction_id, s.startPrice);
  if (s.highBidder) pushTrace(s.highBid, s.highBidder);
  s.active = true;
  s.ended = null;
}

function onItemStart(msg) {
  s.auctionId = msg.auction_id;
  s.minIncrement = msg.min_increment;
  s.item = msg.item;
  s.seller = msg.seller || null;
  s.startPrice = s.highBid = msg.start_price;
  s.minNext = msg.start_price;
  s.highBidder = null;
  s.ended = null;
  s.active = true;
  s.total = Math.max(msg.ends_in, 1);
  s.deadline = performance.now() + msg.ends_in * 1000;
  $("bid-amount").value = grouped(suggestedBid());
  $("results").hidden = true;
  resetTrace(msg.auction_id, msg.start_price);
  sfx("open");
  hint("bid-hint", "", "");
  log(`Lot ${msg.auction_id} opened: ${msg.item}${s.seller ? ` from ${s.seller}` : ""}, starting at ${money(msg.start_price)}`, "warn");
}

function onEnd(msg) {
  s.active = false;
  s.deadline = null;
  s.ended = msg;
  $("bid-amount").value = "";
  hint("bid-hint", "", "");
  s.lotEnd = performance.now();
  setChant("");
  gavel(msg.winner === s.nick);
  if (msg.winner) {
    log(`Sold: ${msg.item} to ${msg.winner} for ${money(msg.amount)}`, msg.winner === s.nick ? "good" : "warn");
    if (msg.winner === s.nick) { toast(`You won ${msg.item}`, "good"); confetti(); }
    else if (msg.seller === s.nick) toast(`${msg.item} sold for ${money(msg.amount)}`, "good");
  } else {
    log(`${msg.item} closed with no bids.`, "warn");
  }
}

/* ------------------------------------------------------------------ drawing */
let lastItemKey = null;

function render() {
  const live = s.item !== null;
  $("stage-live").hidden = !live;
  $("stage-idle").hidden = live;
  $("tape").hidden = !live;
  if (!live && lastItemKey === null) showPhoto(null);

  const pill = $("status-pill");
  pill.textContent = s.active ? "Live" : s.ended ? "Closed" : "Idle";
  pill.classList.toggle("live", s.active);

  if (live) {
    const key = `${s.auctionId}:${s.item}`;
    if (key !== lastItemKey) {
      lastItemKey = key;
      splitTitle($("item-name"), s.item);
      showPhoto(lotInfo(s.item, s.seller));
      const odo = $("price-num");   // a new lot rolls its price in from zero
      odo.replaceChildren();
      delete odo.dataset.text;
      delete odo.dataset.len;
    }
    const lot = s.auctionId ? `Lot ${String(s.auctionId).padStart(2, "0")}` : "Lot";
    const info = lotInfo(s.item, s.seller);
    $("lot-eyebrow").textContent = [lot, info && info.category, s.seller ? `Consigned by ${s.seller}` : "From the house"]
      .filter(Boolean).join("  ·  ");
    $("lot-detail").textContent = info ? info.detail : "";
    $("lot-estimate").textContent = info ? `Estimate ${compact(info.estimate[0])} – ${compact(info.estimate[1])}` : "";
    $("lot-line").hidden = !info;
    setOdometer(s.highBid);

    const leader = $("leader");
    const mine = s.highBidder === s.nick;
    leader.classList.toggle("mine", mine && !s.ended);
    leader.replaceChildren();
    if (s.ended) {
      $("price-caption").textContent = s.ended.winner ? "Final price" : "Starting price";
      leader.append(s.ended.winner ? `Won by ` : "No bids were placed");
      if (s.ended.winner) leader.append(el("strong", "", s.ended.winner === s.nick ? "you" : s.ended.winner));
    } else if (s.highBidder) {
      $("price-caption").textContent = "Current bid";
      leader.append(avatar(s.highBidder, "sm"), el("strong", "", mine ? "You" : s.highBidder),
                    mine ? " have the highest bid" : " leads");
    } else {
      $("price-caption").textContent = "Starting price";
      leader.append("No bids yet. Be the first.");
    }
    renderVerdict();
  } else {
    $("verdict").hidden = true;
  }

  // While you lead, your bid is "held": shown here, charged when the lot closes.
  const held = s.active && s.highBidder === s.nick ? s.highBid : 0;
  $("balance").textContent = money(s.balance);
  $("held").hidden = !held;
  $("held").textContent = held ? `${money(held)} held` : "";

  const bidding = s.active && s.role === "bidder";
  $("bid-btn").disabled = !bidding;
  $("bid-dock").querySelectorAll(".chip, .step").forEach((b) => { b.disabled = !bidding; });
  $("bid-dock").querySelector('[data-raise="0"]').textContent = s.active ? `Min ${compact(s.minNext)}` : "Min";
  const steps = raises();
  $("bid-dock").querySelectorAll('[data-raise]:not([data-raise="0"])').forEach((chip) => {
    const r = steps[Number(chip.dataset.raise) - 1];
    chip.hidden = !r;
    if (r) chip.textContent = `+${compact(r)}`;
  });
  autofillBid();
  syncBidButton();
  renderPeople();
  setMood();
}

function renderVerdict() {
  const v = $("verdict");
  const e = s.ended;
  if (!e) { v.hidden = true; return; }
  const word = $("verdict-word");
  const line = $("verdict-line");
  line.replaceChildren();
  if (e.winner === s.nick) {
    word.textContent = "You won.";
    line.append(`${e.item} is yours for `, el("strong", "", money(e.amount)), ".");
  } else if (e.winner) {
    word.textContent = "Sold.";
    line.append(`${e.item} to `, el("strong", "", e.winner), " for ", el("strong", "", money(e.amount)), ".");
  } else {
    word.textContent = "Unsold.";
    line.append(`${e.item} closed without a bid.`);
  }
  if (v.hidden) {
    v.hidden = false;
    // Restart the stamp animation each time a lot closes.
    word.style.animation = "none"; void word.offsetWidth; word.style.animation = "";
  }
}

function setMood() {
  let mood = "idle";
  if (s.ended) mood = s.ended.winner === s.nick ? "won" : "sold";
  else if (s.active) {
    const rem = s.deadline ? (s.deadline - performance.now()) / 1000 : 99;
    if (rem <= 5) mood = "urgent";
    else if (s.highBidder === s.nick) mood = "lead";
    else mood = "";
  }
  if (document.body.dataset.mood !== mood) document.body.dataset.mood = mood;
}

function autofillBid() {
  // Keep the bid box at the minimum unless the user typed something higher,
  // and never overwrite a number while it is being typed.
  const input = $("bid-amount");
  if (document.activeElement === input && performance.now() - lastTyped < 2000) return;
  if (wholeNumber(input.value) < s.minNext) input.value = s.active ? grouped(suggestedBid()) : "";
}

/* Mechanical odometer: each digit is a 0-9 strip that rolls to its value,
   the rightmost digits moving first like a counter wheel. */
function setOdometer(n) {
  const node = $("price-num");
  const text = Number(n).toLocaleString("en-US");
  if (node.dataset.text === text) return;
  if (node.dataset.len !== String(text.length)) {
    node.replaceChildren();
    for (const ch of text) {
      if (/\d/.test(ch)) {
        const digit = el("span", "digit");
        const strip = el("span", "strip");
        for (let d = 0; d < 10; d++) strip.append(el("span", "", String(d)));
        digit.append(strip);
        node.append(digit);
      } else {
        node.append(el("span", "sep", ch));
      }
    }
    node.dataset.len = String(text.length);
    void node.offsetWidth;   // let new strips start at 0 so they visibly roll
  }
  node.dataset.text = text;
  node.setAttribute("aria-label", text);
  // Nine digits must still fit beside the clock: the type scales with the digit count.
  $("price").style.setProperty("--chars", String(text.length + 0.7));
  const kids = [...node.children];
  kids.forEach((kid, i) => {
    if (!kid.classList.contains("digit")) return;
    const strip = kid.firstChild;
    strip.style.transitionDelay = `${(kids.length - 1 - i) * 45}ms`;
    strip.style.transform = `translateY(-${Number(text[i]) * 10}%)`;
  });
}

function splitTitle(node, text) {
  // Letters animate one by one, but each word stays unbreakable so lines wrap between words.
  node.replaceChildren();
  node.setAttribute("aria-label", text);
  node.classList.toggle("long", text.length > 20);   // long names step down a size instead of wrapping to three lines
  let i = 0;
  text.split(" ").forEach((word, w) => {
    if (w > 0) { node.append(" "); i += 1; }
    const wrap = el("span", "word");
    wrap.setAttribute("aria-hidden", "true");
    for (const ch of word) {
      const span = el("span", "ch", ch);
      span.style.animationDelay = `${Math.min(i * 28, 700)}ms`;
      wrap.append(span);
      i += 1;
    }
    node.append(wrap);
  });
}

function restart(node, cls) {
  node.classList.remove(cls);
  void node.offsetWidth;
  node.classList.add(cls);
}

function bumpPrice() {
  const p = $("price");
  p.classList.remove("bump");
  void p.offsetWidth;
  p.classList.add("bump");
}

function flashExtended() {
  const x = $("extended");
  x.hidden = false;
  x.style.animation = "none"; void x.offsetWidth; x.style.animation = "";
  clearTimeout(flashExtended.timer);
  flashExtended.timer = setTimeout(() => { x.hidden = true; }, 2400);
}

/* Countdown: drawn every frame from the local clock, re-anchored by each server message. */
function tick() {
  const stage = document.querySelector(".stage");
  if (s.active && s.deadline !== null) {
    const rem = Math.max(0, (s.deadline - performance.now()) / 1000);
    const frac = Math.min(1, rem / s.total);
    $("clock-arc").style.strokeDashoffset = String(RING * (1 - frac));
    $("clock-num").textContent = rem < 10 ? rem.toFixed(1) : String(Math.floor(rem));
    $("clock-unit").textContent = "seconds";
    stage.style.setProperty("--progress", String(frac));
    setMood();
    chant(rem);
  } else if (s.item !== null) {
    $("clock-arc").style.strokeDashoffset = String(RING);
    $("clock-num").textContent = "0";
    $("clock-unit").textContent = "closed";
    stage.style.setProperty("--progress", "0");
  }
  drawTrace();
  requestAnimationFrame(tick);
}
requestAnimationFrame(tick);

function renderQueue() {
  const list = $("queue");
  list.replaceChildren();
  $("queue-count").textContent = String(s.queue.length);
  if (!s.queue.length) {
    list.append(el("li", "empty", "Nothing queued yet."));
    list.firstChild.style.display = "block";
    return;
  }
  s.queue.forEach((it, i) => {
    const li = el("li");
    li.style.animationDelay = `${i * 40}ms`;
    const info = lotInfo(it.item, it.seller);
    const name = el("span", "name", it.item);
    name.append(el("span", "by", [info && info.category, it.seller ? `from ${it.seller}` : "from the house"]
      .filter(Boolean).join(" · ")));
    li.append(el("span", "idx", String(i + 1).padStart(2, "0")), lotThumb(it.item, info), name,
              el("span", "from", compact(it.start_price)));
    list.append(li);
  });
}

let peopleKey = "";
const seenPeople = new Set();   // only newcomers animate in
function renderPeople() {
  const names = [...s.users.keys()].sort((a, b) => a.localeCompare(b));
  const key = names.map((n) => `${n}:${s.users.get(n)}`).join(",") + `|${s.highBidder}|${s.active}`;
  if (key === peopleKey) return;
  peopleKey = key;
  const list = $("people");
  list.replaceChildren();
  $("people-count").textContent = String(names.length);
  for (const n of names) {
    const li = el("li", seenPeople.has(n) ? "" : "new");
    seenPeople.add(n);
    li.append(avatar(n, "sm"), el("span", "who", n));
    if (s.active && n === s.highBidder) li.append(el("span", "tag lead", "Leading"));
    if (s.users.get(n) === "auctioneer") li.append(el("span", "tag", "Auctioneer"));
    if (n === s.nick) li.append(el("span", "tag you", "You"));
    list.append(li);
  }
}

function log(text, tone = "") {
  const li = el("li", tone);
  const time = el("time", "", clock());
  li.append(el("span", "", text), time);
  const feed = $("feed");
  feed.prepend(li);
  while (feed.children.length > 120) feed.lastChild.remove();
}

function toast(text, tone = "") {
  const t = el("div", `toast ${tone}`.trim());
  t.append(el("i"), el("span", "", text));
  $("toasts").append(t);
  setTimeout(() => { t.classList.add("out"); setTimeout(() => t.remove(), 400); }, 3200);
}

function showResults(results) {
  const body = $("results-body");
  body.replaceChildren();
  for (const r of results) {
    const tr = el("tr", r.winner === s.nick || (r.seller === s.nick && r.winner) ? "mine" : "");
    const lotCell = el("td", "lot-cell");
    lotCell.append(lotThumb(r.item, lotInfo(r.item, r.seller)), el("span", "", r.item));
    tr.append(
      lotCell,
      el("td", r.seller ? "" : "muted", r.seller || "The house"),
      el("td", r.winner ? "" : "muted", r.winner || "No bids"),
      el("td", "num", r.winner ? money(r.amount) : "—"),
    );
    body.append(tr);
  }
  const won = results.filter((r) => r.winner === s.nick);
  const sold = results.filter((r) => r.seller === s.nick && r.winner);
  const stats = s.role === "bidder"
    ? [["Lots won", won.length], ["Spent", money(won.reduce((a, r) => a + r.amount, 0))], ["Balance", money(s.balance)]]
    : [["Lots sold", sold.length], ["Earned", money(sold.reduce((a, r) => a + r.amount, 0))], ["Balance", money(s.balance)]];
  const box = $("results-stats");
  box.replaceChildren();
  for (const [label, value] of stats) {
    const d = el("div", "stat");
    d.append(el("span", "", label), el("strong", "", String(value)));
    box.append(d);
  }
  $("results").hidden = false;
  $("results-close").focus();
}

/* A short, restrained burst for a win. Skipped when the user prefers reduced motion. */
function confetti() {
  if (reduceMotion) return;
  const c = $("confetti");
  const ctx = c.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  c.width = innerWidth * dpr;
  c.height = innerHeight * dpr;
  ctx.scale(dpr, dpr);
  const colors = ["#30d158", "#2997ff", "#ffd60a", "#f5f5f7", "#8e7dff"];
  const parts = Array.from({ length: 140 }, () => ({
    x: innerWidth / 2 + (Math.random() - 0.5) * 120,
    y: innerHeight * 0.42,
    vx: (Math.random() - 0.5) * 16,
    vy: -Math.random() * 15 - 5,
    r: Math.random() * 5 + 3,
    rot: Math.random() * Math.PI,
    vr: (Math.random() - 0.5) * 0.3,
    color: colors[Math.floor(Math.random() * colors.length)],
  }));
  const start = performance.now();
  const frame = (now) => {
    const t = now - start;
    ctx.clearRect(0, 0, innerWidth, innerHeight);
    for (const p of parts) {
      p.vy += 0.38; p.vx *= 0.99; p.x += p.vx; p.y += p.vy; p.rot += p.vr;
      ctx.save();
      ctx.globalAlpha = Math.max(0, 1 - t / 2600);
      ctx.translate(p.x, p.y);
      ctx.rotate(p.rot);
      ctx.fillStyle = p.color;
      ctx.fillRect(-p.r / 2, -p.r / 4, p.r, p.r / 2);
      ctx.restore();
    }
    if (t < 2600) requestAnimationFrame(frame);
    else ctx.clearRect(0, 0, innerWidth, innerHeight);
  };
  requestAnimationFrame(frame);
}

/* ------------------------------------------------------------------ network telemetry */
// Your own bid's round trip: browser -> bridge -> TCP -> auction server -> TCP -> bridge -> SSE -> browser.
const sentAt = new Map();
const fmtMs = (ms) => (ms < 10 ? `${ms.toFixed(1)} ms` : `${Math.round(ms)} ms`);

function takeRtt(id) {
  if (!sentAt.has(id)) return null;
  const rtt = performance.now() - sentAt.get(id);
  sentAt.delete(id);
  const box = $("rtt");
  box.hidden = false;
  box.classList.toggle("slow", rtt > 80);
  $("rtt-value").textContent = fmtMs(rtt);
  restart(box, "ping");
  return rtt;
}

/* ------------------------------------------------------------------ price trace */
function resetTrace(lot, start) {
  s.trace = [{ t: performance.now(), amount: start, nick: null, lot }];
  s.lotStart = performance.now();
  s.lotEnd = null;
}
function pushTrace(amount, nick) {
  const last = s.trace[s.trace.length - 1];
  if (last && last.amount === amount && last.nick === nick) return;
  s.trace.push({ t: performance.now(), amount, nick, lot: s.auctionId });
}

let moodColor = "#2997ff", moodSeen = null, traceFont = null;
function drawTrace() {
  const c = $("trace");
  if ($("room").hidden || !c.offsetWidth) return;
  const dpr = window.devicePixelRatio || 1;
  const w = c.offsetWidth, h = c.offsetHeight;
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) {
    c.width = Math.round(w * dpr);
    c.height = Math.round(h * dpr);
  }
  const ctx = c.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  if (s.item === null || !s.trace.length) return;
  ctx.globalAlpha = s.lotEnd ? 0.3 : 1;   // recede behind the verdict once the hammer falls

  if (moodSeen !== document.body.dataset.mood) {
    moodSeen = document.body.dataset.mood;
    moodColor = getComputedStyle(document.body).getPropertyValue("--mood").trim() || "#2997ff";
  }
  traceFont = traceFont || "600 11px " + getComputedStyle(document.body).fontFamily;
  const now = performance.now();
  const t0 = s.lotStart;
  const t1 = s.lotEnd ?? Math.max(s.deadline ?? now, now);
  const tEnd = s.lotEnd ?? now;
  const lo = s.trace[0].amount;
  const hi = Math.max(lo + 10, s.highBid * 1.18);
  const x = (t) => 6 + ((t - t0) / Math.max(1, t1 - t0)) * (w - 12);
  const y = (a) => h - 6 - ((a - lo) / (hi - lo)) * (h - 34);

  // Stepped path: the price holds until the next accepted bid lifts it.
  ctx.beginPath();
  s.trace.forEach((p, i) => {
    if (i === 0) ctx.moveTo(x(p.t), y(p.amount));
    else { ctx.lineTo(x(p.t), y(s.trace[i - 1].amount)); ctx.lineTo(x(p.t), y(p.amount)); }
  });
  const last = s.trace[s.trace.length - 1];
  ctx.lineTo(x(tEnd), y(last.amount));

  const grad = ctx.createLinearGradient(0, 0, w, 0);
  grad.addColorStop(0, "rgba(255,255,255,0)");
  grad.addColorStop(1, moodColor);
  ctx.strokeStyle = grad;
  ctx.lineWidth = 2;
  ctx.lineJoin = "round";
  ctx.shadowColor = moodColor;
  ctx.shadowBlur = 12;
  ctx.stroke();
  ctx.shadowBlur = 0;

  // A node for every accepted bid; only the latest carries a label, so labels never collide.
  ctx.font = traceFont;
  s.trace.forEach((p, i) => {
    if (!p.nick) return;
    const px = x(p.t), py = y(p.amount);
    const isLast = i === s.trace.length - 1;
    ctx.beginPath();
    ctx.arc(px, py, isLast ? 4 : 2.5, 0, Math.PI * 2);
    ctx.fillStyle = isLast ? "#fff" : hexA(moodColor, 0.9);
    ctx.fill();
    if (isLast && !s.lotEnd && !reduceMotion) {
      const pulse = (now % 1400) / 1400;
      ctx.beginPath();
      ctx.arc(px, py, 4 + pulse * 16, 0, Math.PI * 2);
      ctx.strokeStyle = hexA(moodColor, 0.6 * (1 - pulse));
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
    if (isLast) {
      ctx.fillStyle = "rgba(245,245,247,0.85)";
      const label = `${p.nick === s.nick ? "you" : p.nick} · ${money(p.amount)}`;
      const lw = ctx.measureText(label).width;
      ctx.fillText(label, px + 8 + lw > w - 12 ? px - lw - 8 : px + 8, py - 9);
    }
  });
}
function hexA(color, a) {
  const m = /^#([0-9a-f]{6})$/i.exec(color);
  if (!m) return `rgba(41,151,255,${a})`;
  const n = parseInt(m[1], 16);
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
}

/* ------------------------------------------------------------------ the chant and the gavel */
let lastChant = "", lastSecond = null;
function chant(rem) {
  const sec = Math.ceil(rem);
  if (sec !== lastSecond) {
    if (sec <= 5 && sec > 0 && lastSecond !== null) sfx("tick");
    lastSecond = sec;
  }
  const phrase = rem <= 0 ? "" : rem <= 1 ? "Last call…" : rem <= 2 ? "Going twice…" : rem <= 3 ? "Going once…" : "";
  if (phrase !== lastChant) setChant(phrase);
}
function setChant(phrase) {
  lastChant = phrase;
  const c = $("chant");
  c.textContent = phrase;
  if (phrase) restart(c, "say");
}

function gavel(won) {
  restart($("stage"), "strike");
  restart($("shock"), "go");
  sfx("gavel");
  if (won) setTimeout(() => sfx("win"), 260);
  if (navigator.vibrate) navigator.vibrate(won ? [30, 50, 30, 50, 80] : 60);
}

function flash(kind) {
  const v = $("vignette");
  v.className = "vignette";
  void v.offsetWidth;
  v.classList.add(kind);
}

/* ------------------------------------------------------------------ sound */
// Synthesised with Web Audio: no files to download. Only the visible tab plays,
// so several bidders on one laptop do not echo each other.
let audioCtx = null;
let soundOn = true;
try { soundOn = localStorage.getItem("auction.sound") !== "off"; } catch { /* storage blocked */ }

function unlockAudio() {
  if (audioCtx || !window.AudioContext) return;
  try { audioCtx = new AudioContext(); } catch { audioCtx = null; }
}
function tone(freq, at, dur, { type = "sine", gain = 0.08, to = null } = {}) {
  const t = audioCtx.currentTime + at;
  const osc = audioCtx.createOscillator();
  const g = audioCtx.createGain();
  osc.type = type;
  osc.frequency.setValueAtTime(freq, t);
  if (to) osc.frequency.exponentialRampToValueAtTime(to, t + dur);
  g.gain.setValueAtTime(0.0001, t);
  g.gain.exponentialRampToValueAtTime(gain, t + 0.008);
  g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
  osc.connect(g).connect(audioCtx.destination);
  osc.start(t);
  osc.stop(t + dur + 0.02);
}
function thud(at) {
  // A short burst of filtered noise: the wood of the sounding block.
  const t = audioCtx.currentTime + at;
  const len = Math.floor(audioCtx.sampleRate * 0.12);
  const buf = audioCtx.createBuffer(1, len, audioCtx.sampleRate);
  const data = buf.getChannelData(0);
  for (let i = 0; i < len; i++) data[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / len, 3);
  const src = audioCtx.createBufferSource();
  const filter = audioCtx.createBiquadFilter();
  const g = audioCtx.createGain();
  src.buffer = buf;
  filter.type = "lowpass";
  filter.frequency.value = 900;
  g.gain.value = 0.5;
  src.connect(filter).connect(g).connect(audioCtx.destination);
  src.start(t);
}
function sfx(name) {
  if (!soundOn || !audioCtx || document.hidden) return;
  if (audioCtx.state === "suspended") audioCtx.resume();
  switch (name) {
    case "tick": tone(1760, 0, 0.05, { type: "triangle", gain: 0.035 }); break;
    case "bid": tone(740, 0, 0.12, { gain: 0.05 }); break;
    case "lead": tone(660, 0, 0.12, { gain: 0.06 }); tone(990, 0.09, 0.22, { gain: 0.06 }); break;
    case "outbid": tone(520, 0, 0.14, { type: "triangle", gain: 0.07 }); tone(370, 0.12, 0.26, { type: "triangle", gain: 0.07 }); break;
    case "reject": tone(220, 0, 0.14, { type: "square", gain: 0.025 }); break;
    case "open": tone(523, 0, 0.3, { gain: 0.04 }); tone(784, 0.08, 0.4, { gain: 0.04 }); break;
    case "gavel": tone(140, 0, 0.35, { gain: 0.22, to: 48 }); thud(0); tone(140, 0.16, 0.25, { gain: 0.08, to: 50 }); thud(0.16); break;
    case "win": [523, 659, 784, 1047].forEach((f, i) => tone(f, i * 0.09, 0.5, { gain: 0.05 })); break;
  }
}
function setSound(on, quiet = false) {
  soundOn = on;
  const b = $("sound-btn");
  b.setAttribute("aria-pressed", String(on));
  b.setAttribute("aria-label", on ? "Sound on" : "Sound off");
  try { localStorage.setItem("auction.sound", on ? "on" : "off"); } catch { /* storage blocked */ }
  if (on && !quiet) { unlockAudio(); sfx("bid"); }
}
$("sound-btn").addEventListener("click", () => setSound(!soundOn));
form.addEventListener("submit", unlockAudio);   // the join click is the gesture browsers require

/* ------------------------------------------------------------------ pointer + keyboard */
const typing = (target) => target.closest && target.closest("input, textarea, select, [contenteditable]");
$("stage").addEventListener("pointermove", (e) => {
  const r = e.currentTarget.getBoundingClientRect();
  e.currentTarget.style.setProperty("--mx", `${e.clientX - r.left}px`);
  e.currentTarget.style.setProperty("--my", `${e.clientY - r.top}px`);
});
$("connect").addEventListener("pointermove", (e) => {
  const spot = $("connect").querySelector(".spot-page");
  spot.style.setProperty("--mx", `${e.clientX}px`);
  spot.style.setProperty("--my", `${e.clientY}px`);
});
document.addEventListener("keydown", (e) => {
  if ($("room").hidden || e.ctrlKey || e.metaKey || e.altKey || typing(e.target)) return;
  if (e.key === " " && s.role === "bidder" && s.active && !e.target.closest("button")) {
    // Space raises your paddle: bid the minimum, the way a room bidder would.
    e.preventDefault();
    restart($("bid-btn"), "paddle");
    setBid(s.minNext);
    placeBid();
  } else if (e.key === "m" || e.key === "M") {
    setSound(!soundOn);
  }
});

/* ------------------------------------------------------------------ lot photography */
// Two stacked <img> layers: the new photo loads into the hidden one, then the
// two crossfade, so a lot change never flashes an empty stage.
let photoFront = 0, photoSlug = null;
function showPhoto(info) {
  const box = $("photo");
  const imgs = box.querySelectorAll(".photo-img");
  const credit = $("photo-credit");
  const photo = info && info.photo;
  if (!photo) {
    photoSlug = null;
    imgs.forEach((img) => img.classList.remove("on"));
    box.classList.remove("has-photo");
    credit.hidden = true;
    return;
  }
  if (photo.slug === photoSlug) return;
  photoSlug = photo.slug;
  const next = imgs[1 - photoFront];
  const prev = imgs[photoFront];
  next.style.objectPosition = photo.focus || "50% 50%";
  next.onload = () => {
    if (photoSlug !== photo.slug) return;
    restart(next, "on");          // restarts the slow drift too
    prev.classList.remove("on");
    photoFront = 1 - photoFront;
  };
  next.src = photoUrl(photo);
  if (next.complete && next.naturalWidth) next.onload();
  box.classList.add("has-photo");
  credit.href = photo.page;
  credit.textContent = `Photo · ${photo.author} · ${photo.license}`;
  credit.hidden = false;
}

function lotThumb(name, info) {
  const wrap = el("span", "thumb");
  if (info && info.photo) {
    const img = document.createElement("img");
    img.src = photoUrl(info.photo, true);
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    wrap.append(img);
  } else {
    wrap.classList.add("thumb-letter");
    wrap.textContent = name.trim().slice(0, 1);
    wrap.style.setProperty("--hue", hue(name));
  }
  return wrap;
}

// Warm the cache so every lot's photo is ready the moment its lot opens.
function preloadPhotos() {
  if (typeof CATALOG === "undefined") return;
  for (const info of Object.values(CATALOG)) {
    if (!info.photo) continue;
    const img = new Image();
    img.decoding = "async";
    img.src = photoUrl(info.photo);
  }
}

// The connect screen's backdrop: the cars of tonight's sale, slowly cycling.
function startShowroom() {
  if (typeof CATALOG === "undefined") return;
  const cars = Object.values(CATALOG).filter((i) => i.photo && /Automobile|Hypercar/.test(i.category));
  if (!cars.length) return;
  const imgs = $("showroom").querySelectorAll("img");
  let n = 0, front = 0;
  const show = () => {
    if ($("connect").hidden) return;
    const car = cars[n % cars.length];
    const img = imgs[1 - front];
    img.style.objectPosition = car.photo.focus;
    img.onload = () => { restart(img, "on"); imgs[front].classList.remove("on"); front = 1 - front; };
    img.src = photoUrl(car.photo);
    n += 1;
  };
  show();
  if (!reduceMotion) setInterval(show, 7000);
}

/* ------------------------------------------------------------------ connect-screen ticker */
function buildTicker() {
  const track = $("ticker");
  if (typeof CATALOG === "undefined") { track.closest(".ticker").hidden = true; return; }
  const entries = Object.entries(CATALOG);
  // Two copies side by side so the loop never shows a seam.
  for (let copy = 0; copy < 2; copy++) {
    for (const [name, info] of entries) {
      const li = el("li");
      if (copy) li.setAttribute("aria-hidden", "true");
      li.append(lotThumb(name, info), el("span", "t-cat", info.category), el("strong", "", name),
                el("span", "t-est", `${compact(info.estimate[0])}–${compact(info.estimate[1])}`));
      track.append(li);
    }
  }
}

/* ------------------------------------------------------------------ boot */
(async function boot() {
  document.body.dataset.mood = "idle";
  setRole("bidder");
  try {
    const cfg = await (await fetch("/api/config")).json();
    $("host").value = cfg.host || "127.0.0.1";
    $("port").value = String(cfg.port || 5000);
    $("nick").value = cfg.nick || "";
    setRole(cfg.role === "auctioneer" ? "auctioneer" : "bidder");
  } catch {
    $("host").value = "127.0.0.1";
    $("port").value = "5000";
  }
  updateServerSummary();
  buildTicker();
  startShowroom();
  preloadPhotos();
  renderQueue();
  setSound(soundOn, true);
  $("nick").focus();
})();
