"""Chronological offline experiment runner. No trading interface."""
from collections import Counter
import math
import engine as e
from engine import U

class Track(e.Ledger):
    def __init__(self,p,v,start,stop=False):
        super().__init__({**p,**v},'primary',start)
        self.v=v
        if v.get("late"):self.lag=p["slow"]
        self.stop=stop
        self.events=Counter()
        self.tags=[]
        self.closed=None

    def market(self,row,frames):
        if self.lock:return 'unresolved'
        if self.stop and len(self.pref)>=self.p['n']:return 'stopped'
        if not frames:return 'no_frame'
        if self.v['cadence']!='fast' and not any((row[1]-f[0])%(self.p['step']*U)==0 for f in frames):return 'no_frame' 
        p=self.p; v=self.v
        wait=-1;tries=0;last='no_signal'
        for frame in frames:
            t,b,f,arr=frame
            if t<=wait:continue
            grid=(row[1]-t)%(p['step']*U)==0
            if v['cadence']=='normal' and not grid:continue
            if v['cadence']=='again' and not tries and not grid:continue
            if v.get('cooldown') and self.pref and t>self.release and self.pref[-1]['gain']<0 and t<self.release+v['cooldown']*U:
                last='cooldown'
                continue
            picked=self.propose([frame])
            if not picked:continue
            _,s,_,cap,_,_=picked
            w=f[1] if s=='up' else 1-f[1]
            unit=e.cost(cap,1,self.r)
            if cap+e.eps<v.get('min_cap',0) or cap>v.get('max_cap',1)+e.eps:
                if not tries:last='price_band'
                continue
            if ('confirm' in v and w<=v['confirm']) or (tries and 'recheck' in v and w<=v['recheck']) or (
                    v.get('require_margin') and w-unit+e.eps<v.get('margin',p['edge'])):
                self.events['blocked_later' if tries else 'blocked_initial']+=1
                if not tries:last='confirmation'
                continue
            if 'ceiling' in v and t>self.release:
                self.p['scale']=min(v['scale'],v['ceiling']/self.cash) if self.cash>0 else 0
            alternative=False
            if v.get('boundary') and w>=p['threshold'] and w-unit+e.eps>=p['edge']:
                if self.lag in arr and e.offer(arr[self.lag],s)[0]<=cap+e.eps:
                    # Sensitivity only. Charge the full cap on a qualifying arrival.
                    z=list(arr[self.lag])
                    alternative=e.offer(z,s)[0]+p['slip']>cap+e.eps
                    if s=='up':z[3]=round(cap-p['slip'],6)
                    else:z[2]=round(1-cap+p['slip'],6)
                    frame=(t,b,f,{self.lag:tuple(z)})
            last=super().step(row,[frame]);tries+=1
            self.events[last]+=1
            if last in ('positive','negative'):
                tr=self.pref[-1]
                assert tr['t']*U==t and t<tr['fill_us']<row[1]<=tr['release_us']
                if len(self.pref)>1:assert self.pref[-2]['release_us']<t
                assert self.cash>=-e.eps and tr['q']*cap+e.eps>=self.amt
                assert tr['q']>=p['min_qty']
                if not p['scale']:assert tr['q']==p['min_qty']
                if 'ceiling' in v:assert tr['q']<=v['ceiling']
                if tries>1 and 'recheck' in v:assert w>v['recheck']
                tr.update(try_n=tries,spot=round(w,6),boundary=alternative)
                if v['cadence']=='normal' or (v['cadence']=='again' and tries==1):assert grid
                if v.get('cooldown') and len(self.pref)>=2 and self.pref[-2]['gain']<0:assert t>=self.pref[-2]['release_us']+v['cooldown']*U
                assert tr['debit']<=(tr['after']-tr['gain'])*p['fraction']+.00001
                if tries>1:self.events['recovered']+=1
                return last
            if not v.get('retry'):return last
            if last in ('price','depth'):wait=arr[self.lag][0]
            elif last in ('thin','budget','pending'):wait=t
            else:return last
        return last

    def totals(self,hours):
        limit=self.at+hours*3600*U
        done=[z for z in self.pref if z['release_us']<=limit]
        open_=[z for z in self.pref if z['fill_us']<=limit<z['release_us']]
        settled=done[-1]['after'] if done else self.p['cash']
        debit=sum(z['debit'] for z in open_)
        unresolved=bool(self.lock and self.lock['t']*U<=limit)
        if unresolved:debit+=self.lock['cost']
        assert len(open_)+unresolved<=1
        return dict(n=len(done),balance=settled,free=round(settled-debit,6),pending=len(open_)+int(unresolved),
                    wins=sum(z['gain']>0 for z in done),recovered=sum(z['try_n']>1 for z in done))

    def summarize(self,prints,detail,hours):
        n=self.p['n'];first=self.pref[:n];initial=self.p['cash']
        for tr in self.pref:
            a=tr['fill_us']
            qty=sum(vol for r,x,px,vol in prints.get((tr['start'],tr['side']),[])
                    if a<=x<=r<=a+self.p['witness']*U and px<=tr['cap']+e.eps)
            tr['volume']=round(qty,4)
            tr['supported']=qty+e.eps>=tr['q']
        tenth=first[-1] if len(first)==n else None
        s=dict(target=bool(tenth and tenth['release_us']<=self.at+48*3600*U and tenth['after']>initial),
               first_hours=tenth['hours'] if tenth else None,first_cash=tenth['after'] if tenth else None,
               first_wins=sum(z['gain']>0 for z in first),
               first_supported=sum(z['supported'] for z in first),ex_best=self.report()['first_ex_best'] if tenth else None,
               h48=self.totals(48),horizon=self.totals(hours),locked=bool(self.lock))
        if detail:
            s.update(start_us=self.at,h24=self.totals(24),trades=self.pref,counts=dict(Counter(self.tags)),
                first48=dict(Counter(self.tags[:576])),events=dict(self.events),signals=dict(self.m),
                initial=initial,unresolved=self.lock,after_last=round(self.cash,6))
        return s

