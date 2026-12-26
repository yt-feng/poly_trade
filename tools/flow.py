"""Offline, decision-time quote change tests."""
from collections import Counter,defaultdict
import os,math
import engine as e, calibration as c
U=e.U

def orient(b,side):
    bid,ask,bq,aq=b[2:6]
    assert 0<bid<ask<1 and min(bq,aq)>0
    return (bid,ask,bq,aq) if side=='up' else (round(1-ask,6),round(1-bid,6),aq,bq)

def features(b,prev,side):
    bid,ask,B,A=orient(b,side)
    q=(B-A)/(B+A)
    if prev is None:return (q,None,None,None,None)
    assert prev[0]<=b[0]
    u,v,C,D=orient(prev,side)
    flow=(B if bid>=u else 0)-(C if bid<=u else 0)-(A if ask<=v else 0)+(D if ask>=v else 0)
    w=(B*ask+A*bid)/(B+A)-(C*v+D*u)/(C+D)
    return (q,flow,w,(bid+ask-u-v)/2,ask-v)

def avoid(flag,f):
    q,flow,wt,mid,ask=f
    if flag=='imb':return q<0
    if flag=='pair':return flow is None
    if flow is None:return False
    a=flow < -1e-8
    b=wt < -1e-8
    if flag=='flow':return a
    if flag=='wm':return b
    if flag=='mid':return mid < -1e-8
    if flag=='ask':return ask < -1e-8
    if flag=='joint':return a and b
    if flag=='jointq':return a and q<0
    if flag=='either':return a or b
    raise ValueError('guard')

def weighted(b,side):
    bid,ask,B,A=orient(b,side)
    return (ask*B+bid*A)/(B+A)

class Ledger(c.Portfolio):
    def propose(self,frames):
        pick=super().propose(frames)
        if not pick or not self.v.get('test'):return pick
        t,side,s,cap,_,_=pick
        if self.v.get('recover'):
            value=weighted(frames[0][1],side)
            if side in self.anchors and value<self.anchors[side]-e.eps:
                self.declined=True
                return None
            if cap>=self.p['rich']-e.eps and avoid(self.v['test'],self.feature[t]):
                self.anchors.setdefault(side,value-self.feature[t][2])
                self.declined=True
                return None
            self.anchors.pop(side,None)
            return pick
        if not self.v.get('allprice') and cap<self.p['rich']-e.eps and side not in self.stay:return pick
        if side in self.stay or avoid(self.v['test'],self.feature[t]):
            self.declined=True
            if self.v.get('block'):self.stay.add(side)
            return None
        return pick

    def book(self,row,frames,prev,public,feature):
        self.stay=set();self.anchors={}
        self.declined=False
        self.feature=feature
        self.prev=prev
        self.end_us=row[1]
        outcome=self.market(row,frames)
        if self.declined:
            self.events['screen']+=1
            if outcome=='no_signal':outcome='veto'
        if outcome in ('positive','negative'):
            tr=self.pref[-1]
            t=tr['t']*U
            side,cap=prev[t]
            assert tr['side']==side and tr['cap']==cap and tr['price']<=tr['cap']+e.eps
            tr['orig']=cap
            tr['feature']=[round(x,7) if x is not None else None for x in feature[t]]
            tr['support']=sum(vol for px,vol in public[t].get(str(self.lag),[]) if px<=cap+e.eps)>=tr['q']-e.eps
            tr['later']=int(self.declined)
            if self.declined:self.events['bought_after']+=1
        self.tags.append(outcome)
        if len(self.tags)==576:self.mid_events=self.events.copy()

def summarize(pair,h,detail):
    live,halt=pair
    out=c.summarize(pair,h,detail)
    out.pop('changed')
    if not h:
        out['declined48']=live.mid_events['screen']
        out['later48']=live.mid_events['bought_after']
        out['cap48']=live.mid_events['cash_cap']
        out['min48']=live.mid_events['notional_min']
        if detail:
            for tr in out['trades']:
                for key in ('orig','spot','rate'):tr.pop(key,None)
            out['market_counts']=dict(Counter(live.tags))
    return out

