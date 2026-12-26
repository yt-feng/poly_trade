"""Chronological comparisons around an immutable offline event processor."""
from collections import Counter
from datetime import date
import math,json
import engine as e
from engine import U

class Variant(e.Ledger):
    def __init__(self,p,name,start):
        super().__init__(p,'slow' if name in ('slow','retry_slow') else 'primary',start)
        self.mode=name
        self.events=Counter()
        self.attempts=0
        self.tags=[]

    def one_market(self,row,fr,negative):
        # Do not inspect the arrival of a later signal while evaluating an earlier one.
        if self.lock:return 'unresolved'
        if not fr:return 'no_frame'
        if self.mode in ('primary','slow','tail'):
            return super().step(row,fr)
        if self.mode=='two_books':
            bytime={q[0]:q for q in negative}
            picked=self.propose(fr)
            if not picked or picked[1]=='up':return super().step(row,fr)
            t=picked[0]
            if t not in bytime:return 'missing_direct'
            next_frame=bytime[t]
            if self.propose([next_frame]) is None:return 'direct_limit'
            return super().step(row,[next_frame])
        if self.mode=='bounded':
            revised=[]
            for t,b,f,a in fr:
                z=f[0]
                s='up' if z>=.5 else 'down'
                limit=round(e.offer(b,s)[0]+self.p['slip'],6)
                cp=dict(a)
                if self.lag in cp:
                    frame=cp[self.lag]
                    raw=e.offer(frame,s)[0]
                    if raw<=limit and raw+self.p['slip']>limit:
                        w=list(frame)
                        if s=='up':w[3]=limit-self.p['slip']
                        else:w[2]=1-(limit-self.p['slip'])
                        cp[self.lag]=tuple(w)
                revised.append((t,b,f,cp))
            return super().step(row,revised)
        assert self.mode in ('retry','retry_slow','combo')
        wait=-1
        tries=0
        last='no_signal'
        for frame in fr:
            t=frame[0]
            if t<=wait:continue
            if self.propose([frame]) is None:continue
            last=super().step(row,[frame])
            tries+=1
            self.events['trigger_'+last]+=1
            if last in ('price','depth'):
                wait=frame[3][self.lag][0]
            elif last in ('thin','budget','pending'):
                wait=t
            else:
                if tries>1 and last in ('positive','negative','unknown'):
                    self.events['recovered_entries']+=1
                return last
        return last

    def tick(self,row,base,wide,negative):
        before=len(self.pnl)
        tag=self.one_market(row,wide if self.mode in ('tail','combo') else base,negative)
        self.tags.append(tag)
        if len(self.pnl)>before:
            z=self.pref[-1]
            if len(self.pref)>1:assert self.pref[-2]['release_us']<z['t']*U
            assert z['t']*U<z['fill_us']<row[1]<=z['release_us']
            assert z['q']*z['cap']+1e-7>=self.amt and z['q']>=self.p['min_qty']
            assert self.cash>=-1e-7

    def emit(self,codes,trades,detail):
        p=self.p
        z=self.report()
        assert len(self.tags)>0
        n=p['n']
        first=self.pref[:n]
        full=len(first)==n
        support=0
        for tr in self.pref:
            if trades is not None:
                a=tr['fill_us']
                vol=sum(vol for t,x,px,vol in trades.get((tr['start'],tr['side']),[])
                        if a<=x<=t<=a+p['witness']*U and px<=tr['cap']+e.eps)
                tr['volume']=round(vol,4)
                support+=int(vol+e.eps>=tr['q'])
        for tag in self.tags:
            if tag not in codes:codes[tag]=chr(65+len(codes))
        z.update(trace=''.join(codes[tag] for tag in self.tags),windows=len(self.tags),
                 market_counts=dict(Counter(self.tags)),events=self.events,
                 first_cash=first[-1]['after'] if full else None,
                 first_hours=first[-1]['hours'] if full else None,
                 success=full and first[-1]['after']>p['cash'],
                 first_wins=sum(x['gain']>0 for x in first),supported=support if trades is not None else None,
                 start_us=self.at,first=first if detail else [])
        return z

