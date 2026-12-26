"""Time-ordered calibration, one first eligible proposal per contract and a separate cash ledger."""
import engine as e, timing, checks, math, os
from collections import Counter,defaultdict
from heapq import heappop,heappush
U=e.U

def extract(root,tag,source,p):
    import race,milli
    assert os.environ['GITHUB_ACTIONS']=='true'
    feed=p['feeds'][tag];days=p['windows'][tag]
    loader=race.days if feed=='race' else milli.days
    start=milli.epoch(days[0])*U
    prints={};quality={};rows=[];diag=Counter()
    for i,item in enumerate(loader(root,{k:source[k] for k in (feed,'labels')},{**p,'days':days},prints,quality)):
        st,en,winner,release,books,spots,feeds=item
        assert st==start+i*300*U and en-st==300*U
        _,views=timing.views(item,p)
        f=views['direct']
        diag['judged']+=int(bool(f));diag['resolved']+=int(bool(release and winner))
        diag['books']+=int(bool(books));diag['frames']+=len(f)
        panel=[]
        for t,b,v,a in f:
            # Include the contemporaneous quote and delayed arrival separately.
            # The signal and the calibration never see the latter.
            assert b[1]<=b[0]<=t
            side='up' if v[0]>=.5 else 'down'
            cap=round(e.offer(b,side)[0]+p['slip'],6)
            witness={}
            for delay,quote in a.items():
                assert t<quote[0]<en and t+delay*U<=quote[1]<=quote[0]
                witness[delay]=[]
                for r,x,px,vol in prints.get((st,side),[]):
                    if quote[0]<=x<=r<=quote[0]+p['witness']*U and px<=cap+e.eps:witness[delay].append((px,vol))
            panel.append([t,b,v,a,witness])
        rows.append([st,en,winner,release,panel])
    assert len(rows)==864
    diag['utc_secs']=sum(q['utc_secs'] for q in quality.values())
    return dict(tag=tag,rows=rows,coverage=diag)

def group(cap,left):
    return ('rich' if cap>=.90 else 'other')+('_late' if left<=30 else '_early')

def bucket(score):
    if score<.98:return '95_98'
    if score<.99:return '98_99'
    if score<.995:return '99_995'
    return '995_up'

def quote(frame,p):
    t,b,v,_=frame
    side='up' if v[0]>=.5 else 'down'
    s=max(v[0],1-v[0])
    a,q=e.offer(b,side)
    cap=round(a+p['slip'],6)
    mid=(b[2]+b[3])/2
    return side,s,cap,q,(mid if side=='up' else 1-mid)

def attempt(fr,lag,p):
    t,b,v,arr=fr
    side,s,cap,q,mid=quote(fr,p)
    if q*p['depth']+e.eps<p['min_qty']:return 'thin',None
    if cap*p['min_qty']+e.eps<p['amount']:return 'minimum',None
    if lag not in arr:return 'missing',None
    px,vol=e.offer(arr[lag],side)
    px=round(px+p['slip'],6)
    if px>cap+e.eps:return 'price',None
    if vol*p['depth']+e.eps<p['min_qty']:return 'depth',None
    return 'fill',px

class History:
    def __init__(self,n):
        self.n=n
        self.settled=defaultdict(lambda:[0,0.])
        self.queue=[]
        self.latest=-1
    def add(self,release,tag,residual,can):
        heappush(self.queue,(release,tag,residual,can))
    def mature(self,at):
        while self.queue and self.queue[0][0]<at:
            r,tag,val,can=heappop(self.queue)
            self.latest=max(r,self.latest)
            for key in (['all','fill'] if can else ['all']):
                v=self.settled[(key,tag)]
                v[0]+=1;v[1]+=val
        assert self.latest<at
    def get(self,side,tag,s):
        count,res=self.settled[(side,tag)]
        return min(.9999,max(.0001,s+res/(self.n+count))),count