def log(counter,w,score,cap,p1,p2,why2,seen):
    counter['n']+=1
    counter['wins']+=w
    counter['both']+=int(p1 is not None and p2 is not None)
    counter['other_missing']+=int(p1 is not None and why2=='missing')
    counter['score']+=score
    counter['capnet']+=5*w-e.cost(cap,5,.05)
    if p1 is None:return
    counter['fill']+=1;counter['won']+=w
    counter['seen']+=int(seen)
    net=5*w-e.cost(p1,5,.05)
    counter['net']+=net
    if p2 is not None:
        counter['bothwin']+=w
        counter['bothnet']+=net
    elif why2!='missing':
        counter['onewin']+=w
        counter['onenet']+=net
    else:
        counter['missingnet']+=net
        counter['missingwin']+=w
def concise(a):
    out={j:round(a[j],6) for j in ['n','wins','fill','won','net','both','bothwin','bothnet','other_missing','missingnet','missingwin','onewin','onenet','seen']}
    for key,num,den in [('mean','net','fill'),('per_offer','net','n'),('actual','won','fill'),('avg_signal','score','n'),('cap_mean','capnet','n'),('both_mean','bothnet','both'),('bad_both','x','fill')]:
        val=a[num] if key!='bad_both' else a['both']-a['bothwin']
        out[key]=round(val/a[den],6) if a[den] else None
    return out

def inputs(frames,p):
    prior={};prev={};feat={};same={}
    for fr in frames:
        t,b,v,_=fr
        assert b[1]<=b[0]<=t and t not in prior
        side,s,cap,q,mid=c.quote(fr,p)
        prev[t]=(side,cap)
        prevbook=prior.get(t-U)
        feat[t]=features(b,prevbook,side)
        same[t]=bool(prevbook and tuple(prevbook)==tuple(b))
        prior[t]=b
    return prev,feat,same

