"""Offline comparison of time-weighted forecasts. PMData historical observations only."""
import bisect,collections,math,statistics
from extract import days, trade_index
U=10**6
eps=1e-8
def obs(feed,t,upto,p):
    i=bisect.bisect_right(feed,(t,math.inf,math.inf))
    seq={}
    for rec,clock,value in feed[:i]:
        if clock<=upto and clock>0 and value>0 and math.isfinite(value):
            seq[clock]=value
    return seq

def asof(seq,stamps,at,gap):
    j=bisect.bisect_right(stamps,at)
    if not j or at-stamps[j-1]>gap*U:return None
    return seq[stamps[j-1]]

def forecast(spots,twaps,st,en,t,p):
    m=obs(twaps,t,t,p)
    a=obs(spots,t,t,p)
    if not m or not a:return None
    mt,at=sorted(m),sorted(a)
    anchor=mt[-1]
    if t-anchor>p['max_age']*U or t-at[-1]>p['max_age']*U:return None
    threshold=asof(m,mt,st,p['max_age'])
    h=(en-anchor)//U
    if not threshold or (en-anchor)%U or h<1 or h>p['span']:return None
    past=[asof(a,at,anchor-j*U,p['max_gap']) for j in range(p['lookback']+1)]
    if any(v is None for v in past):return None
    last=a[at[-1]]
    shifted=sum(past[p['span']-1-i] for i in range(h))
    predicted=m[anchor]+(last*h-shifted)/p['span']
    vol=max(p['min_vol'],math.sqrt(sum((v-w)**2 for v,w in zip(past,past[1:]))/p['lookback']))
    sigma=vol*math.sqrt(h*(h+1)*(2*h+1)/6)/p['span']+p['noise']
    cdf=statistics.NormalDist().cdf
    return cdf((predicted-threshold)/sigma),cdf((last-threshold)/(vol*math.sqrt(h)+p['noise']))

def good(b):
    r,x,bid,ask,bq,aq=b
    return 0<x<=r and 0<bid<ask<1 and min(aq,bq)>0

def offer(b,s):
    return (b[3],b[5]) if s=='up' else (round(1-b[2],6),b[4])

def frames(row,p):
    st,en,w,rec,books,spots,twaps=row
    times=[b[0] for b in books]
    out=[]
    for sec in range(p['first'],p['last']-1,-p['step']):
        t=en-sec*U
        i=bisect.bisect_right(times,t)
        if not i:continue
        b=books[i-1]
        if not good(b) or t-b[1]>p['quote_age']*U:continue
        f=forecast(spots,twaps,st,en,t,p)
        if f is None:continue
        arrivals={}
        for lag in (p['lag'],p['slow']):
            target=t+lag*U
            j=bisect.bisect_left(times,target)
            while j<len(books) and times[j]<=target+p['wait']*U and times[j]<en:
                candidate=books[j]
                if candidate[1]>=target or candidate[1]<=0:
                    if good(candidate):arrivals[lag]=candidate
                    break
                j+=1
        out.append((t,b,f,arrivals))
    return out

def cost(px,q,r):
    return q*px+round(q*r*px*(1-px),5)

