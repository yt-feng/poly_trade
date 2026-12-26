"""Causal, event-time aligned moving averages. Independent of order sizing."""
import math,statistics
from bisect import bisect_left,bisect_right
import engine as e
U=e.U
norm=statistics.NormalDist().cdf
def averages(raw,start,end):
    out={}
    for t in range(start-3,end):
        seq=[raw.get(s) for s in range(t-62,t-2)]
        if None in seq:continue
        out[t]=(max((t+2)*U,max(r for r,_ in seq)),math.fsum(v for _,v in seq)/60)
    return out

def heavy(z):
    # Student t, 4 degrees of freedom, same scale, no fit.
    v=z/math.sqrt(4+z*z)
    return .5+.75*v-.25*v**3

def advance(a,mean,anchor,en,last,actual=True):
    h=(en-anchor)//U
    outgoing=[a.get(anchor-(62-i)*U) for i in range(h)]
    if None in outgoing:return None
    incoming=[a.get(anchor+(i-2)*U,last) if actual else last for i in range(h)]
    return mean+(math.fsum(incoming)-math.fsum(outgoing))/60

def direct(a,en,last):
    known=max(a)
    seq=[a.get(t) if t<=known else last for t in range(en-62*U,en-2*U,U)]
    if None in seq:return None
    return math.fsum(seq)/60

def mass(h,span):
    # Each innovation can affect at most span prices of the final average.
    r=min(h,span)
    return r*(r+1)*(2*r+1)/6+max(h-span,0)*span**2

def nowcast(spots,means,st,en,t,p):
    m=e.obs(means,t,t,p)
    a=e.obs(spots,t,t,p)
    if not m or not a:return {}
    mt,at=sorted(m),sorted(a)
    threshold=e.asof(m,mt,st,p['max_age'])
    if not threshold or t-at[-1]>p['max_age']*U:return {}
    last=a[at[-1]];anchor=mt[-1];res={}
    def put(name,pred,when,bar,h):
        if pred is None:return
        past=[e.asof(a,at,when-j*U,p['max_gap']) for j in range(p['lookback']+1)]
        if None in past:return
        vol=max(p['min_vol'],math.sqrt(sum((v-w)**2 for v,w in zip(past,past[1:]))/p['lookback']))
        sigma=vol*math.sqrt(mass(h,p['span']))/p['span']+p['noise']
        z=(pred-bar)/sigma
        spot=norm((last-bar)/(vol*math.sqrt(h)+p['noise']))
        res[name]=(norm(z),spot)
        if name=='direct':res['heavy']=(heavy(z),spot)
    h=(en-anchor)//U
    if t-anchor<=p['max_age']*U and 1<=h<=60:
        drop=advance(a,m[anchor],anchor,en,last,False)
        clock=advance(a,m[anchor],anchor,en,last,True)
        put('drop',drop,anchor,threshold,h)
        put('clock',clock,anchor,threshold,h)
        if st in m:put('exact',clock,anchor,m[st],h)
    if st in m:
        pred=direct(a,en,last);remaining=max(0,(en-at[-1])//U-3)
        put('direct',pred,at[-1],m[st],remaining)
    return res

def views(item,p):
    st,en,w,rec,book,spots,feeds=item
    q={**p,'step':1}
    row=(st,en,w,rec,book,spots,feeds['rolling'])
    old=[]
    grid=(*row[:-1],feeds['grid'])
    base=[]
    res={'legacy':old,'grid':base}
    for name in ['drop','clock','exact','direct','heavy','wide','wideheavy','wideclock']:res[name]=[]
    times=[b[0] for b in book]
    for sec in range(p['first'],p['newlast']-1,-1):
        t=en-sec*U
        j=bisect_right(times,t)-1
        if j<0:continue
        b=book[j]
        if not e.good(b) or t-b[1]>p['quote_age']*U:continue
        scores=nowcast(spots,feeds['grid'],st,en,t,p)
        if not scores:continue
        arrivals={}
        for lag in (p['lag'],p['slow']):
            target=t+lag*U
            k=bisect_left(times,target)
            while k<len(book) and times[k]<=target+p['wait']*U and times[k]<en:
                op=book[k]
                if op[1]>=target or op[1]<=0:
                    if e.good(op):arrivals[lag]=op
                    break
                k+=1
        for key,f in scores.items():
            frame=(t,b,f,arrivals)
            if sec>=p['last']:res[key].append(frame)
            if key in ('direct','heavy','clock'):res[{'direct':'wide','heavy':'wideheavy','clock':'wideclock'}[key]].append(frame)
    return row,res

def verify():
    raw={s:(s*U+400000,20000+(s*s%127)/10) for s in range(0,470)}
    m=averages(raw,90,435)
    p=dict(max_age=3,lookback=120,max_gap=3,min_vol=1,noise=2,span=60)
    def entries(d):return sorted((r,t*U,v) for t,(r,v) in d.items())
    for h in (0,1,55,59,60,61,75,90,117,120,123):
        assert mass(h,60)==sum(min(i,60)**2 for i in range(1,h+1))
    for sec in (121,120,90,75,65,60,56):
        now=400-sec
        f=nowcast(entries(raw),entries(m),100*U,400*U,now*U,p)
        trimmed={k:v for k,v in raw.items() if v[0]<=now*U}
        assert 'direct' in f
        assert f==nowcast(entries(trimmed),entries(averages(trimmed,90,435)),100*U,400*U,now*U,p)
    for sec in (55,44,30,15,5):
        end=400;now=end-sec;anchor=now-2
        a={s*U:v for s,(r,v) in raw.items() if r<=now*U}
        last=a[max(a)]
        expected=math.fsum(raw[s][1] if s<now else last for s in range(end-62,end-2))/60
        moved=advance(a,m[anchor][1],anchor*U,end*U,last)
        assert abs(moved-expected)<1e-8 and abs(direct(a,end*U,last)-expected)<1e-8
        orig=nowcast(entries(raw),entries(m),100*U,end*U,now*U,p)
        assert set(orig)=={'drop','clock','exact','direct','heavy'}
        late={s:(r,v) if r<=now*U else (r,v*1.9) for s,(r,v) in raw.items()}
        late[anchor]=(end*U+1,5)
        without={s:(r,v) for s,(r,v) in late.items() if r<=now*U}
        assert nowcast(entries(late),entries(averages(late,90,435)),100*U,end*U,now*U,p)==nowcast(entries(without),entries(averages(without,90,435)),100*U,end*U,now*U,p)
        assert anchor in averages(without,90,435)
        assert orig==nowcast(entries(raw)[:now],entries(averages({s:v for s,v in raw.items() if s<now},90,435)),100*U,end*U,now*U,p)
        assert 100 not in averages({k:v for k,v in raw.items() if k!=38},90,435)
        a.pop((end-62)*U)
        assert direct(a,end*U,last) is None
    assert abs(heavy(0)-.5)<1e-8 and heavy(2)<norm(2) and abs(heavy(2)+heavy(-2)-1)<1e-10
    return True