def evaluate(panels,p):
    assert os.environ['GITHUB_ACTIONS']=='true'
    counts=defaultdict(lambda:defaultdict(Counter));d={};cover={};decisions={};last=-1
    for tag in sorted(panels,key=lambda t:panels[t]['rows'][0][0]):
        panel=panels[tag];begin=panel['rows'][0][0]
        assert last<=begin and len(panel['rows'])==864
        era='validation' if begin>=p['validation_at']*U else 'earlier'
        accounts={(k,h):tuple(Ledger(p,v,begin+h*3600*U,stop) for stop in (False,True))
             for k,v in p['profiles'].items() for h in p['offsets']}
        cover[tag]=panel['coverage']
        for i,(st,en,w,r,src) in enumerate(panel['rows']):
            assert st==begin+i*300*U and en==st+300*U
            frames=[(t,b,v,{int(k):a for k,a in arr.items()}) for t,b,v,arr,_ in src]
            prev,feat,same=inputs(frames,p)
            public={t:pr for t,b,v,arr,pr in src}
            row=(st,en,w,r)
            for (key,h),pair in accounts.items():
                if i<h*12 or h and i>=(h+48)*12:continue
                for acc in pair:acc.book(row,frames,prev,public,feat)
            last=en
            choice=c.first(frames,p)
            if choice and w and r:
                t,b,_,arr=choice
                side,s,cap,q,mid=c.quote(choice,p)
                y=int(side==w)
                why,px=c.attempt(choice,1,p);other,p2=c.attempt(choice,2,p)
                seen=sum(size for price,size in public[t].get('1',[]) if price<=cap+e.eps)>=p['min_qty']-e.eps
                high=cap>=p['rich']-e.eps
                groups=['total','rich' if high else 'lower']
                if high:
                    f=feat[t]
                    left=(en-t)//U
                    if f[1] is None:groups+=['no_prior','boundary' if left==p['first'] else 'gap']
                    if f[1] is not None:
                        if avoid('joint',f) and avoid('jointq',f):groups+=['concur']
                        elif avoid('joint',f):groups+=['weighted_only']
                        elif avoid('jointq',f):groups+=['queue_only']
                        else:groups+=['retained']
                        if abs(f[3])<1e-8 and abs(f[4])<1e-8:groups+=['flat_out' if avoid('joint',f) else 'flat_in']
                        else:groups+=['moved_out' if avoid('joint',f) else 'moved_in']
                    if f[1] is None:pass
                    else:groups+=['paired','repeat' if same[t] else 'refreshed']
                    for flag in p['tests']:
                        groups.append(flag+('_out' if avoid(flag,f) else '_in'))
                    if f[1] is not None:groups+=['paired_out' if avoid('joint',f) else 'paired_in']
                for scope in ('all',era,tag):
                    for key in (groups if scope!=tag else [j for j in groups if j in ('total','rich','joint_in','joint_out')]):
                        log(counts[scope][key],y,s,cap,px,p2,other,seen)
        for a in accounts.values():
            assert a[0].pref[:10]==a[1].pref
        d[tag]={k:{str(h):summarize(accounts[k,h],h,k in p['detail']) for h in p['offsets']} for k in p['profiles']}
        for k in p['detail']:
            acc=accounts[k,0][0]
            assert len(acc.tags)==864
            decisions.setdefault(tag,{})[k]=[p['codes'].index(t) for t in acc.tags]
    bygroup={scope:{k:concise(v) for k,v in stat.items()} for scope,stat in counts.items()}
    for scope in ['all','validation','earlier']:
        g=bygroup[scope]
        for test in p['tests']:
            for j in ('n','fill','won','both','bothwin'):
                assert g.get(test+'_out',{}).get(j,0)+g.get(test+'_in',{}).get(j,0)==g['rich'][j]
    return dict(matched_prefix=True,decision_invariance=True,blocks=d,coverage=cover,cohorts=bygroup,trace=decisions)

def verify(p):
    assert c.verify({**p,'profiles':p['synthetic']})
    t=10**15;prev=[t-U,t-U,.94,.95,150.,50.];b=[t,t,.94,.95,50.,150.]
    x=features(b,prev,'up');y=features(b,prev,'down')
    assert x[1]==-200 and all(abs(u+v)<1e-7 for u,v in zip(x,y))
    assert avoid('joint',x) and not avoid('joint',y)
    assert not avoid('joint',features(b,None,'up')) and not avoid('joint',features(b,b,'up'))
    frames=[(t-U,prev,(.03,.05),{}),(t,b,(.99,.99),{1:[t+U,t+U,.93,.94,100.,110.]})]
    pp,ft,_=inputs(frames,p)
    assert ft[t]==x and ft[t-U][1] is None
    altered=[frames[0],(*frames[1][:3],{}),(t+U,[t+U,t+U,.7,.71,80,70],(.1,.2),{})]
    assert inputs(altered,p)[1][t]==x
    for key in ['base','joint']:
        a=Ledger(p,p['profiles'][key],t-255*U)
        a.feature=ft;a.prev=pp;a.stay=set()
        v=a.propose([frames[-1]]);q=a.propose([altered[1]])
        if key=='joint':assert v is None and q is None
        else:assert v[:5]==q[:5]
    more=Ledger(p,p['profiles']['recover'],t-255*U)
    more.stay=set();more.anchors={};more.feature=ft;more.prev=pp
    assert more.propose([frames[1]]) is None
    tt=t+U;bp=[tt,tt,.93,.94,200.,50.]
    more.feature[tt]=features(bp,b,'up')
    assert more.propose([(tt,bp,(.99,.99),{})]) is None
    tt+=U;bp2=[tt,tt,.94,.95,190.,40.]
    more.feature[tt]=features(bp2,bp,'up')
    assert more.propose([(tt,bp2,(.99,.99),{})]) is not None
    return True
