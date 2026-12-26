"""GitHub-hosted historical loader for Tr4m0ryp/polymarket-btc-feedrace.
Raw recording and organization CC BY 4.0, original public feeds from
Polymarket and Chainlink. Inputs and hourly LFS objects pinned by caller.
https://huggingface.co/datasets/Tr4m0ryp/polymarket-btc-feedrace
The only outputs are the normalized events and aggregate coverage counters
passed to the caller in memory. No raw events, identifiers or URLs logged.
"""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import math
import multiprocessing
import os
from pathlib import Path
import subprocess
import tempfile

import orjson
try:
    from isal import igzip as gzip
except ImportError:
    import gzip

U = 1_000_000
DAY = 86400


def _get(root, meta, item):
    """Never expand onto disk. Verify complete compressed object before use."""
    assert os.environ.get('GITHUB_ACTIONS') == 'true'
    assert meta['dataset'] in ('Tr4m0ryp/polymarket-btc-feedrace', 'RabbitGo777/polymarket-updown-10s')
    path = item['path']
    assert '..' not in path and not path.startswith('/') and '?' not in path
    dst = root / Path(path).name
    if dst.exists():
        # Each destination is unique and created atomically after verification.
        assert dst.stat().st_size == item['size']
        return dst
    url = 'https://huggingface.co/datasets/' + meta['dataset'] + '/resolve/' + meta['revision'] + '/' + path + '?download=true'
    tmp = dst.with_suffix('.' + str(os.getpid()) + '.part')
    res = subprocess.run(['curl', '--proto', '=https', '--proto-redir', '=https', '-fsSL',
        '--retry', '2', '--retry-all-errors', '--connect-timeout', '24', '--max-time', '240',
        '--max-filesize', str(item['size']), url, '-o', str(tmp)], capture_output=True, timeout=770)
    if res.returncode:
        raise ValueError(('archive_fetch', res.returncode))
    assert tmp.stat().st_size == item['size']
    with tmp.open('rb') as f:
        assert hashlib.file_digest(f, 'sha256').hexdigest() == item['sha256']
    tmp.replace(dst)
    return dst


def _hourly(meta, feed, begin, end):
    files = {item['path']: item for item in meta['files']}
    for sec in range(begin, end, 3600):
        hour = datetime.fromtimestamp(sec, timezone.utc).strftime('%Y%m%dT%H')
        key = f'raw/london_1105/{feed}/{feed}-{hour}.tsv.gz'
        yield files[key]


def _us(ts):
    """Exchange clocks are Unix milliseconds by default."""
    v = int(ts or 0)
    if v >= 10**17:
        return v // 1000
    if v >= 10**14:
        return v
    return v * (1000 if v >= 10**11 else U)


def _items(obj):
    if isinstance(obj, list):
        return obj
    return (obj,)


def _oracle(file, stats):
    with gzip.open(file, 'rb') as stream:
        for line in stream:
            parts = line.rstrip().split(b'\t', 2)
            if len(parts) != 3 or parts[2][:1] not in (b'[', b'{'):
                stats['cl_keepalive'] += 1
                continue
            recv = (int(parts[1])+999_999)//1_000_000
            try:
                payload = orjson.loads(parts[2])
            except orjson.JSONDecodeError:
                stats['cl_parse_error'] += 1
                continue
            for msg in _items(payload):
                if not isinstance(msg, dict):
                    continue
                topic = str(msg.get('topic', '')).lower()
                if topic and 'chainlink' not in topic:
                    stats['cl_other_topic'] += 1
                    continue
                body = msg.get('payload', msg)
                if not isinstance(body, dict):
                    continue
                # A reconnect can contain previously emitted rounds. Retain the
                # actual receipt of this batch, never the original round time.
                series = body.get('data')
                for entry in _items(series if isinstance(series, list) else body):
                    if not isinstance(entry, dict):
                        continue
                    symbol = str(entry.get('symbol') or body.get('symbol') or '').lower().replace('/', '')
                    if symbol != 'btcusd':
                        stats['cl_other_symbol'] += 1
                        continue
                    stamp = _us(entry.get('timestamp'))
                    price = float(entry.get('value') or 0)
                    if stamp <= 0 or stamp % U or price <= 0 or not math.isfinite(price):
                        stats['cl_bad_value'] += 1
                        continue
                    yield stamp//1000, recv, price


