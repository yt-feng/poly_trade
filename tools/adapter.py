"""Offline OutcomeTick reader. Input files from outcometick (outcometick.com),
CC BY 4.0. Normalize milliseconds to microseconds, retain both source clocks,
extract the top of the Up book and generate every UTC slot including gaps.
https://github.com/outcometick/polymarket-data-samples/blob/main/DATA_GUIDE.md
"""
import csv
import gzip
import json
import math
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from itertools import groupby
from pathlib import Path

U = 1_000_000
DAY = 86400 * U
SLOT = 300 * U
AUDIT = {}


def _files(root, day):
    base = Path(root) / "polymarket-data-samples" / "data"
    paths = {kind: base / "polymarket" / "daily" / kind / "BTC-5m" /
             f"BTC-5m-{kind}-{day}.jsonl.gz"
             for kind in ("book", "markets", "last_trade_price")}
    for feed, folder, prefix in (("spot", "chainlink", "BTCUSD"),
                                 ("twap", "chainlink-twap-60s", "BTCUSD-twap60s")):
        paths[feed] = base / folder / "daily" / "prices" / "BTCUSD" / f"{prefix}-prices-{day}.csv.gz"
    return paths


def _items(path):
    with gzip.open(path, "rb") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def _cast(value, kind):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return kind()
    return value if isinstance(value, kind) else kind()


def _true(x):
    return x is True or str(x).lower() in ("true","1")


def _pos(x):
    try:
        v = float(x)
        if math.isfinite(v) and v > 0:
            return v
    except (TypeError, ValueError, OverflowError):
        pass
    return 0.0


def _millis(x):
    try:
        return int(x)*1000
    except (TypeError, ValueError, OverflowError):
        return 0