def walk(data,p,trades,dual=False):
    profiles=['primary','retry','tail','combo','bounded','slow','retry_slow']
    if dual:profiles+=['two_books']
    timelines={}
    per=p['perday']
    total=len(p['days'])*per
    for i in range(len(p['days'])):timelines['day'+str(i+1)]=(i*per,(i+1)*per)
    if total>per:
        for h in p['shifts']:
            lo=h*per//24
            if lo>=total:continue
            if total-lo!=per:timelines['start'+str(h)]=(lo,total)
            end=lo+p['matched_hours']*per//24
            if end<total:timelines['equal'+str(h)]=(lo,end)
    sets={key:{} for key in timelines}
    audit=Counter()
    start=(date.fromisoformat(p['days'][0])-date(1970,1,1)).days*86400*U
    for i,item in enumerate(data):
        row=item[:7]
        st,en,label,rec,book,spots,twaps=row
        assert st==start+i*300*U and en-st==300*U
        audit['markets']+=1
        audit['labeled']+=int(label in ('up','down'))
        audit['resolved_time']+=int(bool(rec and rec>=en))
        audit['book']+=int(bool(book))
        audit['feeds']+=int(bool(spots and twaps))
        assert all(all(a[0]<=b[0] for a,b in zip(seq,seq[1:])) for seq in (book,spots,twaps))
        wide=e.frames(row[:7],{**p,'last':p['tail_end']})
        base=[x for x in wide if x[0]<=en-p['last']*U]
        assert base==e.frames(row[:7],p)
        neg=[]
        if dual:
            negbook=[(r,x,round(1-a,6),round(1-b,6),aq,bq) if 0<b<a<1 else (r,x,0.,0.,0.,0.)
                     for r,x,b,a,bq,aq in item[7]]
            neg=e.frames((st,en,label,rec,negbook,spots,twaps),p)
        audit['decision_frames']+=len(base)
        audit['usable_markets']+=int(bool(base))
        for name,(lo,hi) in timelines.items():
            if lo<=i<hi:
                current=sets[name]
                if not current:
                    for method in profiles:current[method]=Variant(p,method,st)
                for acct in current.values():acct.tick(row,base,wide,neg)
    assert audit['markets']==total
    codes={}
    out={}
    for name,g in sets.items():
        out[name]={k:t.emit(codes,trades,name in ('day1','day2','day3','start0') and
                       (k in ('primary','retry','combo','two_books','tail','bounded') or len(t.pnl)>=p['n'])) for k,t in g.items()}
    return dict(audit=audit,codes=codes,blocks=out)


class Gate(Variant):
    def __init__(self,p,name,start):
        super().__init__(p,name,start)
    def one_market(self,row,fr,negative):
        if self.mode in ('primary','retry','bounded'):return super().one_market(row,fr,negative)
        if self.lock:return 'unresolved'
        if not fr:return 'no_frame'
        wait=-1;last='no_signal'
        for frame in fr:
            t,b,f,arr=frame
            if t<=wait:continue
            picked=self.propose([frame])
            if not picked:continue
            _,s,_,cap,_,_=picked
            score=f[1] if s=='up' else 1-f[1]
            if score>=self.p['threshold'] and score-e.cost(cap,1,self.r)+e.eps>=self.p['edge']:
                lag=self.lag
                if lag in arr and e.offer(arr[lag],s)[0]<=cap+e.eps:
                    z=list(arr[lag])
                    if s=='up':z[3]=round(cap-self.p['slip'],6)
                    else:z[2]=round(1-cap+self.p['slip'],6)
                    frame=(t,b,f,{lag:tuple(z)})
            last=super(Variant,self).step(row,[frame])
            if self.mode=='spot_gate' or last not in ('price','depth','thin','budget','pending'):break
            wait=arr[self.lag][0] if last in ('price','depth') else t
        return last

def witness(trades,st,s,at,cap):
    return round(sum(q for r,x,px,q in trades.get((st,s),[]) if at<=x<=r<=at+U and px<=cap+e.eps),4)

