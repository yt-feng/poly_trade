"""Read a single pinned UTC partition per iteration. GitHub Actions only.
Fahri-5/updown-5m-polymarket-raw (tick quotes, spot), RabbitGo777/polymarket-updown-10s
(settlement and Chainlink cross-check) on Hugging Face. See dataset cards for licenses.
"""
from collections import defaultdict, Counter
from datetime import date, datetime, timezone
import duckdb, hashlib, json, math, os, subprocess, tempfile, time
from pathlib import Path
U=1000000
market_rules={}
def epoch(day):
    return (date.fromisoformat(day)-date(1970,1,1)).days*86400

def fetch(root,src,day):
    assert os.environ['GITHUB_ACTIONS']=='true'
    files={}
    for key,meta in src.items():
        for item in meta['files']:
            path=item['path']
            if day not in path:continue
            name=path.split('/')[0] if key=='daily' else path.split('/')[-1].split('.')[0]+'_ref'
            assert name in ('btc','polymarket','chainlink_ref','polymarket_ref') and name not in files
            file=root/(name+'.parquet')
            url='https://huggingface.co/datasets/'+meta['dataset']+'/resolve/'+meta['revision']+'/'+path+'?download=true'
            r=subprocess.run(['curl','--proto','=https','--proto-redir','=https','-fsSL','--retry','2','--retry-all-errors',
              '--connect-timeout','24','--max-time','650','--max-filesize',str(item['size']),url,'-o',str(file)],capture_output=True,timeout=1990)
            if r.returncode:raise ValueError(('input',name,r.returncode))
            assert file.stat().st_size==item['size']
            with open(file,'rb') as stream:assert hashlib.file_digest(stream,'sha256').hexdigest()==item['sha256']
            files[name]=str(file)
    assert len(files)==4
    return files

def official(begin,stats):
    out={}
    for offset in range(0,288,24):
        expect={f'btc-updown-5m-{begin+i*300}':begin+i*300 for i in range(offset,offset+24)}
        url='https://gamma-api.polymarket.com/markets?closed=true&limit=100&'+'&'.join('slug='+name for name in expect)
        r=subprocess.run(['curl','--proto','=https','--proto-redir','=https','--retry','1','--max-time','18','--max-filesize','3000000','-fsSL',url],capture_output=True,timeout=52)
        if r.returncode:
            stats['failed_gamma_batches']+=1
            if stats['failed_gamma_batches']>=2:break
            continue
        try:markets=json.loads(r.stdout)
        except Exception:continue
        for m in markets:
            try:
                slug=m['slug'];st=expect[slug]
                cfg=m['cryptoMarketConfig']
                if not m.get('closed') or cfg.get('twapLookbackSeconds')!=60 or not cfg.get('twapEnabled'):continue
                ns=[x.lower() for x in json.loads(m['outcomes'])]
                pays=list(map(float,json.loads(m['outcomePrices'])))
                if sorted(pays)!=[0.0,1.0] or set(ns)!={'up','down'}:continue
                w=ns[pays.index(1.)]
                ev=m['events'][0].get('eventMetadata') or {}
                op,cl=ev.get('priceToBeat'),ev.get('finalPrice')
                rec=0
                try:rec=int(datetime.fromisoformat(str(m['closedTime']).replace('Z','+00:00')).timestamp()*U)
                except Exception:pass
                fees=m.get('feeSchedule') or {}
                market_rules[st]=(fees.get('rate'),m.get('orderMinSize'),m.get('orderPriceMinTickSize'),fees.get('exponent'))
                out[st]=[str(m['conditionId']).lower(),w,rec,float(op) if op else None,float(cl) if cl else None]
            except (TypeError,KeyError,ValueError,IndexError):stats['malformed_gamma']+=1
        time.sleep(.09)
    stats['gamma']=len(out)
    stats['gamma_close_time']=sum(r[2]>0 for r in out.values())
    stats['gamma_digest']=hashlib.sha256(json.dumps(out,sort_keys=True).encode()).hexdigest()
    return out