def _stamp(x):
    if not x:
        return 0
    try:
        ts = float(x)
        if not math.isfinite(ts) or ts <= 0:
            return 0
        return round(ts*(U if ts < 1e11 else 1000 if ts < 1e14 else 1 if ts < 1e17 else .001))
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        dt = datetime.fromisoformat(str(x).strip().replace("Z","+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return round(dt.timestamp()*U)
    except (ValueError, OverflowError, OSError):
        return 0


def _result(row, raw, end, release):
    if not _true(row.get("resolved")):
        return None, None
    values = _cast(row.get("outcome_prices"), list)
    try:
        label = {(1.,0.):"up", (0.,1.):"down"}.get(tuple(map(float,values)))
    except (TypeError, ValueError, OverflowError):
        label = None
    if label is None:
        return None, None
    # The archive contains final metadata, not a time of receipt of cash.
    # Treat final updates as an additional conservative delay only after entry.
    clocks = [_stamp(src.get(k)) for src in (row, raw)
              for k in ("resolved_received_at", "resolved_at", "resolvedAt", "updatedAt",
                        "updated_at", "closedTime", "resolved_ms", "resolved_recv_ms")]
    return label, max(end+int(release*U), *clocks)


def _markets(path, begin, p, stats):
    result, times = {}, {}
    for row in _items(path):
        stats["metadata_rows"] += 1
        start = int(row["start_sec"])*U
        if not begin <= start < begin+DAY:
            stats["outside_day"] += 1
            continue
        end = int(row["end_sec"])*U
        slug = row["slug"]
        if end-start != SLOT or start % SLOT or slug != "btc-updown-5m-"+str(start//U):
            raise ValueError("invalid_slot_identity")
        raw = _cast(row.get("raw"),dict)
        cfg = _cast(raw.get("cryptoMarketConfig"),dict)
        tokens = tuple(map(str, _cast(row.get("token_ids"), list)))
        if len(tokens)!=2 or not all(tokens) or tokens[0]==tokens[1]:
            raise ValueError("invalid_outcome_ids")
        if not (_true(cfg.get("twapEnabled")) and _pos(cfg.get("twapLookbackSeconds")) == p["span"]):
            stats["unverified_feed_rule"] += 1
            continue
        label, ready = _result(row,raw,end,p["release"])
        values = (start,end,tokens,label,ready)
        if slug in result and result[slug] != values:
            raise ValueError("conflicting_market_metadata")
        result[slug] = values
        times[start] = slug
    stats["identified_slots"] = len(result)
    stats["unidentified_slots"] = DAY//SLOT-len(result)
    stats["later_metadata_clock"] = sum(int(v[4] is not None and v[4] > v[1]+p["release"]*U)
                                        for v in result.values())
    if stats["metadata_rows"] and not result:
        raise ValueError("no_confirmed_market_rules")
    return result, times


def _feed(path, tail, stats, name):
    rows = list(tail)
    with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not {"feed_ts_ms","recv_ms","value"}.issubset(reader.fieldnames or ()):
            raise ValueError("invalid_feed_header")
        for r in reader:
            received, event = _millis(r["recv_ms"]), _millis(r["feed_ts_ms"])
            price = _pos(r.get("full_accuracy_value")) / 1e18 or _pos(r["value"])
            if received <= 0 or event <= 0 or not price:
                stats[name+"_invalid"] += 1
                continue
            rows.append((received,event,price))
            stats[name+"_rows"] += 1
    # Do not deduplicate corrections by event time. At a decision only reports
    # received up to that instant may override an earlier transmission.
    rows.sort(key=lambda x:x[:2])
    return rows


def _slice(rows, start, end):
    return rows[bisect_left(rows,(start-5*U,)):bisect_right(rows,(end,math.inf))]


def _level(levels, choose):
    if not isinstance(levels,list) or not levels:
        return 0., 0.
    levels_by_price = {}
    for level in levels:
        px, qty = _pos(level.get("price")), _pos(level.get("size"))
        if not 0 < px < 1 or px in levels_by_price:
            return 0., 0.
        if qty:
            levels_by_price[px] = qty
    if not levels_by_price:
        return 0.,0.
    price = choose(levels_by_price)
    return price, levels_by_price[price]


def _books(path, markets, stats):
    by_slot = defaultdict(dict)
    for msg in _items(path):
        stats["book_source_rows"] += 1
        m = markets.get(msg.get("slug"))
        if not m:
            continue
        st, en, ids, _, _ = m
        rec = _millis(msg.get("recv_ms"))
        if not en-70*U <= rec < en:
            continue
        payload = _cast(msg.get("payload"),dict)
        token = str(msg.get("asset_id") or payload.get("asset_id"))
        if token != ids[0]:
            continue
        src = _millis(msg.get("event_ts_ms"))
        bid, bq = _level(payload.get("bids"),max)
        ask, aq = _level(payload.get("asks"),min)
        if not src or not 0 < bid < ask < 1 or msg.get("event_type","book") != "book" or (
                payload.get("asset_id") is not None and str(payload["asset_id"]) != token):
            bid,ask,bq,aq = 0.,0.,0.,0.
            stats["invalid_up_books"] += 1
        frame = (rec, src, bid, ask, bq, aq)
        if rec in by_slot[st] and by_slot[st][rec] != frame:
            # Keep a barrier at ambiguous receive times, never advance to a favorable quote.
            frame = (rec,0,0.,0.,0.,0.)
            stats["conflicting_up_books"] += 1
        by_slot[st][rec] = frame
    stats["slots_with_up_books"] = len(by_slot)
    return by_slot


def _calendar(p):
    last = None
    for day in p["days"]:
        begin = (date.fromisoformat(day)-date(1970,1,1)).days*DAY
        if last is not None and begin <= last:
            raise ValueError("non_increasing_partitions")
        yield day, begin, last is not None and begin == last+DAY
        last = begin


def days(root,p):
    """Yield (start_us, end_us, winner, assumed_release_us, books, spot, twap).

    A missing slot has no quote or label. Resolved slots use the later of
    the modeled release and the available final metadata clocks. The fourth
    element is a scenario, never evidence of an order or of reusable cash.
    """
    AUDIT.clear()
    tails = {"spot": [], "twap": []}
    for day, begin, contiguous in _calendar(p):
        stats = AUDIT[day] = Counter()
        paths = _files(root,day)
        markets, slots = _markets(paths["markets"],begin,p,stats)
        feeds = {}
        for name in ("spot","twap"):
            rows = _feed(paths[name], tails[name] if contiguous else [], stats, name)
            feeds[name] = rows
            tails[name] = rows[bisect_left(rows,(begin+DAY-5*U,)):]
        books = _books(paths["book"],markets,stats)
        for start in range(begin,begin+DAY,SLOT):
            end = start+SLOT
            m = markets.get(slots.get(start))
            label, ready = m[3:] if m else (None,None)
            frames = sorted(books[start].values()) if start in books else []
            yield (start, end, label, ready, frames, _slice(feeds["spot"],start,end),
                   _slice(feeds["twap"],start,end))


def trade_index(root,p):
    """Index broadcast taker buys by market and outcome for post-hoc corroboration."""
    idx = defaultdict(list)
    for day, begin, _ in _calendar(p):
        paths = _files(root,day)
        markets, _ = _markets(paths["markets"],begin,p,Counter())
        stats = AUDIT.setdefault(day,Counter())
        for msg in _items(paths["last_trade_price"]):
            stats["trade_source_rows"] += 1
            m = markets.get(msg.get("slug"))
            if not m:
                continue
            st,en,ids,_,_ = m
            rec = _millis(msg.get("recv_ms"))
            if not en-70*U <= rec < en:
                continue
            payload = _cast(msg.get("payload"),dict)
            if str(payload.get("side")).upper() != "BUY":
                continue
            token = str(msg.get("asset_id") or payload.get("asset_id"))
            if token not in ids or (payload.get("asset_id") is not None and str(payload["asset_id"]) != token):
                continue
            clock = _millis(msg.get("event_ts_ms") or payload.get("timestamp"))
            px, qty = _pos(payload.get("price")), _pos(payload.get("size"))
            if 0 < clock <= rec and 0 < px < 1 and qty:
                idx[st,("up" if token==ids[0] else "down")].append((rec,clock,px,qty))
                stats["indexed_buys"] += 1
    for fills in idx.values():
        fills.sort()
    return idx