def first(frames,p):
    for fr in frames:
        side,s,cap,_,_=quote(fr,p)
        if s>=p['threshold'] and cap<1 and s-e.cost(cap,1,p['fee'])+e.eps>=p['edge']:return fr
    return None

class Portfolio(checks.Track):
    def propose(self,frames):
        assert len(frames)==1
        t,b,v,arr=frames[0]
        orig=super().propose(frames)
        if not orig:return None
        _,side,s,cap,vol,_=orig
        plan=self.v;bit=plan.get('adjust')
        # The key contains only pre-decision information, never fill status.
        if plan.get('late_only') and self.end_us-t>30*U:return orig
        if bit and (not plan.get('high') or cap>=.90):
            k=group(cap,(self.end_us-t)//U)
            prob,n=self.history.get(bit,k,s)
            if n<plan.get('min_count',0):return orig
            if plan.get('reject'):
                if prob<e.cost(cap,1,self.r)+plan.get('margin',0):return None
            else:
                while cap>.01 and e.cost(cap,1,self.r)+plan.get('margin',0)>prob+e.eps:
                    cap=round(cap-.01,6)
        if plan.get('fixed') and cap>=.90:cap=round(cap-plan['fixed'],6)
        if plan.get('steady') and cap>=.90:
            prev=self.prev.get(t-U)
            if prev is None:return None
            if prev[0]!=side or cap<prev[1]-e.eps:return None
        return (t,side,s,cap,vol,arr)
    def visit(self,row,frames,history,prev,public):
        self.history=history;self.end_us=row[1];self.prev=prev
        outcome=self.market(row,frames)
        if outcome in ('positive','negative'):
            tr=self.pref[-1]
            t=tr['t']*U
            side,cap=prev[t]
            assert tr['side']==side and tr['cap']<=cap+e.eps and tr['price']<=tr['cap']+e.eps
            tag=group(cap,(row[1]-t)//U)
            tr['orig']=cap
            tr['adj'],tr['prior_n']=history.get(self.v.get('adjust','all'),tag,tr['score'])
            tr['adj']=round(tr['adj'],6)
            tr['support']=sum(vol for px,vol in public[t].get(str(self.lag),[]) if px<=tr['cap']+e.eps)>=tr['q']-e.eps
        self.tags.append(outcome)

def summarize(pair,h,detail):
    live,halt=pair
    assert halt.pref==live.pref[:10]
    assert len(live.tags)==(576 if h else 864)
    s=halt.totals(48);win=s['n']==10 and s['free']>10
    ten=live.pref[:10];last=ten[-1] if len(ten)==10 else None
    assert win==bool(last and last['release_us']<=live.at+48*3600*U and last['after']>10)
    best=round(sum(tr['gain'] for tr in ten)-max([0]+[tr['gain'] for tr in ten]),6) if last else None
    out=dict(stop48=s,target=win,h48=live.totals(48),horizon=live.totals(48 if h else 72),
        first_hours=last['hours'] if last else None,first_cash=last['after'] if last else None,
        ex_best=best,robust=bool(win and best>0),support10=bool(win and all(t['support'] for t in ten)),
        unknown=bool(live.lock),changed=sum(t['orig']>t['cap']+e.eps for t in ten))
    if not h:
        out.update(first48=dict(Counter(live.tags[:576])),cash_cap=live.events['cash_cap'],notional_min=live.events['notional_min'])
        if detail:out['trades']=live.pref[:12]
    return out

def measured(d,y,s,cap,mid,adj,fit,px,p2,n):
    d['n']+=1;d['wins']+=y;d['model']+=s;d['mid']+=mid;d['adjusted']+=adj;d['conditional']+=fit
    d['cold']+=int(not n)
    for key,val in [('brier',(y-s)**2),('brier_mid',(y-mid)**2),('brier_adjusted',(y-adj)**2),('brier_conditional',(y-fit)**2)]:d[key]+=val
    d['cap_net']+=5*y-e.cost(cap,5,.05)
    if px is not None:
        d['arrival_n']+=1;d['arrival_net']+=5*y-e.cost(px,5,.05)
    if p2 is not None:
        d['slow_n']+=1;d['slow_net']+=5*y-e.cost(p2,5,.05)
def concise(d):
    n=d['n'];out=dict(n=n,wins=d['wins'],cold=d['cold'],actual=round(d['wins']/n,6))
    for k in ('model','mid','adjusted','conditional','brier','brier_mid','brier_adjusted','brier_conditional','cap_net'):out[k]=round(d[k]/n,6)
    for j in ('arrival','slow'):
        a=d[j+'_n'];out[j+'_n']=a;out[j+'_net']=round(d[j+'_net']/a,6) if a else None
    return out

def evaluate(panels,p):
    stats=defaultdict(Counter);reasons=defaultdict(Counter);pairing=defaultdict(lambda:defaultdict(Counter))
    prof=p['profiles']
    hist=History(p['prior']);byperiod={};coverage={};training={};last=-1
    for tag in sorted(panels,key=lambda k:panels[k]['rows'][0][0]):
        panel=panels[tag];begin=panel['rows'][0][0]
        assert last<=begin
        groupname='validation' if begin>=p['validation_at']*U else 'earlier'
        hist.mature(min(begin,p['validation_at']*U))
        training[tag]=dict(n=sum(v[0] for k,v in hist.settled.items() if k[0]=='all'),last=hist.latest,start=begin)
        coverage[tag]=panel['coverage']
        accounts={}
        for name,v in prof.items():
            for h in p['offsets']:
                accounts[name,h]=tuple(Portfolio(p,v,begin+h*3600*U,stop) for stop in [False,True])
        for i,(st,en,w,r,src) in enumerate(panel['rows']):
            assert st==begin+i*300*U and en-st==300*U
            hist.mature(min(st,p['validation_at']*U))
            assert hist.latest<st
            frames=[(t,b,v,{int(k):a for k,a in arr.items()}) for t,b,v,arr,_ in src]
            prev={};public={fr[0]:fr[4] for fr in src}
            for fr in frames:
                side,s,cap,q,mid=quote(fr,p)
                prev[fr[0]]=(side,cap)
            choice=first(frames,p)
            row=(st,en,w,r)
            for (name,h),pair in accounts.items():
                if i<h*12 or (h and i>=(h+48)*12):continue
                for account in pair:account.visit(row,frames,hist,prev,public)
            if choice:
                side,s,cap,qty,mid=quote(choice,p)
                left=(en-choice[0])//U;key=group(cap,left)
                a1,px=attempt(choice,1,p)
                a2,p2=attempt(choice,2,p)
                scopes=['all',groupname,tag]
                for scope in scopes:
                    reasons[scope][a1]+=1
                    if not r or not w:reasons[scope]['unresolved']+=1
                if r and w:
                    assert r>=en
                    y=int(w==side)
                    adj,n=hist.get('all',key,s);fit,_=hist.get('fill',key,s)
                    flags=['total',bucket(s),key,('rich' if cap>=.90 else 'other'),a1,
                      'only_one' if px and not p2 else 'only_two' if p2 and not px else 'both' if px else 'neither']
                    if s>=.99:flags+=['top','top_fill' if px else 'top_missed']
                    if s>=.98:flags+=['98_up','98_fill' if px else '98_missed']
                    if px:flags+=['rich_fill' if cap>=.90 else 'other_fill','fill_'+bucket(s)]
                    else:flags+=['rich_missed' if cap>=.90 else 'other_missed','missed']
                    if p2:flags+=['slow']
                    for scope in scopes:
                        for label in flags if scope in ('all','earlier','validation') else [x for x in flags if x in ('total','fill','missed','top','top_fill','rich_fill','other_fill')]:
                            measured(stats[(scope,label)],y,s,cap,mid,adj,fit,px,p2,n)
                    if cap>=.90 and qty*p['depth']+e.eps>=p['min_qty'] and 1 in choice[3]:
                        ask,vol=e.offer(choice[3][1],side)
                        if vol*p['depth']+e.eps>=p['min_qty']:
                            reduced=cap
                            while reduced>.01 and e.cost(reduced,1,p['fee'])+p['edge']>adj+e.eps:
                                reduced=round(reduced-.01,6)
                            def simulated(limit,cross):
                                paid=round(ask+p['slip'],6)
                                if limit*p['min_qty']+e.eps<p['amount']:return None
                                if (ask if cross else paid)>limit+e.eps:return None
                                return min(limit,paid)
                            for mode,cross in [('strict',False),('cross',True)]:
                                base=simulated(cap,cross);low=simulated(reduced,cross)
                                assert low is None or base is not None
                                if not cross:assert base==px
                                if base is None:continue
                                for scope in ['all',groupname]:
                                    tally=pairing[scope][mode]
                                    before=5*y-e.cost(base,5,.05)
                                    if low is None:
                                        tally['excluded']+=1;tally['excluded_wins']+=y
                                        tally['excluded_net']+=before
                                    else:
                                        new=5*y-e.cost(low,5,.05)
                                        tally['common']+=1;tally['common_net']+=before
                                        tally['improved']+=int(new>before+e.eps)
                                        tally['saved']+=new-before
                                        assert new+e.eps>=before
                                        if not cross:assert low==base
                    if groupname=='earlier':hist.add(r,key,y-s,px is not None)
            last=en
        byperiod[tag]={name:{str(h):summarize(accounts[name,h],h,name in p['detail']) for h in p['offsets']} for name in prof}
    result=defaultdict(dict)
    for (scope,b),v in stats.items():result[scope][b]=concise(v)
    assert len({q['n'] for t,q in training.items() if q['start']>=p['validation_at']*U})==1
    return dict(paired=pairing,blocks=byperiod,calibration=result,reasons=reasons,coverage=coverage,training=training,matched_prefix=True,chronology=True)

def verify(p):
    assert timing.verify()
    h=History(p['prior']);start=90000000*U;end=start+300*U
    k=group(.96,45)
    h.add(start,k,-.98,True);h.mature(start)
    assert h.get('all',k,.98)==(.98,0)
    h.mature(start+1)
    prob,n=h.get('fill',k,.98)
    assert n==1 and prob<.98
    t=end-45*U
    b=[t,t,.94,.95,100.,100.]
    fr=(t,b,(.985,.88),{1:[t+U,t+U,.93,.94,100.,100.]})
    assert first([fr],p)==fr and attempt(fr,1,p)==('fill',.95)
    assert attempt(fr,2,p)==('missing',None)
    changed=(t,b,(.985,.88),{})
    a=Portfolio(p,p['profiles']['base'],start)
    a.history=h;a.end_us=end;a.prev={}
    assert a.propose([fr])[:5]==a.propose([changed])[:5]
    assert a.propose([fr])[3]==.96
    a.visit((start,end,'up',end+900*U),[fr],h,{t:('up',.96)},{t:{}})
    assert a.pref[0]['q']==5 and a.pref[0]['release_us']==end+900*U
    c=Portfolio(p,p['profiles']['main'],start)
    c.history=h;c.end_us=end;c.prev={}
    assert c.propose([fr])[:5]==c.propose([changed])[:5]
    assert c.propose([fr])[3]<.96
    zz=[t+U,t+U,.94,.95,100.,100.]
    same=(t,b,(.985,.88),{1:zz})
    for name in ['tick','cross_tick','late']:
        aa=Portfolio(p,p['profiles'][name],start)
        aa.visit((start,end,'up',end+900*U),[same],h,{t:('up',.96)},{t:{}})
        if name=='tick':assert not aa.pref
        elif name=='late':assert aa.pref[0]['cap']==.96
        else:assert aa.pref[0]['price']==aa.pref[0]['cap']==.95
    return True