def _save_spot(db, root, raw, stats, begin):
    import pyarrow as pa
    stamps = sorted(raw)
    present = [t//1000 for t in stamps if begin*1000 <= t < (begin+DAY)*1000]
    stats['cl_distinct_observation_seconds'] = len(present)
    stats['cl_missing_seconds'] = DAY-len(present)
    bounds = [begin-1] + present + [begin+DAY]
    stats['cl_max_gap_seconds'] = max(b-a-1 for a, b in zip(bounds, bounds[1:]))
    if not stamps:
        raise ValueError('no_identified_chainlink')
    dst = root / ('spot-' + str(begin) + '.parquet')
    tbl = pa.table(dict(exchangeTimestampMs=stamps, receivedTimestampMs=[raw[t][0] for t in stamps],
                        price=[raw[t][1] for t in stamps]))
    db.register('observed_ticks', tbl)
    try:
        db.execute("COPY (SELECT *, 'chainlink' AS source FROM observed_ticks) TO '" +
                   str(dst).replace("'", "''") + "' (FORMAT PARQUET)")
    finally:
        db.unregister('observed_ticks')
    return str(dst)


def _market_ids(db, file, market, stats):
    q = """SELECT DISTINCT epoch_us(market_start_ts)//1000000, lower(condition_id),
           lower(outcome), cast(asset_id AS VARCHAR) FROM read_parquet(?)
           WHERE lower(outcome) IN ('up','down') """
    ids = {}
    for st, cid, side, tok in db.execute(q, [file]).fetchall():
        if st not in market or cid != market[st][0] or not tok:
            continue
        assert ids.setdefault(tok, (st, side, cid)) == (st, side, cid)
    stats['tokens_up'] = sum(x[1] == 'up' for x in ids.values())
    stats['tokens_down'] = sum(x[1] == 'down' for x in ids.values())
    return ids


def _metadata(db, info, market, ids, totals):
    """Validate side mappings and invalidate any book at a feed disruption."""
    first = min(totals)
    end = max(totals)+DAY
    breaks = set()
    def records(file):
        rows = db.execute("SELECT * FROM read_parquet(?)",[info[file]])
        names = [v[0].lower() for v in rows.description]
        for vals in rows.fetchall():
            row = dict(zip(names,vals))
            if row['session']=='london_1105':
                yield row
    for event in records('connection_events.parquet'):
        stamp = (int(event['wall_ns'])+999)//1000
        if not first*U <= stamp < end*U:
            continue
        feed = str(event['feed'] or '').lower()
        kind = str(event['kind'] or '').lower()
        slug = str(event['slug'] or '')
        stats = totals[stamp//(DAY*U)*DAY]
        stats['feed_connection_events'] += 1
        if feed in ('pm','polymarket') or kind.startswith('pm') or slug.startswith('btc-updown-5m-'):
            target = int(slug.rsplit('-',1)[1]) if slug.startswith('btc-updown-5m-') and slug.rsplit('-',1)[1].isdigit() else 0
            breaks.add((stamp,target))
            stats['pm_connection_events'] += 1
            stats['pm_scoped_events'] += int(target>0)
        if feed=='chainlink':
            stats['cl_connection_events'] += 1
    byside = {(st,side):(tok,cond) for tok,(st,side,cond) in ids.items()}
    assert len(byside)==len(ids)
    known = {}
    for listing in records('markets.parquet'):
        st = int(listing['start_s'])
        if not first <= st < end or st%300 or listing['period_s'] != 300:
            continue
        day = st//DAY*DAY
        if listing['slug'] != f'btc-updown-5m-{st}':
            totals[day]['listing_other_slug'] += 1
            continue
        cond = market[day][st][0]
        if not cond:
            continue
        for side in ('up','down'):
            tok = str(listing[side+'_token'])
            if not tok.isdigit():
                continue
            assert known.setdefault((st,side),tok)==tok
            stats = totals[day]
            stats['race_tokens_'+side] += 1
            other = byside.get((st,side))
            if other is None:
                # Use the listing only with the independent settlement
                # condition. Every live message must also match the condition.
                assert ids.setdefault(tok,(st,side,cond)) == (st,side,cond)
                stats['listing_only_tokens'] += 1
            elif other != (tok,cond):
                stats['listing_token_conflict'] += 1
                ids.pop(other[0],None)
            else:
                stats['listing_token_agreement'] += 1
    return sorted(breaks)


def _project(rows, st):
    """Retain only the events accessed by the immutable frame builder."""
    if not rows or not any(row[1] > 0 for row in rows):
        return []
    ordered = [r[0] for r in rows]
    pick = set()
    for sec in range(179, 296):
        t = (st+sec)*U
        i = bisect_right(ordered, t)-1
        if i >= 0:
            pick.add(i)
        for target in (t+U, t+2*U):
            j = bisect_left(ordered, target)
            while j < len(rows) and rows[j][0] <= target+U:
                if rows[j][1] >= target or rows[j][1] <= 0:
                    pick.add(j)
                    break
                j += 1
    return [rows[j] for j in sorted(pick)]


def _levels(entries):
    return {round(float(x['price'])*U): float(x['size']) for x in entries or [] if float(x['size']) > 0}


def _parallel_files(root, meta, files, shared):
    """Overlap only the upcoming verified hourly transfer with decoding."""
    with ThreadPoolExecutor(max_workers=1) as io:
        job = io.submit(_get, root, meta, files[0])
        for i, item in enumerate(files):
            path = job.result()
            if i+1 < len(files):
                job = io.submit(_get, root, meta, files[i+1])
            yield path
            if item['path'] != shared:
                path.unlink()


def _read_pm(root, meta, begin, stop, files, shared, ids, breaks):
    """One chronological stream, with one full boundary hour of warm-up
    shared between workers. Clock rounding never advances receipt."""
    assert os.environ.get('GITHUB_ACTIONS') == 'true'
    states = {}
    prints = defaultdict(list)
    books = {}
    rows = []
    snapshots = set()
    counts = defaultdict(Counter)
    begin_us = begin*U
    end_us = stop*U
    slot = begin
    slot_end = (slot+300)*U
    stats = counts[slot//DAY*DAY]
    last_wall = 0
    boundary = 0
    breaks = sorted(breaks)+[(10**19,0)]
    loads = orjson.loads
    for path in _parallel_files(root, meta, files, shared):
        with gzip.open(path, 'rb') as handle:
            for line in handle:
                if b'"price_changes"' not in line and b'"bids"' not in line and b'"last_trade_price"' not in line:
                    continue
                parts = line.split(b'\t', 2)
                if len(parts) != 3:
                    stats['pm_malformed_tsv'] += 1
                    continue
                r = (int(parts[1])+999)//1000
                if r >= end_us:
                    continue
                if r < last_wall:
                    stats['pm_clamped_clock'] += 1
                    r = last_wall
                last_wall = r
                while r >= slot_end:
                    books[slot] = _project(rows, slot)
                    rows = []
                    states.pop(slot, None)
                    slot += 300
                    slot_end += 300*U
                    stats = counts[slot//DAY*DAY]
                while r >= breaks[boundary][0]:
                    when, affected = breaks[boundary]
                    if affected:
                        states.pop(affected,None)
                    else:
                        states.clear()
                    if when >= begin_us:
                        stats['connection_resets'] += 1
                    if rows and when >= slot*U and affected in (0,slot):
                        rows.append((when,0,0.,0.,0.,0.))
                    boundary += 1
                try:
                    obj = loads(parts[2])
                except orjson.JSONDecodeError:
                    stats['pm_parse_error'] += 1
                    states.clear()
                    rows.append((r,0,0.,0.,0.,0.))
                    continue
                for msg in _items(obj):
                    if not isinstance(msg, dict):
                        continue
                    kind = msg.get('event_type')
                    if kind == 'price_change' or 'price_changes' in msg:
                        frame = None
                        for change in msg.get('price_changes') or ():
                            token = ids.get(change.get('asset_id'))
                            if not token or token[1] != 'up':
                                continue
                            st = token[0]
                            if st < slot or st >= stop:
                                continue
                            state = states.get(st)
                            if state is None:
                                stats['changes_without_snapshot'] += 1
                                continue
                            if msg.get('market', '').lower() != token[2]:
                                states.pop(st, None)
                                stats['condition_mismatch'] += 1
                                if st == slot and rows:
                                    rows.append((r,0,0.,0.,0.,0.))
                                continue
                            side = change.get('side')
                            if side not in ('BUY','SELL'):
                                stats['unknown_side'] += 1
                                states.pop(st, None)
                                if st == slot and rows:
                                    rows.append((r,0,0.,0.,0.,0.))
                                continue
                            levels = state[0 if side == 'BUY' else 1]
                            px = round(float(change['price'])*U)
                            sz = float(change['size'])
                            if sz > 0:
                                levels[px] = sz
                            else:
                                levels.pop(px, None)
                            if st == slot and r >= slot_end-135*U:
                                frame = change
                        if frame is None:
                            continue
                        bid = float(frame.get('best_bid') or 0)
                        ask = float(frame.get('best_ask') or 0)
                        bids, asks = states.get(slot, ({}, {}))
                        bq = bids.get(round(bid*U), 0.)
                        aq = asks.get(round(ask*U), 0.)
                        stats['change_rows'] += 1
                    elif kind == 'book' or 'bids' in msg:
                        token = ids.get(msg.get('asset_id'))
                        if not token or token[1] != 'up':
                            continue
                        st = token[0]
                        if st < slot or st >= stop:
                            continue
                        if msg.get('market', '').lower() != token[2]:
                            states.pop(st, None)
                            stats['condition_mismatch'] += 1
                            if st == slot and rows:
                                rows.append((r,0,0.,0.,0.,0.))
                            continue
                        bids, asks = _levels(msg.get('bids')), _levels(msg.get('asks'))
                        states[st] = bids, asks
                        snapshots.add(st)
                        if st != slot or r < slot_end-135*U:
                            continue
                        bp, ap = max(bids, default=0), min(asks, default=0)
                        bid, ask, bq, aq = bp/U, ap/U, bids.get(bp, 0.), asks.get(ap, 0.)
                        stats['snapshot_rows'] += 1
                    elif kind == 'last_trade_price' and msg.get('side') == 'BUY':
                        token = ids.get(msg.get('asset_id'))
                        if not token or token[0] != slot or r < slot_end-135*U:
                            continue
                        if msg.get('market', '').lower() != token[2]:
                            stats['trade_condition_mismatch'] += 1
                            continue
                        x = _us(msg.get('timestamp'))
                        price, size = float(msg.get('price') or 0), float(msg.get('size') or 0)
                        if 0 < x <= r and price > 0 and size > 0:
                            prints[slot*U, token[1]].append((r, x, price, size))
                            stats['prints'] += 1
                        continue
                    else:
                        continue
                    x = _us(msg.get('timestamp'))
                    if x <= 0 or x > r:
                        stats['pm_unusable_exchange_clock'] += 1
                    if not 0 < bid < ask < 1 or min(bq, aq) <= 0:
                        stats['invalid_levels'] += 1
                        if 0 < bid < ask < 1:
                            stats['missing_interior_size'] += 1
                    rows.append((r, x, bid, ask, bq, aq))
    books[slot] = _project(rows, slot)
    for st in range(begin,stop,300):
        stats = counts[st//DAY*DAY]
        stats['markets_with_snapshot'] += int(st in snapshots)
        available = books.get(st, [])
        stats['selected'] += len(available)
        stats['projected_slots'] += int(bool(available))
        times = [row[0] for row in available]
        covered = 0
        for at in range((st+180)*U,(st+286)*U,U):
            k = bisect_right(times,at)-1
            if k < 0:
                continue
            r,x,bid,ask,bq,aq = available[k]
            covered += int(at-U <= x <= r and 0 < bid < ask < 1 and min(bq,aq)>0)
        stats['decision_seconds_quoted'] += covered
        stats['slots_all_quotes'] += int(covered==106)
        stats['slots_any_quotes'] += int(covered>0)
    return books, dict(prints), dict(counts)


def _collect(root, race, labels, days, stats):
    """Prefetch small inputs before starting the two PM stream decoders."""
    first = min(days)
    end = max(days)+DAY
    meta = [a for a in race['files'] if a['path'] in ('markets.parquet','connection_events.parquet')]
    cl = list(_hourly(race, 'chainlink', first, end))
    refs = {d:{} for d in days}
    info = {}
    raw = {}
    with ThreadPoolExecutor(max_workers=2) as io:
        for a in meta:
            info[a['path']] = io.submit(_get, root, race, a)
        for begin, day in days.items():
            for a in labels['files']:
                if day not in a['path']:
                    continue
                key = Path(a['path']).name.split('.')[0]+'_ref'
                assert key in ('chainlink_ref','polymarket_ref') and key not in refs[begin]
                refs[begin][key] = io.submit(_get, root, labels, a)
            assert len(refs[begin]) == 2
        jobs = [io.submit(_get, root, race, item) for item in cl]
        for i, job in enumerate(jobs):
            day = first + i//24*DAY
            count = stats[day]
            count['cl_hour_files'] += 1
            seen = False
            for x,r,v in _oracle(job.result(),count):
                if not (first-125)*1000 <= x < end*1000:
                    count['cl_outside'] += 1
                    continue
                seen = True
                count['cl_ticks'] += 1
                count['cl_after_2s'] += int(r > x+2000)
                if x in raw:
                    count['cl_duplicate'] += 1
                    if abs(v-raw[x][1]) > .010001:
                        count['cl_conflict'] += 1
                    if r >= raw[x][0]:
                        continue
                raw[x] = (r,v)
            count['cl_usable_hours'] += int(seen)
    files = {k:{name:str(job.result()) for name,job in f.items()} for k,f in refs.items()}
    return {k:str(job.result()) for k,job in info.items()}, files, raw


def _decode(root, meta, days, stats, trades, ids, breaks):
    begin = min(days)
    end = max(days)+DAY
    pm = list(_hourly(meta, 'pm', begin, end))
    cut = len(pm)//2
    split = begin+3600*cut
    # A future listing may already have received its initial book before the
    # split. Prime the second reader from the previous complete verified hour.
    shared = pm[cut-1]['path']
    _get(root,meta,pm[cut-1])
    groups = [(begin,split,pm[:cut]),(split,end,pm[cut-1:])]
    books = {}
    with ProcessPoolExecutor(max_workers=2,mp_context=multiprocessing.get_context('spawn')) as pool:
        jobs = [pool.submit(_read_pm,root,meta,start,stop,files,shared,ids,breaks)
                for start,stop,files in groups]
        for job in jobs:
            data,prints,counts = job.result()
            assert not books.keys() & data.keys()
            books.update(data)
            trades.update(prints)
            for day,metrics in counts.items():
                stats[day].update(metrics)
    for day in days:
        stats[day]['pm_hour_files'] = 24
    return books


def days(root,source,p,trades,reports):
    """Yield identical ledger rows for the frozen 41-second decision grid."""
    assert os.environ.get('GITHUB_ACTIONS') == 'true'
    import duckdb
    import milli
    dates = {milli.epoch(day):day for day in p['days']}
    assert len(dates)==3 and list(dates)==list(range(min(dates),min(dates)+3*DAY,DAY))
    totals = {d:Counter() for d in dates}
    reports.update({name:totals[day] for day,name in dates.items()})
    race = source['race']
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        local = Path(tmp)
        info,files,raw = _collect(local,race,source['labels'],dates,totals)
        db = duckdb.connect(':memory:',config={'threads':1,'memory_limit':'1GB'})
        market = {}
        ids = {}
        try:
            for day in dates:
                stats = totals[day]
                fs = files[day]
                # A delayed packet can supply an earlier hour, but it remains
                # unavailable until its observed arrival, even across midnight.
                observed = {t:rv for t,rv in raw.items() if (day-125)*1000 <= t < (day+DAY)*1000
                            and rv[0] < (day+DAY)*1000}
                stats['cl_exchange_seconds_all_receipts'] = sum(
                    day*1000 <= x < (day+DAY)*1000 for x in raw)
                stats['opening_window_missing_seconds'] = sum(
                    t*1000 not in observed for t in range(day-62,day-2))
                fs['btc'] = _save_spot(db,local,observed,stats,day)
                market[day] = milli.markets(db,fs,day,stats)
                ids.update(_market_ids(db,fs['polymarket_ref'],market[day],stats))
            breaks = _metadata(db,info,market,ids,totals)
        finally:
            db.close()
        del raw, observed
        books = _decode(local,race,dates,totals,trades,ids,breaks)
        carry = [{},{}]
        db = duckdb.connect(':memory:',config={'threads':1,'memory_limit':'1GB'})
        try:
            for day in dates:
                spots,feeds,lookup = milli.prices(db,files[day],market[day],totals[day],carry)
                for st,(_,winner,release,_,_) in market[day].items():
                    yield (st*U,(st+300)*U,winner,release,books.get(st,[]),lookup(spots,st),
                           {k:lookup(f,st) for k,f in feeds.items()})
        finally:
            db.close()
