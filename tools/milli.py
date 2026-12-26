"""Cloud-only Millibook BTC 5m L2 reader (CC BY 4.0).

https://huggingface.co/datasets/millibook/polymarket-btc-5m-l2-3d
Pinned input paths and hashes are checked by the enclosing job. No downloads.
The public extract has a shared receive clock for spot and TWAP, and an
official resolution timestamp, not a wallet redemption receipt.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date
from math import isfinite
from pathlib import Path

import duckdb

U = 1_000_000
NS = 1_000_000_000
DATES = ("2026-12-21", "2026-12-22", "2026-12-23")
MARKETS = """
    SELECT open_ts_ms * 1000, close_ts_ms * 1000, settlement_outcome,
           resolved_ts_ms * 1000, market_id, token_up_id, token_down_id
    FROM read_parquet(?) ORDER BY open_ts_ms
"""
ORACLE = """
    SELECT (recv_ts_ns + 999) // 1000, ts_s * 1000000,
           spot_or_oracle_price, twap_60s
    FROM read_parquet(?)
    WHERE recv_ts_ns > 0 AND ts_s > 0 AND NOT coalesce(is_carried_forward, false)
    ORDER BY recv_ts_ns, ts_s
"""
BARS = """
    SELECT token_id, greatest((ts_s + 1) * 1000000, (recv_ts_ns + 999) // 1000),
           exchange_ts_ms * 1000, best_bid, best_ask, bid_sz_1, ask_sz_1
    FROM read_parquet(?)
    WHERE ts_s % 300 >= 229 AND recv_ts_ns > 0
    ORDER BY recv_ts_ns, ts_s
"""
# Read only reset/anchor information outside the decision horizon. An ordinary
# SNAPSHOT with both sides populated re-anchors after reset, even when not
# marked is_checkpoint. Keys survive midnight for the next day's first round.
ANCHORS = """
    SELECT token_id, recv_ts_ns, file_row_number, epoch, seq, gap_reset,
           event_type = 'SNAPSHOT' AND len(bid_prices) > 0 AND len(ask_prices) > 0
    FROM read_parquet(?, file_row_number=true)
    WHERE (event_type = 'SNAPSHOT' OR gap_reset) AND recv_ts_ns > 0
    ORDER BY recv_ts_ns, file_row_number
"""
# Each bucket [s, s+1) contributes (a) its last observation, (b) the last
# exactly at s, (c) the first at/after s whose exchange clock reached s,
# (d) the inclusive right endpoint of the previous bucket's one-second wait.
# Also retain first arrivals in each half of a one-second wait offset by 500ms.
# Preserve invalid first observations instead of looking ahead for more depth.
# file_row_number < 1e9 in every partition, so k is an exact integer tiebreaker.
DELTAS = """
    WITH projected AS (
        SELECT token_id, recv_ts_ns // 1000000000 AS sec,
               recv_ts_ns % 1000000000 AS ns_in_sec,
               ns_in_sec * 1000000000 + file_row_number AS k,
               coalesce(exchange_ts_ms, 0) AS x,
               struct_pack(r := recv_ts_ns, i := file_row_number, e := epoch,
                           n := seq, x := x, b := best_bid, a := best_ask,
                           bq := bid_sz_1, aq := ask_sz_1) AS val
        FROM read_parquet(?, file_row_number=true)
        WHERE recv_ts_ns > 0 AND (recv_ts_ns // 1000000000) % 300 >= 230
    )
    SELECT token_id, sec, arg_max(val, k),
           arg_max(val, k) FILTER (WHERE ns_in_sec = 0),
           arg_min(val, k) FILTER (WHERE x >= sec * 1000 OR x <= 0),
           arg_min(val, k) FILTER (WHERE ns_in_sec = 0
                                     AND (x >= (sec - 1) * 1000 OR x <= 0))
           ,arg_min(val,k) FILTER (WHERE ns_in_sec>=500000000 AND (x>=sec*1000+500 OR x<=0))
           ,arg_min(val,k) FILTER (WHERE ns_in_sec<=500000000 AND (x>=sec*1000-500 OR x<=0))
    FROM projected
    GROUP BY token_id, sec
"""


def _rows(cursor):
    while batch := cursor.fetchmany(2048):
        yield from batch


def _book(r, x, bid, ask, bq, aq, valid=True):
    if (not valid or not x or x > r or
            not all(z is not None and isfinite(z) for z in (bid, ask, bq, aq)) or
            not 0 < bid < ask < 1 or min(bq, aq) <= 0):
        return r, x or 0, 0., 0., 0., 0.
    return r, x, bid, ask, bq, aq


def _bars(db, path):
    result = defaultdict(list)
    for token, *values in _rows(db.execute(BARS, [path])):
        result[token].append(_book(*values))
    for rows in result.values():
        rows.sort(key=lambda b: b[0])
    return result


def _deltas(db, path, anchors, day_no):
    for token, ns, idx, epoch, seq, reset, complete in _rows(db.execute(ANCHORS, [path])):
        if reset or complete:
            anchors[token].append(((ns, day_no, idx), bool(complete), epoch, seq))
    selected = defaultdict(dict)
    for token, _, *values in _rows(db.execute(DELTAS, [path])):
        for v in values:
            if v is not None:
                selected[token][(v["r"], day_no, v["i"])] = v
    result = defaultdict(list)
    for token, by_time in selected.items():
        changes = sorted(anchors.get(token, []))
        pos = 0
        live, epoch, last_seq = False, None, None
        for key, v in sorted(by_time.items()):
            while pos < len(changes) and changes[pos][0] <= key:
                _, live, epoch, last_seq = changes[pos]
                pos += 1
            # BBO events can have no sequence. For selected native messages
            # reject a regression or unexpected epoch until another snapshot.
            # This uses the vendor's precomputed top level, not a claim to have
            # audited every intervening sequence number in the raw depth feed.
            if v["n"] is not None:
                if ((v["e"] is not None and epoch is not None and v["e"] != epoch)
                        or (last_seq is not None and v["n"] < last_seq)):
                    live = False
                if v["e"] is not None:
                    epoch = v["e"]
                last_seq = v["n"]
            r, x = (v["r"] + 999) // 1000, v["x"] * 1000
            result[token].append(_book(r, x, v["b"], v["a"], v["bq"], v["aq"],
                                       live and x * 1000 <= v["r"]))
    return result


def _slice(rows, lo, hi):
    return rows[bisect_left(rows, (lo,)):bisect_left(rows, (hi,))]


def _read(root, p, mode):
    if p.get("first", 55) + p.get("quote_age", 1) >= 70:
        raise ValueError("Decision horizon exceeds the 70-second projection")
    if any(int(p[k]) != p[k] for k in ("lag", "slow")) or p.get("wait", 1) > 1:
        raise ValueError("Only whole-second targets and at most a one-second wait")
    base = Path(root) / "data"
    db = duckdb.connect(":memory:", config={"threads": 2, "memory_limit": "3GB",
                                           "preserve_insertion_order": False})
    anchors = defaultdict(list)
    feeds = [[], []]
    try:
        for day_no, day in enumerate(DATES):
            midnight = (date.fromisoformat(day) - date(1970, 1, 1)).days * 86400 * U
            def path(table):
                return str(base / table / (day + ".parquet"))
            markets = db.execute(MARKETS, [path("markets")]).fetchall()
            assert len(markets) == 288
            tokens = {t for m in markets for t in m[-2:]}
            assert None not in tokens and len(tokens) == 576
            for r, obs, spot, twap in _rows(db.execute(ORACLE, [path("oracle_prices")])):
                for records, value in zip(feeds, (spot, twap)):
                    if value is not None and value > 0 and isfinite(value):
                        records.append((r, obs, value))
            for records in feeds:
                records.sort()
            if mode == "bars":
                books = _bars(db, path("book_snapshots_1s"))
            else:
                books = _deltas(db, path("book_deltas"), anchors, day_no)
            for i, (st, en, label, resolved, _, yes, no) in enumerate(markets):
                assert st == midnight + i * 300 * U and en == st + 300 * U
                y, n = (_slice(books.get(token, []), en - 70 * U, en)
                        for token in (yes, no))
                a, m = (_slice(rows, st - 5 * U, en) for rows in feeds)
                yield st, en, {1: "up", 0: "down"}.get(label), resolved, y, a, m, n
            for t in tokens:
                anchors.pop(t, None)
            feeds = [rows[bisect_left(rows, (midnight + 86395 * U,)):] for rows in feeds]
            del books
    finally:
        db.close()


def days(root, p):
    """8 fields: start, end, outcome, resolved, YES, spot, TWAP60, NO."""
    yield from _read(root, p, "deltas")


def bars(root, p):
    """Same shape, separate end-of-second baseline; never available before s+1."""
    yield from _read(root, p, "bars")

def index_prints(root):
    db=duckdb.connect(":memory:",config={"threads":2,"memory_limit":"2GB"})
    idx=defaultdict(list)
    try:
        for day in DATES:
            q="""SELECT open_ts_ms*1000, (t.recv_ts_ns+999)//1000, t.exchange_ts_ms*1000,
                t.token_id=m.token_up_id, t.price,t.size
                FROM read_parquet(?) t JOIN read_parquet(?) m USING(market_id)
                WHERE t.token_id IN (m.token_up_id,m.token_down_id)
                AND UPPER(t.taker_side)='BUY' AND t.exchange_ts_ms >= m.close_ts_ms-70000
                AND t.exchange_ts_ms<m.close_ts_ms AND t.recv_ts_ns>=t.exchange_ts_ms*1000000
                ORDER BY 1,2"""
            for st,r,x,up,px,vol in _rows(db.execute(q,[str(Path(root)/'data'/k/(day+'.parquet')) for k in ('trades','markets')])):
                if px and vol and vol>0:
                    idx[(st,'up' if up else 'down')].append((r,x,px,vol))
        return idx
    finally:db.close()