def markets(db,files,begin,stats):
    q="""SELECT DISTINCT epoch_us(market_start_ts)//1000000,lower(condition_id),lower(winning_outcome),
    lower(outcome),asset_id FROM read_parquet(?) WHERE epoch_us(market_start_ts)//1000000>=?
    AND epoch_us(market_start_ts)//1000000<?"""
    ref=defaultdict(list)
    for st,c,w,s,a in db.execute(q,[files['polymarket_ref'],begin,begin+86400]).fetchall():ref[st].append((c,w,s,a))
    stats['reference_markets']=len(ref)
    official_data=official(begin,stats)
    by_time={}
    for st in range(begin,begin+86400,300):
        rec=0;lo=None;hi=None
        values={(c,w) for c,w,s,a in ref[st] if w in ('up','down')}
        cond,winner=next(iter(values)) if len(values)==1 else (None,None)
        if st in official_data:
            c,w,rec,lo,hi=official_data[st]
            if winner:
                stats['cross_checked']+=1
                if winner!=w or cond!=c:
                    stats['inconsistent']+=1
                    winner=None
                else:stats['labels_agree']+=1
            elif not values:cond,winner=c,w
        by_time[st]=(cond,winner,max((st+300+900)*U,rec) if winner else None,lo,hi)
    return by_time

def tick_records(db,files,market,stats):
    """Project the exact quotes queried by the frozen ledger. Price changes contain
    the changed level's new size, not necessarily the size at the best price."""
    import numpy as np
    books=defaultdict(list);prints=defaultdict(list);resets=defaultdict(list)
    targets={}
    for st,(c,*_) in market.items():
        if c:targets[st]=db.execute('SELECT hash(?)',[c]).fetchone()[0]
    base=min(market)*1000
    snapshots="""select receivedTimestampMs,exchangeTimestampMs,lower(conditionId),bids,asks,file_row_number
        from read_parquet(?,file_row_number=true) where eventType='book' and outcome='UP'"""
    bycond={v[0]:k for k,v in market.items() if v[0]}
    for r,x,c,b,a,ix in db.execute(snapshots,[files['polymarket']]).fetchall():
        if c not in bycond or not r:continue
        st=bycond[c]
        def side(arr):
            return {int(round(1000000*y['price'])):float(y['size']) for y in arr or [] if y['price'] and y['size'] and y['size']>0}
        resets[st].append((int(r),ix,int(x or 0),side(b),side(a)))
    for seq in resets.values():seq.sort()
    stats['markets_with_snapshot']=len(resets)
    q="""select receivedTimestampMs,coalesce(exchangeTimestampMs,0),
         coalesce(bidPrice, -askPrice,0),coalesce(bidSize,askSize,0),coalesce(bestBid,0),coalesce(bestAsk,0),
         file_row_number,hash(lower(conditionId))
         from read_parquet(?,file_row_number=true)
         where eventType='price_change' and outcome='UP' and receivedTimestampMs>0"""
    def finish(st,parts):
        if st not in targets or not parts or not resets[st]:return
        rows=[np.concatenate(col) for col in zip(*parts)]
        select=rows[7]==targets[st]
        if not np.any(select):return
        r,x,px,qty,b,a,ix=[col[select] for col in rows[:7]]
        del rows
        stats['change_rows']+=len(r)
        if np.any(r[1:]<r[:-1]) or np.any((r[1:]==r[:-1]) & (ix[1:]<ix[:-1])):
            order=np.lexsort((ix,r));r,x,px,qty,b,a,ix=[col[order] for col in (r,x,px,qty,b,a,ix)]
        n=len(r)
        snapshots=resets[st]
        # Each search is strictly bounded by the corresponding exchange and receive clocks.
        slots=set()
        for sec in range(179,296):
            t=st*1000+sec*1000
            i=int(np.searchsorted(r,t,'right'))-1
            if i>=0:slots.add(i)
            for target in (t+1000,t+2000):
                j=int(np.searchsorted(r,target))
                while j<n and r[j]<=target+1000:
                    if x[j]>=target or x[j]<=0:
                        slots.add(j);break
                    j+=1
        for tr,num,tx,bd,ad in snapshots:
            if st*1000+165000<=tr<(st+300)*1000:
                bb=max(bd,default=0);aa=min(ad,default=0)
                books[st].append(((tr,num),(tr*1000,tx*1000,bb/1e6,aa/1e6,bd.get(bb,0.),ad.get(aa,0.))))
        # Lookup of signed price and order-in-feed recovers the last size
        # at a selected level, independently of the unchanged opposite side.
        unit=n+1
        keys=np.rint(px*1e6).astype('int64')*unit+np.arange(n,dtype='int64')
        sorter=np.argsort(keys)
        def level(p,j,anchor,initial):
            k=int(round(p*1e6))
            pos=int(np.searchsorted(keys,k*unit+j,'right',sorter=sorter))-1
            if pos>=0:
                h=int(sorter[pos])
                if keys[h]//unit==k and (int(r[h]),int(ix[h]))>=anchor:
                    assert h<=j
                    return float(qty[h])
            return initial.get(abs(k),0.)
        m=-1
        for j in sorted(slots):
            key=(int(r[j]),int(ix[j]))
            while m+1<len(snapshots) and snapshots[m+1][:2]<=key:m+=1
            if m<0:continue
            anchor=snapshots[m]
            bid,ask=float(b[j]),float(a[j])
            bq=level(bid,j,anchor[:2],anchor[3]);aq=level(-ask,j,anchor[:2],anchor[4])
            if not 0<bid<ask<1 or min(bq,aq)<=0:
                stats['invalid_levels']+=1
                if 0<bid<ask<1:stats['missing_interior_size']+=1
            stats['selected']+=1
            books[st].append((key,(int(r[j])*1000,int(x[j])*1000,bid,ask,bq,aq)))
    # Physical order remains stable. At most three successive markets retained.
    buckets=defaultdict(list);seen=set()
    for batch in db.execute(q,[files['polymarket']]).fetch_record_batch(262144):
        cols=[col.to_numpy(zero_copy_only=False) for col in batch.columns]
        starts=cols[0]//300000*300
        cuts=[0]+(np.flatnonzero(starts[:-1]!=starts[1:])+1).tolist()+[len(starts)]
        for i,j in zip(cuts,cuts[1:]):
            st=int(starts[i])
            if st not in targets:continue
            if st in seen:
                stats['late_segments']+=1;books.pop(st,None);continue
            for old in list(buckets):
                if old+600<st:
                    finish(old,buckets.pop(old));seen.add(old)
            buckets[st].append([col[i:j].copy() for col in cols])
    for st in sorted(buckets):finish(st,buckets[st])
    td="""select receivedTimestampMs,exchangeTimestampMs,lower(conditionId),lower(outcome),
          tradePrice,tradeSize from read_parquet(?) where eventType='last_trade_price' and upper(tradeSide)='BUY'
          and receivedTimestampMs%300000>=165000 and exchangeTimestampMs<=receivedTimestampMs"""
    for r,x,c,s,px,vol in db.execute(td,[files['polymarket']]).fetchall():
        st=int(r)//300000*300
        if st not in market or c!=market[st][0] or not px or not vol:continue
        prints[st*U,s].append((int(r)*1000,int(x)*1000,float(px),float(vol)))
        stats['prints']+=1
    return {k:[v for _,v in sorted(rows)] for k,rows in books.items()},prints

