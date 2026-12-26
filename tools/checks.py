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

class Gate(Variant):
    def __init__(self,p,name,start):
        super().__init__(p,name,start)
    def one_market(self,row,fr,negative):
        if self.mode=='guard':
            # A separate exploratory comparison. An offer must also be
            # covered by the spot model at the time of decision.
            if not fr:return 'no_frame'
            seen=[]
            for q in fr:
                signal=self.propose([q])
                if signal:
                    _,side,_,cap,_,_=signal
                    w=q[2][1] if side=='up' else 1-q[2][1]
                    if w+e.eps>=e.cost(cap,1,self.r):seen.append(q)
            if not seen:return 'no_signal'
            self.mode='retry'
            try:return super().one_market(row,seen,negative)
            finally:self.mode='guard'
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

def replay(root,source,p,stats):
    import milli
    trades={}
    shifts={'full':(0,864),'hours48':(0,576),'shift12':(144,720),'shift24':(288,864)}
    ledgers={k:{s:{} for s in shifts} for k in ('anchor','rolling','native','anchor2','delayed')}
    observations={k:Counter() for k in ledgers}
    begin=milli.epoch(p['days'][0])*U
    for i,item in enumerate(milli.days(root,source,p,trades,stats)):
        st,en,w,rec,book,spots,feeds=item
        assert st==begin+i*300*U and en==st+300*U
        for name,seq in feeds.items():
            row=(st,en,w,rec,book,spots,seq)
            frames=e.frames(row,p)
            obs=observations[name]
            obs['after48' if i>=576 else 'before48']+=int(bool(frames));obs['markets']+=1;obs['labels']+=int(w in ('up','down'));obs['book']+=int(bool(book));obs['spot']+=int(bool(spots))
            obs['twap']+=int(bool(seq));obs['valid']+=int(bool(frames));obs['frames']+=len(frames)
            for tag,(lo,hi) in shifts.items():
                if not lo<=i<hi:continue
                g=ledgers[name][tag]
                methods=['primary','retry']+(['bounded','spot_gate','spot_retry','guard'] if name=='anchor' else [])
                if not g:
                    for k in methods:g[k]=Gate(p,k,st)
                for m in g.values():m.tick(row,frames,frames,[])
    codes={}
    assert i==863
    def summarize(m):
        z=m.emit(codes,trades,True)
        z.update(released=sum(t['hours']<=len(m.tags)/12+1e-8 for t in m.pref),
          by24=sum(t['hours']<=24+1e-8 for t in m.pref),by48=sum(t['hours']<=48+1e-8 for t in m.pref),
          on_target=bool(z['success'] and z['first_hours']<=48),
          first_supported=sum(t.get('volume',0)+e.eps>=t['q'] for t in m.pref[:10]),
          last=m.pref[-1] if m.pref else None)
        return z
    blocks={k:{s:{x:summarize(m) for x,m in g.items()} for s,g in shifts0.items()} for k,shifts0 in ledgers.items()}
    return dict(blocks=blocks,codes=codes,observations=observations,quality=stats)

def run(root,config,source):
    import hashlib,traceback
    from pathlib import Path
    assert hashlib.sha256(Path(e.__file__).read_bytes()).hexdigest()==config['sha']
    result={}
    for key,days in config['base']['windows'].items():
        p={**config['base'],'days':days}
        stats={}
        try:result[key]=replay(root,source,p,stats)
        except Exception as exc:
            result[key]=dict(error=type(exc).__name__,diagnostic=str(exc).splitlines()[0][:180] if str(exc) and 'https' not in str(exc) else None,
                quality=stats,locations=[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)])
    return result