def rejected(row,base,acc,trades,idx):
    p=acc.p
    t,s,score,cap,vol,arr=acc.propose(base)
    b=arr[acc.lag]
    q=min(max(p['min_qty'],math.floor(acc.cash*p['scale']+e.eps)),math.floor(vol*p['depth']+e.eps))
    while e.cost(cap,q,acc.r)>acc.cash*p['fraction']+e.eps:q-=1
    assert q>=p['min_qty'] and cap*q>=acc.amt-e.eps
    label=row[2]
    win=label==s
    raw,depth=e.offer(b,s)
    assert raw+p['slip']>cap+e.eps
    ft=next(f for f in base if f[0]==t)
    spot=ft[2][1] if s=='up' else 1-ft[2][1]
    byclock=[]
    for lag in (1,2,3,4,5):
        tick=e.frames(row[:7],{**p,'first':(row[1]-t)//U,'last':(row[1]-t)//U,'lag':lag})[0][3].get(lag)
        if tick:
            x,size=e.offer(tick,s)
            byclock.append(dict(lag=lag,raw=x,vol=size,at=tick[0],enough=size*p['depth']+e.eps>=q,inside=x<=cap+e.eps,
              strict=x+p['slip']<=cap+e.eps,support=witness(trades,row[0],s,tick[0],cap)))
    if s=='up':direct=b
    else:
        direct=None
        for z in row[7]:
            if z[0]<t+U:continue
            if z[0]>t+2*U:break
            if z[1]>=t+U or z[1]<=0:
                if e.good(z):direct=z
                break
    ok=depth*p['depth']+e.eps>=q
    support=witness(trades,row[0],s,b[0],cap)
    tag='over' if raw>cap+e.eps else 'thin' if not ok else 'edge'
    pnl=round(q*int(win)-e.cost(cap,q,acc.r),6)
    return dict(index=idx,st=row[0],t=t//U,left=(row[1]-t)//U,side=s,won=win,label=label,cap=cap,signal=round(score,6),spot=round(spot,6),
        planned=q,available=round(acc.cash,6),decision_volume=vol,raw=raw,volume=depth,arrival=b[0],fee_at_cap=round(e.cost(cap,q,acc.r)-cap*q,5),
        direct_ask=direct[3] if direct else None,direct_size=direct[5] if direct else None,reason=tag,if_paid_cap=pnl,public_volume=support,
        observed=support+e.eps>=q,checks=byclock,strict_return=next((o['lag'] for o in byclock if o['strict'] and o['enough']),None))

def inspect(root):
    import duckdb
    db=duckdb.connect(':memory:',config={'memory_limit':'2GB','threads':2})
    d='2026-12-23.parquet'
    h=root/'probe'
    out={}
    try:
        out['btc']=db.execute('select source,count(*),min(exchangeTimestampMs),max(exchangeTimestampMs),count(distinct receivedTimestampMs) from read_parquet(?) group by 1',[str(h/'btc'/d)]).fetchall()
        out['schema']=[(x[0],x[1][:60]) for x in db.execute("describe select * from read_parquet(?)",[str(h/'polymarket'/d)]).fetchall()]
        out['book']=db.execute('''select eventType,outcome,count(*),count(distinct tokenId),count(bidSize),count(askSize),
          count(exchangeTimestampMs),count(receivedTimestampMs),count(distinct conditionId),
          countif(receivedTimestampMs%300000>=245000) from read_parquet(?) where eventType='book' group by 1,2''',[str(h/'polymarket'/d)]).fetchall()
        out['oracle']=db.execute("""with spot as (
           select exchangeTimestampMs//1000 as t,arg_min(price,receivedTimestampMs) as px,min(receivedTimestampMs) as r
           from read_parquet(?) where lower(source)='chainlink' and price>0 and receivedTimestampMs>0 group by 1),
        tw as (select t,r,px,avg(px) over w as a,avg(px) over u as b,count(*) over w as n,count(*) over u as m from spot
           window w as (order by t range between 59 preceding and current row),u as (order by t range between 60 preceding and 1 preceding))
        select count(*),countif(abs(px-spot_or_oracle_price)<0.01),countif(n=60),countif(n=60 and abs(a-twap_60s)<0.01),
               countif(m=60 and abs(b-twap_60s)<0.01),median(abs(a-twap_60s)),median(r-t*1000),
               countif(n=60 and abs(a-twap_60s)<0.0001),countif(r<t*1000)
         from tw join read_parquet(?) on ts_s=t""",[str(h/'btc'/d),str(root/'dec21'/'data'/'oracle_prices'/d)]).fetchone()
    except Exception as ex:
        out['error']=[type(ex).__name__,str(ex).splitlines()[0][:140]]
    finally:db.close()
    return out

def run(root,config):
    import hashlib,milli
    from pathlib import Path
    assert hashlib.sha256(Path(e.__file__).read_bytes()).hexdigest()==config['sha']
    p={**config['base'],'days':config['base']['days_by_key']['dec21']}
    path=root/'dec21'
    trades=milli.index_prints(path)
    missed=[]
    shifts={'main':(0,864),'window0':(0,576),'window12':(144,720),'window24':(288,864)}
    groups={key:{} for key in shifts}
    for i,row in enumerate(milli.days(path,p)):
        fr=e.frames(row[:7],p)
        for name,(lo,hi) in shifts.items():
            if not lo<=i<hi:continue
            g=groups[name]
            if not g:
                for m in ['primary','retry','bounded','spot_gate','spot_retry']:g[m]=Gate(p,m,row[0])
            for s,acct in g.items():
                acct.tick(row,fr,fr,[])
                if name=='main' and s=='primary' and acct.tags[-1]=='price':
                    missed.append(rejected(row,fr,acct,trades,i))
    codes={}
    report={name:{s:a.emit(codes,trades,True) for s,a in g.items()} for name,g in groups.items()}
    return dict(blocks=report,codes=codes,rejects=missed,probe=inspect(root))