class Ledger:
    def __init__(self,p,k,at):
        self.p,self.k,self.at=p,k,at
        self.amt=p['stress']
        self.r=p['old'] if k=='old' else p['fee']
        self.lag=p['slow'] if k in ('slow','fast_slow') else p['lag']
        self.cash=p['cash']
        self.release=0
        self.pref=[]
        self.pnl=[]
        self.lock=None
        self.trace=[]
        self.m=collections.Counter()
    def propose(self,frames):
        p=self.p
        for t,b,f,arrivals in frames:
            z=f[int(self.k=='spot')]
            if self.k=='book':
                z=(b[2]+b[3])/2
            s='up' if z>=.5 else 'down'
            score=max(z,1-z)
            if self.k=='direct' and s!='up':continue
            if score<p['threshold']:continue
            raw,vol=offer(b,s)
            cap=round(raw+p['slip'],6)
            if cap>=1:continue
            if self.k!='book' and score-cost(cap,1,self.r)+eps<p['edge']:continue
            return t,s,score,cap,vol,arrivals
        return None
    def step(self,row,fr):
        p=self.p
        st,en,w,rec,*_=row
        if self.lock:return 'unresolved'
        if not fr:return 'no_frame'
        signal=self.propose(fr)
        if not signal:return 'no_signal'
        t,s,score,cap,vol,arrivals=signal
        self.m['signals']+=1
        if t<=self.release:return 'pending'
        q=max(p['min_qty'],math.floor(self.cash*p['scale']+eps))
        q=min(q,math.floor(vol*p['depth']+eps))
        if q<p['min_qty']:return 'thin'
        while q>=p['min_qty'] and cost(cap,q,self.r)>self.cash*p['fraction']+eps:q-=1
        if q<p['min_qty'] or q*(cap-p['slip'] if self.k=='raw' else cap)+eps<self.amt:return 'budget'
        self.m['attempts']+=1
        b=arrivals.get(self.lag)
        if not b:return 'missing'
        raw,vol=offer(b,s)
        paid=round(raw+p['slip'],6)
        if paid>cap+eps:return 'price'
        if q*paid+eps<self.amt:self.m['cheaper_than_floor']+=1
        if vol*p['depth']+eps<q:return 'depth'
        debit=cost(paid,q,self.r)
        before=self.cash
        assert debit<=before+eps and t<b[0]<en
        self.cash-=debit
        self.m['entered_'+s]+=1
        if w not in ('up','down') or not rec or rec<en:
            self.lock=dict(start=st,cap=cap,t=t//U,side=s,cost=round(debit,6),q=q)
            return 'unknown'
        self.release=max(en+p['release']*U,rec)
        self.cash+=int(w==s)*q
        pnl=self.cash-before
        self.pnl.append(pnl)
        self.pref.append(dict(start=st,cap=cap,t=t//U,side=s,fill_us=b[0],release_us=self.release,score=round(score,6),
                price=paid,q=q,debit=round(debit,6),after=round(self.cash,6),gain=round(pnl,6),
                hours=round((self.release-self.at)/(3600*U),6)))
        return 'positive' if pnl>0 else 'negative'
    def report(self):
        n=self.p['n']
        assert len(self.pnl)+int(self.lock!=None)==self.m['entered_up']+self.m['entered_down']
        return dict(n=len(self.pnl),wins=sum(x>0 for x in self.pnl),liquid=round(self.cash,6),
           first=self.pref,locked=self.lock,net_ex_best=round(sum(self.pnl)-max([0]+self.pnl),6),
           first_ex_best=round(sum(self.pnl[:n])-max([0]+self.pnl[:n]),6),stats=self.m,trace=''.join(self.trace))

def review(root,p):
    profiles=['primary','old','slow','raw','direct','fast','fast_slow']
    d=p['block']*p['perday']
    logs={}
    codes={}
    diag=collections.Counter()
    start=None
    for i,row in enumerate(days(root,p)):
        st,en,w,rec,books,spots,twaps=row
        if start is None:start=st
        assert st==start+i*300*U and en==st+300*U
        diag['markets']+=1
        diag['labeled']+=int(w in ('up','down'))
        diag['book_rows']+=len(books)
        dense=frames(row,{**p,'step':1})
        fr=[x for x in dense if (en-x[0])//U%p['step']==0]
        diag['valid_frames']+=len(fr)
        diag['markets_with_frames']+=int(bool(fr))
        for k in ('all',str(i//d+1)):
            if k not in logs:logs[k]={s:Ledger(p,s,st) for s in profiles}
            for l in logs[k].values():
                tag=l.step(row,dense if l.k.startswith('fast') else fr)
                if tag not in codes:codes[tag]=chr(ord('A')+len(codes))
                l.trace.append(codes[tag])
                l.m[tag]+=1
    assert diag['markets']==len(p['days'])*p['perday']
    idx=trade_index(root,p)
    for log in logs.values():
        for l in log.values():
            for tr in l.pref:
                start=tr['fill_us']
                deadline=start+p['witness']*U
                prints=idx.get((tr['start'],tr['side']),[])
                volume=sum(q for r,clock,px,q in prints if start<=clock<=r<=deadline and px<=tr['cap']+eps)
                tr['volume']=round(volume,4)
                l.m['supported']+=int(volume+eps>=tr['q'])
            l.pref=l.pref[:p['n']]
    return dict(audit=diag,codes=codes,first_us=start,blocks={k:{s:l.report() for s,l in v.items()} for k,v in logs.items()})

def sanity(p):
    assert abs(cost(.5,8,.1)-4.2)<eps
    assert asof({5:4},[5],4,2) is None
    assert not obs([(21,10,1.)],20,20,p)
    assert offer((1,1,.12,.14,50,40),'down')==(.88,50)
    assert offer((1,1,.12,.14,50,40),'up')==(.14,40)
    return dict(guarded=True)
