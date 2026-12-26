"""Read local PMData files one UTC partition at a time with DuckDB 1.4.3.

Source and schema: PMData / mileswangs, CC BY 4.0
https://huggingface.co/datasets/mileswangs/polymarket-btc-updown-5m-orderbook-tick-data/tree/acb8cecf4234677823ddd8ee1275de1db48aa995
The market book is quoted in YES units. Only full snapshot messages are used.
"""
from bisect import bisect_left, bisect_right
from datetime import date
from itertools import groupby
from math import isfinite
from pathlib import Path

import duckdb


SECOND = 1_000_000
DAY = 86_400 * SECOND

MARKETS = """
    SELECT epoch_us(start_time), epoch_us(end_time), winning_outcome,
           epoch_us(resolved_received_at)
    FROM read_parquet(?, hive_partitioning=false)
    WHERE epoch_us(start_time) >= ? AND epoch_us(start_time) < ?
    ORDER BY start_time
"""

REPORTS = """
    SELECT epoch_us("receiveMicrosecondTimestamp") AS received,
           epoch_us("observationsTimestamp") AS observed,
           try_cast(price AS DOUBLE) / 1e18 AS usd
    FROM read_parquet(?, hive_partitioning=false)
    WHERE "receiveMicrosecondTimestamp" IS NOT NULL
      AND "observationsTimestamp" IS NOT NULL
    ORDER BY received, observed, usd
"""

SNAPSHOTS = """
    SELECT epoch_us(m.start_time) AS started, epoch_us(b.local_timestamp) AS received,
           epoch_us(b."timestamp") AS published,
           b.bid_prices[1], b.ask_prices[1], b.bid_sizes[1], b.ask_sizes[1],
           len(b.bid_prices) = len(b.bid_sizes) AND len(b.ask_prices) = len(b.ask_sizes)
    FROM read_parquet(?, hive_partitioning=false) AS b
    INNER JOIN read_parquet(?, hive_partitioning=false) AS m USING (market_slug)
    WHERE b.event_type = 'book'
      AND epoch_us(m.start_time) >= ? AND epoch_us(m.start_time) < ?
      AND epoch_us(b.local_timestamp) >= epoch_us(m.end_time) - 70000000
      AND epoch_us(b.local_timestamp) < epoch_us(m.end_time)
    ORDER BY started, received
"""


def _stream(cursor):
    while batch := cursor.fetchmany(4096):
        yield from batch


def _reports(db, path, previous):
    # The source's unzoned timestamps refer to UTC. Keep the receive clock
    # independent of the Chainlink observation clock, including late arrivals.
    rows = list(previous)
    for rec, obs, price in _stream(db.execute(REPORTS, [str(path)])):
        if price is not None and isfinite(price) and price > 0:
            rows.append((rec, obs, price))
    rows.sort()
    return [row for row, _ in groupby(rows)]


def _frame(received, simultaneous):
    first = next(simultaneous)
    _, _, published, bid, ask, bid_size, ask_size, aligned = first
    # Identical copies at the same receive time are one observation. Keep a
    # zero-depth marker for a conflict or bad snapshot so execution cannot
    # silently skip to a later book. Timestamps are not rounded to seconds.
    if any(other != first for other in simultaneous):
        return received, 0, 0.0, 0.0, 0.0, 0.0
    if (not published or not aligned
            or not all(x is not None and isfinite(x) for x in first[3:7])
            or not 0 < bid < ask < 1 or min(bid_size, ask_size) <= 0):
        return received, published or 0, 0.0, 0.0, 0.0, 0.0
    return received, published, bid, ask, bid_size, ask_size


def _window(rows, start, end):
    lo = bisect_left(rows, (start - 5 * SECOND,))
    hi = bisect_right(rows, (end, float("inf")))
    return rows[lo:hi]


def days(root, p):
    """Yield (start_us, end_us, label, resolved_us, books, spots, twaps).

    Book rows are (receive_us, exchange_us, bid, ask, bid_size, ask_size).
    Feed rows are (receive_us, observation_us, USD). The caller applies its
    own as-of cutoff on both clocks. Missing resolution never removes a market.
    """
    root = Path(root)
    markets = str(root / "markets.parquet")
    feeds = ("chainlink_streams", "chainlink_streams_twap60s")
    tail = {source: [] for source in feeds}
    previous_end = None
    labels = {"yes": "up", "no": "down", None: None}
    db = duckdb.connect(":memory:", config={"threads": 1, "memory_limit": "2GB",
                                           "preserve_insertion_order": False})
    try:
        for day in p["days"]:
            begin = (date.fromisoformat(day) - date(1970, 1, 1)).days * DAY
            end = begin + DAY
            if previous_end is not None and begin < previous_end:
                raise ValueError("Partitions must be in increasing UTC order")
            partition = "date=" + day
            windows = db.execute(MARKETS, [markets, begin, end]).fetchall()
            if not windows:
                raise ValueError("No markets for partition")
            reports = {}
            for source in feeds:
                path = root / source / partition / "BTCUSD.parquet"
                carry = tail[source] if previous_end == begin else []
                rows = _reports(db, path, carry)
                reports[source] = rows
                tail[source] = rows[bisect_left(rows, (end - 5 * SECOND,)):]
            previous_end = end

            l2 = str(root / "l2" / partition / "part-0.parquet")
            cursor = db.execute(SNAPSHOTS, [l2, markets, begin, end])
            groups = groupby(_stream(cursor), key=lambda row: row[0])
            current = next(groups, None)
            for start_us, end_us, outcome, resolved_us in windows:
                books = []
                if current is not None and current[0] == start_us:
                    books = [_frame(t, events) for t, events in
                             groupby(current[1], key=lambda row: row[1])]
                    current = next(groups, None)
                label = labels[outcome.lower() if outcome is not None else None]
                yield (start_us, end_us, label, resolved_us, books,
                       _window(reports[feeds[0]], start_us, end_us),
                       _window(reports[feeds[1]], start_us, end_us))
            if current is not None:
                raise ValueError("Unmatched market snapshots")
    finally:
        db.close()


def trade_index(root,p):
    # Used only for corroboration after every decision and transfer is fixed.
    from collections import defaultdict
    by_leg=defaultdict(list)
    db=duckdb.connect(":memory:",config={"threads":1,"memory_limit":"2GB"})
    try:
        for day in p['days']:
            path=Path(root)/'trades'/('date='+day)/'part-0.parquet'
            cursor=db.execute("""
                SELECT epoch_us(m.start_time), epoch_us(t.local_timestamp),
                       epoch_us(t."timestamp"), lower(t.outcome), t.price, t.size
                FROM read_parquet(?,hive_partitioning=false) t
                JOIN read_parquet(?,hive_partitioning=false) m USING (market_slug)
                WHERE upper(t.side)='BUY' AND t.local_timestamp < m.end_time::TIMESTAMP
                  AND epoch_us(t.local_timestamp) >= epoch_us(m.end_time)-70000000
                ORDER BY 1,2,3""",[str(path),str(Path(root)/'markets.parquet')])
            for start,r,clock,s,px,q in _stream(cursor):
                if s in ('yes','no') and px and q and clock and q>0 and clock<=r:
                    by_leg[start,'up' if s=='yes' else 'down'].append((r,clock,px,q))
        return by_leg
    finally:
        db.close()