def replay(root,source,p,stats):
    import milli, race
    trades={};obs={};runs={}
    validity=[];raw_stats=Counter()
    begin=milli.epoch(p['days'][0])*U
    for name in ('anchor','rolling','delayed','intersection'):
        obs[name]=Counter()
        runs[name]={}
        for offset in ([0,6,12,18,24] if name=='rolling' else [0]):
            start=begin+offset*3600*U
            group=runs[name][offset]={}
            for k,v in p['profiles'].items():
                group[k]=(Track(p,v,start),Track(p,v,start,True))
    for i,item in enumerate(race.days(root,source,p,trades,stats)):
        st,en,w,rec,book,spots,feeds=item
        assert st==begin+i*300*U and en==st+300*U
        common={}
        missing=int(not book)+2*int(not rec or w not in ('up','down'))
        secs={x//U for r,x,v in spots if st<=x<en}
        raw_stats['slot_seconds']+=len(secs)
        raw_stats['spot_markets']+=int(bool(secs))
        raw_stats['spot_full_slots']+=int(len(secs)==300)
        missing+=4*int(len(secs)!=300)
        raw_stats['resolved']+=int(bool(rec and w in ('up','down')))
        raw_stats['witness_markets']+=int(any(trades.get((st,s)) for s in ('up','down')))
        raw_stats['uncrossed']+=int(any(e.good(b) for b in book))
        for name in ('rolling','anchor','delayed','intersection'):
            seq=feeds[name if name!='intersection' else 'anchor']
            row=(st,en,w,rec,book,spots,seq)
            if name=='intersection':
                valid={f[0] for f in common['rolling']}
                frames=[f for f in common['anchor'] if f[0] in valid]
            else:
                frames=e.frames(row,{**p,'step':1})
                common[name]=frames
            if name=='rolling':
                missing+=8*int(not frames)
                validity.append(missing)
                raw_stats['opening']+=int(any(st-p['max_age']*U<=t<=st for r,t,y in seq))
                raw_stats['with_arrival']+=int(any(p['lag'] in f[3] for f in frames))
            o=obs[name];o['markets']+=1;o['before48' if i<576 else 'after48']+=int(bool(frames))
            o['labels']+=int(w in ('up','down'));o['book']+=int(bool(book));o['valid']+=int(bool(frames));o['frames']+=len(frames)
            for offset,group in runs[name].items():
                if i<offset*12 or (offset and i>=(offset+48)*12):continue
                for pair in group.values():
                    for m in pair:m.tags.append(m.market(row,frames))
    assert i==863
    codes={};out={}
    for name,shifts in runs.items():
        for offset,g in shifts.items():
            key=name if not offset else 'shift'+str(offset)
            results=out[key]={}
            for k,(m,halt) in g.items():
                assert halt.pref==m.pref[:p['n']]
                assert len(halt.tags)==len(m.tags)==(576 if offset else 864)
                detailed=True
                z=m.summarize(trades,detailed,48 if offset else 72)
                z['stop48']=halt.totals(48)
                z['stop_end']=halt.totals(48 if offset else 72)
                assert z['target']==(z['stop48']['n']==p['n'] and z['stop48']['free']>p['cash'])
                if detailed:
                    assert z['stop_end']['n']<=p['n']
                    for tag in m.tags:codes.setdefault(tag,chr(65+len(codes)))
                    z['trace']=''.join(codes[tag] for tag in m.tags)
                else:
                    z={x:z[x] for x in ('first_cash','first_hours','first_supported','target','stop48','horizon','ex_best')}
                results[k]=z
    coverage={}
    for delta in (0,6,12,18,24):
        v=validity[delta*12:delta*12+576]
        assert len(v)==576
        coverage[str(delta)]=[sum(not(a&mask) for a in v) for mask in (1,2,4,8)]
    return dict(blocks=out,codes=codes,observations=obs,quality=stats,matched_prefix=True,raw_stats=raw_stats,
            coverage=coverage,validity=''.join(format(x,'x') for x in validity),complete=not any(validity))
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