def prices(db,files,market,stats,carry):
    from bisect import bisect_left,bisect_right
    raw=dict(carry[0])
    q="""select exchangeTimestampMs,receivedTimestampMs,price from read_parquet(?)
    where lower(source)='chainlink' and receivedTimestampMs>0 and exchangeTimestampMs>0 and price>0 order by receivedTimestampMs"""
    for x,r,val in db.execute(q,[files['btc']]).fetchall():
        if int(x)%1000:stats['subsecond_spot']+=1;continue
        x=int(x)//1000
        rec=max(x*U,int(r)*1000)
        if x not in raw or raw[x][0]>rec:raw[x]=(rec,float(val))
    stats['seconds_spot']=len(raw)
    begin=min(market)
    sec=sorted(t for t in raw if begin<=t<begin+86400)
    stats['utc_secs']=len(sec)
    stats['max_gap']=max(b-a-1 for a,b in zip([begin-1]+sec,sec+[begin+86400]))
    stats['whole_intervals']=sum(all(t in raw for t in range(st,st+300)) for st in market)
    native=dict(carry[1])
    q="""select epoch_us(ts),price,twap_60s,event_lag_ms from read_parquet(?) where twap_60s>0 order by ts"""
    for x,v,m,lag in db.execute(q,[files['chainlink_ref']]).fetchall():
        if x%U or lag is None or lag<0:continue
        t=x//U+9
        # The vendor's time is the label of the 10s bucket. Its oracle value
        # corresponds to the last second. Do not backdate the receipt.
        native[t]=(max((t+1)*U,t*U+math.ceil(float(lag)*1000)),float(m))
        stats['native']+=1
        if t in raw and v:
            stats['spot_overlap']+=1;stats['spot_match']+=int(abs(float(v)-raw[t][1])<=.010001)
    # Require a complete, observed 60-second interval. Derived availability is
    # the latest receive time of its inputs. No backfilled or future prices.
    rolling={}
    slow={}
    for t in raw:
        seq=[raw.get(s) for s in range(t-62,t-2)]
        if None in seq:continue
        rolling[t]=(max((t+2)*U,max(r for r,_ in seq)),math.fsum(v for _,v in seq)/60)
        if t in native:
            stats['twap_overlap']+=1
            stats['twap_match']+=int(abs(rolling[t][1]-native[t][1])<=.010001)
    # Form an as-of series by grid second without requiring an unrelated future packet.
    from timing import averages
    independent=averages(raw,begin,begin+86400)
    stats['independent_clock_seconds']=len(independent)
    stats['events_without_current_tick']=len(independent.keys()-rolling.keys())
    for k,v in independent.items():
        if k in rolling: assert v==rolling[k]
    # Advance the most recent native anchor using only messages received by the decision.
    # For a derived observation use every entering and departing value and wait for all.
    anchored=dict(native)
    anchored2=dict(native)
    for t,(r,v) in raw.items():
        if t in native:continue
        a=next((t-j for j in range(1,10) if t-j in native),None)
        if a is None:continue
        incoming=[raw.get(i-3) for i in range(a+1,t+1)]
        outgoing=[raw.get(i-63) for i in range(a+1,t+1)]
        if None in incoming+outgoing:continue
        deadline=max((t+2)*U,native[a][0],max(rx for rx,_ in incoming+outgoing))
        anchored[t]=(deadline,native[a][1]+(math.fsum(z for _,z in incoming)-math.fsum(z for _,z in outgoing))/60)
        inc=[raw.get(i-2) for i in range(a+1,t+1)]
        dep=[raw.get(i-62) for i in range(a+1,t+1)]
        if None not in inc+dep:
            anchored2[t]=(max((t+2)*U,native[a][0],max(rx for rx,_ in inc+dep)),native[a][1]+(math.fsum(z for _,z in inc)-math.fsum(z for _,z in dep))/60)
    stats['anchors_off_grid']=sum(t%10!=9 for t in native)
    slow={t:(max(r,(t+3)*U),x) for t,(r,x) in anchored.items()}
    for st,(_,w,_,lo,hi) in market.items():
        for source,seq in (('native',native),('rolling',rolling),('anchor',anchored),('anchor2',anchored2)):
            for when,val in ((st,lo),(st+300,hi)):
                if val and when in seq:
                    stats[source+'_official']+=1
                    stats[source+'_dollar']+=int(abs(val-seq[when][1])<=1)
                    stats[source+'_cent']+=int(abs(val-seq[when][1])<=.010001)
            if st in seq and st+300 in seq and w in ('up','down'):
                stats[source+'_tested']+=1
                stats[source+'_correct']+=int(('up' if seq[st+300][1]>=seq[st][1] else 'down')==w)
    def entries(data):return sorted((r,t*U,z) for t,(r,z) in data.items())
    spots=entries(raw)
    def slicer(rows,st):
        return rows[bisect_left(rows,((st-5)*U,)):bisect_right(rows,((st+300)*U,math.inf))]
    end=max(market)+300
    carry[:]=[{k:v for k,v in data.items() if k>=end-125} for data in (raw,native)]
    def lookup(seq,st):return slicer(seq,st)
    return spots,dict(grid=entries(independent),native=entries(native),rolling=entries(rolling),anchor=entries(anchored),anchor2=entries(anchored2),delayed=entries({t:(max(rx,(t+3)*U),price) for t,(rx,price) in rolling.items()})),lookup

def days(root,source,p,trades,reports):
    carry=[{},{}]
    for day in p['days']:
        stats=reports[day]=Counter()
        with tempfile.TemporaryDirectory(dir=root) as local:
            fs=fetch(Path(local),source,day)
            db=duckdb.connect(':memory:',config={'threads':1,'memory_limit':'3GB','preserve_insertion_order':True})
            try:
                begin=epoch(day)
                market=markets(db,fs,begin,stats)
                spots,feeds,lookup=prices(db,fs,market,stats,carry)
                books,td=tick_records(db,fs,market,stats)
                trades.update(td)
                for st,(c,w,rec,_,_) in market.items():
                    yield st*U,(st+300)*U,w,rec,books.get(st,[]),lookup(spots,st),{k:lookup(f,st) for k,f in feeds.items()}
            finally:db.close()
