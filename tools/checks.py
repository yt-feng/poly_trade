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
        if self.lock:return 'unresolved'
        if not fr:return 'no_frame'
        if self.mode in ('lag2','lag3','end_second'):
            return super().step(row,fr)
        picked=self.propose(fr)
        if not picked:return 'no_signal'
        t,side,score,cap,vol,arrivals=picked
        if self.mode=='second':
            tag=super().step(row,fr)
            if tag not in ('price','depth'):return tag
            self.events['explicit_reject']+=1
            second=(arrivals[self.lag][0]//U+1)*U
            frames=[f for f in negative if f[0]==second]
            following=self.propose(frames)
            if not following or following[1]!=side or following[3]>cap+e.eps:return tag
            self.events['second_signal']+=1
            tag=super().step(row,frames)
            self.events['second_'+tag]+=1
            return tag
        assert self.mode in ('strict_max','bounded_max')
        frame=next(f for f in fr if f[0]==t)
        if self.lag not in arrivals:return super().step(row,[frame])
        w=list(arrivals[self.lag])
        raw=e.offer(w,side)[0]
        if raw+(self.p['slip'] if self.mode=='strict_max' else 0)>cap+e.eps:
            return super().step(row,[frame])
        if side=='up':w[3]=cap-self.p['slip']
        else:w[2]=round(1-cap+self.p['slip'],6)
        return super().step(row,[(t,frame[1],frame[2],{self.lag:tuple(w)})])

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
                 released_in_period=sum(t['release_us']<=self.at+len(self.tags)*300*U for t in self.pref),
                 first_supported=sum(t.get('volume',0)+e.eps>=t['q'] for t in first),
                 last_release=self.pref[-1]['release_us'] if self.pref else None,
                 first_cash=first[-1]['after'] if full else None,
                 first_hours=first[-1]['hours'] if full else None,
                 success=full and first[-1]['after']>p['cash'],
                 first_wins=sum(x['gain']>0 for x in first),supported=support if trades is not None else None,
                 start_us=self.at,first=first if detail else [])
        return z

def walk(data,p,trades,dual=False):
    profiles=['second','lag2','lag3','bounded_max','strict_max','end_second']
    params={k:{**p,'lag':{'lag2':2,'lag3':3}.get(k,1)} for k in profiles}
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
    info=oracle_stats(p) if dual else None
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
        base=e.frames(row,p)
        bymethod={'second':base,'bounded_max':base,'strict_max':base}
        for k in ('lag2','lag3'):bymethod[k]=e.frames(row,params[k])
        dense=e.frames(row,{**p,'step':1}) if base else []
        def snap(rows):return sorted((max(r,x+U),x,v) for r,x,v in rows)
        bymethod['end_second']=e.frames((st,en,label,rec,book,snap(spots),snap(twaps)),p)
        if dual and base:
            seq=e.obs(twaps,base[0][0],st,p)
            price=e.asof(seq,sorted(seq),st,p['max_age'])
            official=info[0].get(st)
            if official and price:
                audit['open_compared']+=1
                audit['open_close_cent']+=int(abs(float(official)-float(price))<=0.010001)
                audit['open_exact_second']+=int(st in seq)
        audit['decision_frames']+=len(base)
        audit['usable_markets']+=int(bool(base))
        for name,(lo,hi) in timelines.items():
            if lo<=i<hi:
                current=sets[name]
                if not current:
                    for method in profiles:current[method]=Variant(params[method],method,st)
                for k,acct in current.items():acct.tick(row,bymethod[k],None,dense)
    assert audit['markets']==total
    codes={}
    out={}
    for name,g in sets.items():
        out[name]={k:t.emit(codes,trades,True) for k,t in g.items()}
    return dict(audit=audit,codes=codes,blocks=out,feed=info[1] if info else {})

def oracle_stats(p):
    import duckdb
    from pathlib import Path
    targets={}
    stats={}
    db=duckdb.connect(':memory:',config={'threads':1,'memory_limit':'512MB'})
    for day in p['days']:
        path=Path(p['root'])/'data'
        for st,px in db.execute("select open_ts_ms*1000, price_to_beat from read_parquet(?)",[str(path/'markets'/(day+'.parquet'))]).fetchall():
            targets[st]=px
        sql="""select count(*) as all_rows,
            countif(recv_ts_ns is null or recv_ts_ns<=0) as no_receive,
            countif(is_carried_forward) as carried,
            countif(spot_or_oracle_price is null or spot_or_oracle_price<=0) as no_spot,
            countif(twap_60s is null or twap_60s<=0) as no_twap,
            countif(recv_ts_ns>0 and recv_ts_ns<ts_s*1000000000) as early,
            countif(recv_ts_ns>=(ts_s+3)*1000000000) as over_3s,
            countif(recv_ts_ns>0 and not coalesce(is_carried_forward,false) and spot_or_oracle_price>0 and twap_60s>0) as kept,
            count(distinct recv_ts_ns//1000000000) filter(where recv_ts_ns>0) as seconds_recv
            from read_parquet(?)"""
        curr=db.execute(sql,[str(path/'oracle_prices'/(day+'.parquet'))])
        stats[day]={k[0]:v for k,v in zip(curr.description,curr.fetchone())}
    db.close()
    return targets,stats

def run(root,config):
    import hashlib,traceback
    from pathlib import Path
    assert hashlib.sha256(Path(e.__file__).read_bytes()).hexdigest()==config['sha']
    result={}
    for name in config['keys']:
        folder=root/name
        p={**config['base'],'days':config['base']['days_by_key'][name],'root':str(folder)}
        try:
            if name=='dec21':
                import milli
                result['events']=walk(milli.days(folder,p),p,milli.index_prints(folder),True)
            else:
                import adapter
                result[name]=walk(adapter.days(folder,p),p,adapter.trade_index(folder,p))
        except Exception as exc:
            z=dict(error=type(exc).__name__,locations=[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)])
            if type(exc).__module__ in ('_duckdb','duckdb'):z.update(sql=str(exc).splitlines()[0][:200])
            result[name]=z
    return result
