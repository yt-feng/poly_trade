"""Offline, event-time quote diagnostics. No network, trading or output calls."""
from collections import Counter
from math import floor, isfinite
from itertools import groupby
import json

S = 10**6
SIDES = ("up", "down")
CODES = {
    "-": "no_book", "=": "tie", "p": "outside_band", "s": "not_stable",
    "b": "weak_bid", "n": "no_pair_margin", "t": "too_late",
    "l": "cash_locked", "u": "unresolved_previous", "c": "budget",
    "d": "decision_depth", "q": "arrival_missing", "a": "arrival_limit",
    "v": "arrival_depth", "m": "arrival_minimum", "i": "invalid_cap",
    "U": "up_filled", "D": "down_filled", "B": "both_filled",
    "?": "entered_unresolved", "w": "no_window_signal"
}
COLS = ["index", "decision_ms", "up_fill_ms", "down_fill_ms", "release_ms",
        "legs", "units_each", "up_price", "down_price", "fee", "debit",
        "payout", "before", "after", "pnl"]


def _fixed(v):
    return int(round(v*S))


def _usd(v):
    return None if v is None else v / S


def _fee(q, price, rate, step):
    # Round each leg's whole charge, never its unit charge.
    numerator = q * rate * price * (S - price)
    denominator = S * S * step
    return ((numerator + denominator // 2) // denominator) * step


def _params(p):
    d = dict(p)
    for name in ("price_low", "price_high", "fee_rate", "old_fee_rate", "cap_add",
                 "slip", "initial_cash", "min_usd", "stress_usd", "cash_fraction",
                 "pair_fraction", "depth_fraction", "support_ratio"):
        d[name] = _fixed(p[name])
    d["fee_step"] = 10 ** (6 - p["fee_places"])
    if not (0 <= p["fee_places"] <= 6 and 0 < d["step_ms"] and
            0 < d["lag_ms"] <= d["slow_ms"] < d["before_ms"] and
            d["before_ms"] <= d["scan_ms"] and
            d["lookback_ms"] + d["scan_ms"] <= d["window_ms"] and
            d["cap_add"] >= d["slip"] >= 0 and
            0 < d["price_low"] <= d["price_high"] < S and
            0 <= d["fee_rate"] <= S and 0 <= d["old_fee_rate"] <= S and
            all(0 < d[k] <= S for k in ("cash_fraction", "pair_fraction", "depth_fraction")) and
            d["min_units"] >= 1 and d["initial_cash"] > 0 and d["n"] >= 1 and
            d["release_ms"] >= 0 and d["wait_ms"] >= 0 and d["asof_ms"] >= 0 and
            0 < d["splits"][0] < d["splits"][1] < 1 and
            all(d[k] % d["step_ms"] == 0 for k in
                ("before_ms", "scan_ms", "lookback_ms", "lag_ms", "slow_ms", "wait_ms", "asof_ms", "window_ms"))):
        raise ValueError("invalid_parameters")
    return d


def _table(db, path, p):
    db.execute("SET TimeZone='UTC'")
    names = {v[0] for v in db.execute(
        "SELECT * FROM read_parquet(?) LIMIT 0", [str(path)]).description}
    required = {"market_slug", "token_id", "coin", "contract_length", "outcome",
                "market_end_at", "captured_at", "is_winning_outcome", "best_bid",
                "best_ask", "bid_sizes", "ask_sizes", "crossed"}
    if not required <= names:
        raise ValueError("schema_mismatch")

    def size_expr(side):
        a = f'{side}_sizes'
        prices = f'{side}_prices'
        if prices not in names:
            return f'try_cast({a}[1] as double)'
        # Check top level, including reversed depth arrays. Never consume another price.
        return f"""CASE
            WHEN round(try_cast({prices}[1] AS DOUBLE),6) = round(try_cast(best_{side} AS DOUBLE),6)
                THEN try_cast({a}[1] AS DOUBLE)
            WHEN round(try_cast({prices}[-1] AS DOUBLE),6) = round(try_cast(best_{side} AS DOUBLE),6)
                THEN try_cast({a}[-1] AS DOUBLE)
            ELSE NULL END"""

    db.execute(f"""
        CREATE TEMP TABLE tape AS SELECT
            CAST(market_slug AS VARCHAR) AS slug,
            CAST(token_id AS VARCHAR) AS tok,
            lower(CAST(outcome AS VARCHAR)) AS leg,
            lower(CAST(coin AS VARCHAR)) AS symbol,
            lower(CAST(contract_length AS VARCHAR)) AS tenor,
            epoch_ms(CAST(market_end_at AS TIMESTAMPTZ)) AS finish,
            epoch_ms(CAST(captured_at AS TIMESTAMPTZ)) AS ts,
            try_cast(is_winning_outcome AS BOOLEAN) AS won,
            try_cast(crossed AS BOOLEAN) AS crossed_flag,
            try_cast(best_bid AS DOUBLE) AS bid,
            try_cast(best_ask AS DOUBLE) AS ask,
            {size_expr("bid")} AS bq, {size_expr("ask")} AS aq
        FROM read_parquet(?)
        """, [str(path)])
    meta = db.execute("""
        SELECT slug, min(finish), max(finish), count(*),
            count(*) FILTER (WHERE slug IS NULL OR finish IS NULL OR ts IS NULL
                OR tok IS NULL OR leg IS NULL OR leg NOT IN ('up','down')
                OR symbol IS DISTINCT FROM ? OR tenor IS DISTINCT FROM ?
                OR ts % ? <> 0 OR finish % ? <> 0 OR finish - ts NOT BETWEEN 0 AND ?),
            count(DISTINCT tok), count(DISTINCT (leg,tok)), count(DISTINCT leg),
            bool_or(won) FILTER (WHERE leg='up'), bool_and(won) FILTER (WHERE leg='up'),
            bool_or(won) FILTER (WHERE leg='down'), bool_and(won) FILTER (WHERE leg='down'),
            count(*) FILTER (WHERE bq IS NULL OR aq IS NULL)
        FROM tape GROUP BY slug ORDER BY min(finish),slug""",
        [p["coin"], p["contract"], p["step_ms"], p["step_ms"], p["window_ms"]]).fetchall()
    total = sum(r[3] for r in meta)
    if not total or (p["expected_rows"] and total != p["expected_rows"]) or (
            p["expected_markets"] and len(meta) != p["expected_markets"]):
        raise ValueError("input_identity_mismatch")
    labels = {}
    for slug, end, end2, _, errors, tokens, mappings, legs, u1, u2, d1, d2, _ in meta:
        if errors or end != end2 or tokens != 2 or legs != 2 or mappings != 2:
            raise ValueError("market_identity_or_clock")
        # Keep every market. An unknown or contradictory label cannot release a directional position.
        labels[slug] = (int(d1) if u1 is not None and d1 is not None and
                        u1 == u2 and d1 == d2 and u1 != d1 else None)
    audit = dict(rows=total, markets=len(meta), unknown_labels=sum(v is None for v in labels.values()),
                 absent_depth_rows=sum(r[-1] for r in meta),
                 price_arrays=[s for s in ("ask_prices", "bid_prices") if s in names])
    return labels, audit


def _tape(db):
    query = db.execute("""
        SELECT slug, finish, ts, leg, bid, ask, bq, aq, crossed_flag
        FROM tape ORDER BY finish, slug, ts, leg""")
    while True:
        rows = query.fetchmany(8192)
        if not rows:
            break
        yield from rows


def _book(bid, ask, bq, aq, crossed):
    if crossed is not False or bid is None or ask is None or not (0 < bid <= ask < 1):
        return None
    b, a = _fixed(bid), _fixed(ask)
    if not 0 < b <= a < S:
        return None
    def depth(x):
        return _fixed(x) if x is not None and isfinite(x) and x >= 0 else None
    return b, a, depth(bq), depth(aq)


def _aligned(books, when, age, step):
    pair = []
    for book in books:
        for t in range(when, when-age-1, -step):
            if t in book:
                # An explicit invalid observation invalidates stale older observations.
                if book[t] is None:
                    return None
                pair.append(book[t])
                break
        else:
            return None
    return tuple(pair)


def _leader(q):
    d = (q[0][0]+q[0][1]) - (q[1][0]+q[1][1])
    return None if d == 0 else int(d < 0)


def _lead(books, when, p, age):
    q = _aligned(books, when, age, p["step_ms"])
    if q is None:
        return "-", None, None, False, False
    i = _leader(q)
    if i is None:
        return "=", None, None, False, False
    if not p["price_low"] <= q[i][1] <= p["price_high"]:
        return "p", None, None, False, False
    bq, aq = q[i][2:]
    support = bq is not None and aq is not None and aq > 0 and bq*S >= aq*p["support_ratio"]
    stable = True
    for t in range(when-p["lookback_ms"], when, p["step_ms"]):
        earlier = _aligned(books, t, age, p["step_ms"])
        if earlier is None or _leader(earlier) != i:
            stable = False
            break
    return None, i, q[i], stable, support


def _arrival(book, when, end, p):
    # Quantity, cap, trade outcome and the other leg do not select this frame.
    for t in range(when, min(end, when+p["wait_ms"]+1), p["step_ms"]):
        if book.get(t) is not None:
            return t, book[t]
    return None


def _window(books, end, p):
    for when in range(end-p["scan_ms"], end-p["before_ms"]+1, p["step_ms"]):
        code, i, quote, stable, support = _lead(books, when, p, 0)
        if not code and stable and support:
            return when, i, quote
    return None


def _capacity(q, p):
    return 0 if q[3] is None else q[3]*p["depth_fraction"] // (S*S)


def _debit(q, caps, p):
    return sum(q*a + _fee(q, a, p["fee_rate"], p["fee_step"]) for a in caps)


def _size(quotes, cash, p):
    caps = tuple(v[1] + p["cap_add"] for v in quotes)
    if not all(0 < c < S for c in caps):
        return "i", None
    minimum = max(p["min_units"], max((p["min_usd"] + c-1)//c for c in caps))
    budget = cash * (p["pair_fraction"] if len(caps) > 1 else p["cash_fraction"]) // S
    if _debit(minimum, caps, p) > budget:
        return "c", None
    cap = min(_capacity(v, p) for v in quotes)
    if cap < minimum:
        return "d", None
    left, right = minimum, min(cap, budget//sum(caps))
    while left < right:
        mid = (left+right+1)//2
        if _debit(mid, caps, p) <= budget:
            left = mid
        else:
            right = mid-1
    if len(caps) > 1 and _debit(left, caps, p) >= left*S:
        return "n", None
    return None, (left, caps)


def _fill(obs, cap, qty, p):
    if obs is None:
        return "q", None
    ts, quote = obs
    paid = quote[1] + p["slip"]
    if paid > cap or paid >= S:
        return "a", None
    if _capacity(quote, p) < qty:
        return "v", None
    if qty*paid < p["min_usd"]:
        return "m", None
    return None, (ts, paid, _fee(qty, paid, p["fee_rate"], p["fee_step"]))


def _margin(asks, p):
    # Positive continuous unit benefit is the screening rule. Check rounded totals separately.
    return (max(asks) < S and sum(asks)*S*S + p["fee_rate"] *
            sum(a*(S-a) for a in asks) < S*S*S)


def _pairs(books, end, p, counters):
    """Independent quote bounds, one count per market at each stage."""
    records, bounds = [], Counter()
    for t in sorted(books[0].keys() & books[1].keys()):
        if t >= end:
            continue
        a, b = books[0][t], books[1][t]
        if not a or not b:
            continue
        counters["valid_pair_frames"] += 1
        bounds["observed"] = 1
        asks = (a[1], b[1])
        if sum(asks) >= S:
            continue
        bounds["gross"] = 1
        counters["gross_frames"] += 1
        if not _margin(asks, p):
            continue
        bounds["after_fee"] = 1
        if not _margin(tuple(v+p["slip"] for v in asks), p):
            continue
        bounds["after_slip"] = 1
        counters["net_frames"] += 1
        if not _margin(tuple(v+p["cap_add"] for v in asks), p):
            continue
        reason, _ = _size((a,b), p["initial_cash"], p)
        if reason is None:
            bounds["funded"] = 1
            counters["funded_frames"] += 1
        records.append((t,a,b))
    return bounds, records


class _Account:
    def __init__(self, p, kind):
        self.p, self.kind = p, kind
        self.cash = p["initial_cash"]
        self.release, self.credit, self.unknown = None, 0, False
        self.start = self.last = None
        self.signals = self.attempts = self.entries = self.closed = self.wins = 0
        self.both = self.up_only = self.down_only = self.asynchronous = 0
        self.first_cash = self.first_ms = self.first_net_ex = self.first_wins = None
        self.fees = self.best = self.net = 0
        self.trace, self.first, self.open = [], [], None
        self.misses = Counter()

    def _record(self, code):
        self.trace.append(code)

    def _intent(self, end, lead, prior, pairs, window):
        p = self.p
        if self.kind.startswith("window"):
            if not window:
                return "w", None
            return None, (window[0], (window[1],), None)
        if self.kind.startswith("pair"):
            if not pairs:
                return "n", None
            last = "t"
            for t,a,b in pairs:
                if t+p["lag_ms"] >= end:
                    break
                if self.unknown or (self.release is not None and t <= self.release):
                    return None, (t, (0,1), None)
                last, order = _size((a,b), self.cash+self.credit, p)
                if not last:
                    return None, (t, (0,1), order)
            return last, None
        code, i, q, stable, support = prior if self.kind == "asof" else lead
        if code:
            return code, None
        if self.kind not in ("base","support") and not stable:
            return "s", None
        if self.kind not in ("base","stable") and not support:
            return "b", None
        return None, (end-p["before_ms"], (i,), None)

    def market(self, idx, books, end, label, lead, prior, pairs, window):
        p = self.p
        if self.start is None:
            self.start = end-p["window_ms"]
        self.last = end
        code, intent = self._intent(end, lead, prior, pairs, window)
        if code:
            return self._record(code)
        self.signals += 1
        when, sides, order = intent
        if self.unknown:
            return self._record("u")
        if self.release is not None:
            if when <= self.release:
                return self._record("l")
            self.cash += self.credit
            self.release, self.credit = None, 0
        if order is None:
            chosen = window if self.kind.startswith("window") else (prior if self.kind == "asof" else lead)
            code, order = _size((chosen[2],), self.cash, p)
            if code:
                return self._record(code)
        qty, caps = order
        if _debit(qty, caps, p) > self.cash:
            raise ValueError("noncausal_budget")
        self.attempts += 1
        fills, reasons = {}, []
        for side, cap in zip(sides, caps):
            obs = _arrival(books[side], when+p["lag_ms"], end, p)
            fail, fill = _fill(obs, cap, qty, p)
            if fail:
                reasons.append(fail)
                self.misses[SIDES[side]+"_"+CODES[fail]] += 1
            else:
                fills[side] = fill
        if not fills:
            return self._record(reasons[0])
        self.entries += 1
        before = self.cash
        fees = sum(v[2] for v in fills.values())
        debit = sum(v[1]*qty for v in fills.values()) + fees
        self.fees += fees
        self.cash -= debit
        if self.cash < 0:
            raise ValueError("overdraw")
        if len(fills) == 2:
            self.both += 1
            self.asynchronous += int(fills[0][0] != fills[1][0])
            legs = "B"
        elif 0 in fills:
            self.up_only += 1
            legs = "U"
        else:
            self.down_only += 1
            legs = "D"
        if label is None and legs != "B":
            self.unknown = True
            self.open = dict(index=idx, side=legs, shares=qty, debit=_usd(debit),
                             decision_ms=when, fill_ms=next(iter(fills.values()))[0])
            return self._record("?")
        self.credit = qty*S if legs == "B" or label in fills else 0
        self.release = end + p["release_ms"]
        projection = self.cash + self.credit
        pnl = self.credit-debit
        self.net += pnl
        self.wins += int(pnl > 0)
        self.best = max(self.best, pnl)
        self.closed += 1
        if self.closed <= p["n"]:
            ut, up, _ = fills.get(0, (None,None,None))
            dt, dp, _ = fills.get(1, (None,None,None))
            self.first.append([idx,when,ut,dt,self.release,legs,qty,_usd(up),_usd(dp),
                               _usd(fees),_usd(debit),_usd(self.credit),_usd(before),
                               _usd(projection),_usd(pnl)])
            if self.closed == p["n"]:
                self.first_cash = projection
                self.first_ms = self.release-self.start
                self.first_net_ex = self.net-self.best
                self.first_wins = self.wins
        self._record(legs)

    def report(self):
        trace, p = "".join(self.trace), self.p
        skips = {CODES[k]:v for k,v in Counter(trace).items() if k not in "UDB?"}
        if len(trace) != sum(skips.values()) + self.entries:
            raise ValueError("trace_mismatch")
        cash = self.cash+self.credit
        if self.open is None and cash != p["initial_cash"]+self.net:
            raise ValueError("ledger_mismatch")
        report = dict(signals=self.signals, attempts=self.attempts, entries=self.entries,
                      closed=self.closed, wins=self.wins, cash=_usd(cash),
                      fees=_usd(self.fees), resolved_pnl=_usd(self.net),
                      pnl_ex_best=_usd(self.net-self.best), unresolved=self.open,
                      first_cash=_usd(self.first_cash), first_wins=self.first_wins,
                      first_seconds=self.first_ms/1000 if self.first_ms is not None else None,
                      first_pnl_ex_best=_usd(self.first_net_ex), first_trades=self.first,
                      skips=skips, trace=trace, missed_legs=dict(self.misses))
        if self.kind.startswith("pair"):
            report.update(paired=self.both, up_only=self.up_only, down_only=self.down_only,
                          asynchronous=self.asynchronous)
        return report


def _profiles(p):
    changes = {
        "primary": {}, "base": {}, "stable": {}, "support": {}, "asof": {},
        "usd5": dict(min_usd=p["stress_usd"]),
        "old_fee": dict(fee_rate=p["old_fee_rate"]),
        "slow": dict(lag_ms=p["slow_ms"]),
        "window": {}, "window_slow": dict(lag_ms=p["slow_ms"]),
        "window_old_fee": dict(fee_rate=p["old_fee_rate"]),
        "pair": {}, "pair_usd5": dict(min_usd=p["stress_usd"]),
        "pair_slow": dict(lag_ms=p["slow_ms"])
    }
    return {name:_Account({**p, **options}, name) for name,options in changes.items()}


def _walk(db, labels, audit, p):
    count = len(labels)
    cuts = [floor(f*count) for f in p["splits"]]
    spans = dict(train=(0,cuts[0]), validation=(cuts[0],cuts[1]), test=(cuts[1],count),
                 full=(0,count))
    accounts = {k:_profiles(p) for k in spans}
    stages = ("observed", "gross", "after_fee", "after_slip", "funded")
    bounds = {k:Counter(dict.fromkeys(stages,0)) for k in spans}
    counters = Counter()
    timeline, previous = [], None
    for idx, ((end,slug), rows) in enumerate(groupby(_tape(db), lambda v: (v[1],v[0]))):
        if previous is not None:
            diff = end - previous
            if diff < p["window_ms"]:
                raise ValueError("overlapping_market_windows")
            counters["gaps"] += int(diff > p["window_ms"])
            counters["gap_ms"] += diff-p["window_ms"]
        previous = end
        timeline.append(end)
        books = ({},{})
        for _, _, t, side, bid, ask, bq, aq, crossed in rows:
            book = books[int(side=="down")]
            if t in book:
                counters["duplicate_rows"] += 1
                book[t] = None
                continue
            quote = _book(bid, ask, bq, aq, crossed)
            if quote is None:
                counters["invalid_quote_rows"] += 1
            book[t] = quote
        when = end-p["before_ms"]
        lead = _lead(books, when, p, 0)
        prior = _lead(books, when, p, p["asof_ms"])
        window = _window(books, end, p)
        bound, pairs = _pairs(books, end, p, counters)
        for block, (lo,hi) in spans.items():
            if lo <= idx < hi:
                bounds[block].update(bound)
                for acct in accounts[block].values():
                    acct.market(idx, books, end, labels[slug], lead, prior, pairs, window)
    if len(timeline) != count:
        raise ValueError("market_coverage")
    blocks = {}
    for key, (lo,hi) in spans.items():
        profiles = {k:a.report() for k,a in accounts[key].items()}
        if any(len(v["trace"]) != hi-lo for v in profiles.values()):
            raise ValueError("incomplete_trace")
        blocks[key] = dict(markets=hi-lo, offset=lo,
                           start_ms=timeline[lo]-p["window_ms"] if lo < hi else None,
                           end_ms=timeline[hi-1] if lo < hi else None,
                           pair_bound=dict(bounds[key]), profiles=profiles)
    audit.update(counters)
    return dict(audit=audit, timeline_ms=timeline, trades_columns=COLS,
                trace_codes=CODES, blocks=blocks, actual_fills=0,
                verified_canary_fills=0, live_orders_enabled=False)


def review(parquet_path, parameters):
    import duckdb
    p = _params(parameters)
    db = duckdb.connect(":memory:", config={"threads":"1", "memory_limit":p["duckdb_memory"]})
    try:
        labels, audit = _table(db, parquet_path, p)
        report = _walk(db, labels, audit, p)
        json.dumps(report, allow_nan=False, separators=(",",":"))
        return report
    finally:
        db.close()


def sanity(parameters):
    """Cloud-only synthetic accounting checks without any market data."""
    p = _params(parameters)
    end, step = p["window_ms"], p["step_ms"]
    t = end-p["before_ms"]
    a = (p["price_low"]+p["price_high"])//2
    b = S-a
    depth = S*S
    def quote(px):
        return (px-1,px,depth,depth)
    up, down = quote(a), quote(b)
    first = end-p["scan_ms"]
    times = range(first-p["lookback_ms"], t+step, step)
    books = ({k:up for k in times}, {k:down for k in times})
    window = _window(books, end, p)
    if not window or window[0] != first:
        raise ValueError("window_first_signal")
    del books[1][t]
    if _lead(books, t, p, 0)[0] != "-" or _lead(books,t,p,p["asof_ms"])[0]:
        raise ValueError("alignment_guard")
    books[1][t] = down
    lead = _lead(books,t,p,0)
    if lead[1] != 0 or not all(lead[3:]):
        raise ValueError("side_or_depth")
    at = t+p["lag_ms"]
    books[0][at] = up
    trial = _Account(p,"primary")
    trial.market(0,books,end,0,lead,lead,[],window)
    if trial.closed != 1 or trial.credit == 0:
        raise ValueError("synthetic_close")
    trial.market(1,books,trial.release+p["before_ms"],1,lead,lead,[],window)
    if trial.trace != ["U","l"]:
        raise ValueError("equal_clock_lock")
    failed = _Account(p,"primary")
    books[0][at] = (up[0],a,depth,0)
    books[0][at+step] = up
    failed.market(0,books,end,0,lead,lead,[],window)
    if failed.trace != ["v"]:
        raise ValueError("resized_or_chased")
    paired = _Account(p,"pair")
    left, right = quote(S//3), quote(S//2)
    books = ({t:left,at:left},{t:right,at:(right[0],right[1],depth,0)})
    pairs = [(t,left,right)]
    paired.market(0,books,end,1,lead,lead,pairs,None)
    if paired.up_only != 1 or paired.cash >= p["initial_cash"] or paired.credit:
        raise ValueError("one_leg_missing_debit")
    unknown = _Account(p,"pair")
    unknown.market(0,books,end,None,lead,lead,pairs,None)
    unknown.market(1,books,end,0,lead,lead,pairs,None)
    if unknown.trace != ["?","u"] or unknown.closed:
        raise ValueError("label_release")
    return dict(first_trigger=True, alignment=True, clock=True, frozen_size=True,
                orphan=True, missing_label=True)
