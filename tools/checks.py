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
        wide=e.frames(row,{**p,'last':p['tail_end']})
        base=[x for x in wide if x[0]<=en-p['last']*U]
        assert base==e.frames(row,p)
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

def run(root,config):
    import hashlib
    from pathlib import Path
    assert hashlib.sha256(Path(e.__file__).read_bytes()).hexdigest()==config['sha']
    result={}
    for name in config['keys']:
        p={**config['base'],'days':config['base']['days_by_key'][name]}
        folder=root/name
        if name=='dec21':
            import milli
            try:trades=milli.index_prints(folder)
            except Exception as ex:
                result['print_error']=type(ex).__name__
                trades=None
            for tag,fn in [('events',milli.days),('bars',milli.bars)]:
                try:out=walk(fn(folder,p),p,trades,True)
                except Exception as exc:
                    import traceback
                    out=dict(error=type(exc).__name__,locations=[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)])
                    if type(exc).__module__ in ('_duckdb','duckdb'):out.update(sql=str(exc).splitlines()[0][:200])
                result[tag]=out
        else:
            if name=='oct01':import extract as lib
            else:import adapter as lib
            try:
                result[name]=walk(lib.days(folder,p),p,lib.trade_index(folder,p) if hasattr(lib,'trade_index') else None)
            except Exception as exc:
                import traceback
                result[name]=dict(error=type(exc).__name__,locations=[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)])
            result[name]['source_details']=dict(getattr(lib,'AUDIT',{}))
    return result
