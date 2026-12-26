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
        if self.mode in ('half','reference'):
            return super().step(row,fr)
        if self.mode=='half_retry':
            wait=-1
            last='no_signal'
            for frame in fr:
                t=frame[0]
                if t<=wait or self.propose([frame]) is None:continue
                last=super().step(row,[frame])
                self.events['trigger_'+last]+=1
                if last in ('price','depth'):wait=frame[3][self.lag][0]
                elif last in ('thin','budget','pending'):wait=t
                else:return last
            return last
        picked=self.propose(fr)
        if not picked:return 'no_signal'
        t,side,score,cap,vol,arrivals=picked
        assert self.mode=='half_max'
        frame=next(f for f in fr if f[0]==t)
        if self.lag not in arrivals:return super().step(row,[frame])
        w=list(arrivals[self.lag])
        raw=e.offer(w,side)[0]
        if raw+self.p['slip']>cap+e.eps:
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
    profiles=['half','half_retry','half_max','reference']
    params={k:{**p,'lag':1 if k=='reference' else 0.5} for k in profiles}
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
        base=e.frames(row,p)
        quick=e.frames(row,params['half'])
        assert [f[:3] for f in base]==[f[:3] for f in quick]
        bymethod={x:(base if x=='reference' else quick) for x in profiles}
        dense=[]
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
    return dict(audit=audit,codes=codes,blocks=out)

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
