import milli,duckdb,statistics,hashlib,math,traceback
from collections import Counter
from pathlib import Path
def metric(pairs):
    v=sorted(abs(float(a)-float(b)) for a,b in pairs)
    if not v:return None
    return [len(v),sum(x<=.010001 for x in v),round(v[len(v)//2],5),round(v[int(len(v)*.95)],5)]
def calc(db,files,day,out):
    spot=dict(db.execute("""select exchangeTimestampMs//1000,price from read_parquet(?) where lower(source)='chainlink'""",[files['btc']]).fetchall())
    points={t:(x,y) for t,x,y in db.execute("select epoch_us(ts)//1000000,price,twap_60s from read_parquet(?) where price>0 and twap_60s>0",[files['chainlink_ref']]).fetchall()}
    official=milli.official(milli.epoch(day),Counter())
    opening={t:op for t,(c,w,r,op,cl) in official.items() if op}
    out['spot']={str(k):metric((x,spot[t+k]) for t,(x,y) in points.items() if t+k in spot) for k in range(-12,13)}
    out['boundary']={str(k):metric((b,points[t+k][1]) for t,b in opening.items() if t+k in points) for k in (-20,-10,0,10,20)}
    out['mean']={}
    out['anchor']={}
    for span in (59,60,61):
        means={}
        for t in spot:
            if all(x in spot for x in range(t-span+1,t+1)):means[t]=math.fsum(spot[x] for x in range(t-span+1,t+1))/span
        out['mean'][str(span)]={str(k):metric((b,means[t+k]) for t,b in opening.items() if t+k in means) for k in range(-4,5)}
        if span==60:out['anchor']={str(k):metric((y,means[t+k]) for t,(x,y) in points.items() if t+k in means) for k in range(-12,15)}
    if 'polymarket' not in files:return
    stats=Counter();out['quality']=stats
    market=milli.markets(db,files,milli.epoch(day),stats)
    m,pr=milli.tick_records(db,files,market,stats)
    out['valid_by_t']=[(s,sum(any(0<b<a<1 and aq>0 and bq>0 and 0<=((st+s)*1000000-x)<=1000000 and x<=r<=(st+s)*1000000 for r,x,b,a,bq,aq in rows) for st,rows in m.items())) for s in range(245,286,5)]
    out['changes']=db.execute("""select count(*),count(bidPrice),count(askPrice),countif(bidSize>0),countif(askSize>0),
    countif(bidPrice is not null and askPrice is not null),countif(bestBid=bidPrice),countif(bestAsk=askPrice),countif(bestBid=0),
    countif(bestAsk=0),countif(bestBid>=bestAsk),countif(bestAsk=1),countif(exchangeTimestampMs>receivedTimestampMs)
    from read_parquet(?) where outcome='UP' and eventType='price_change'""",[files['polymarket']]).fetchone()
def run(root,config,source):
    import tempfile
    result={}
    for day in ('2026-12-16','2026-12-20'):
        out=result[day]={}
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            db=duckdb.connect(':memory:',config={'threads':1,'memory_limit':'3GB','preserve_insertion_order':True})
            try:calc(db,milli.fetch(Path(tmp),source,day),day,out)
            except Exception as e:out.update(error=type(e).__name__,where=[t.lineno for t in traceback.extract_tb(e.__traceback__)])
            finally:db.close()
    return result
