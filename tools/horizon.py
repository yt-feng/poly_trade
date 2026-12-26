"""Causal replay from a fixed clock, with separate, retrospective first-signal diagnostics."""
import engine as e,calibration as c,flow as f
from collections import Counter,defaultdict
import os
U=e.U

def annotations(frames,en,p):
    prev,ft,_=f.inputs(frames,p)
    hist={};outside=set();seen=set();at={};before={}
    for fr in frames:
        t,b,v,a=fr
        left=(en-t)//U
        side,score,cap,depth,mid=c.quote(fr,p)
        hist[t]=(at.get(t-U)==side,side in seen,side in outside)
        if c.first([fr],p):
            at[t]=side
            if p['cut']<left<=p['primary']:
                seen.add(side)
                if cap>=p['rich']:outside.add(side)
        before[t]=set(seen)
    import terms
    import signals
    hist['states']=signals.states(frames,en,p)
    import bookstate
    hist['pressure']=bookstate.observe(frames)
    return prev,ft,hist,terms.tape(frames)

class Account(f.Ledger):
    def propose(self,frames):
        pick=super().propose(frames)
        if not pick:return None
        t,side,s,cap,vol,arr=pick
        first=self.v['start']
        left=(self.end_us-t)//U
        early=left>self.p['cut']
        assert self.v.get('end',self.p['last'])<=left<=first
        gate=self.v.get('gate');rich=cap>=self.p['rich']
        if not gate:return pick
        twice,seen,premium=self.hist[t]
        block=(gate=='only_high' and early and not rich or
               gate=='twice' and early and not twice or
               gate=='watch' and rich and not seen or
               gate=='history' and rich and not premium or
               gate=='early_queue' and early and rich and f.avoid('jointq',self.feature[t]))
        if block:self.declined=True;return None
        return pick
    def replay(self,row,frames,obs,public):
        prev,ft,self.hist,self.context=obs
        self.book(row,frames,prev,public,ft)
        if self.tags[-1] in ('positive','negative'):
            tr=self.pref[-1]
            tr['left']=row[1]//U-tr['t']
            tr['before']=self.hist[tr['t']*U][1]
            assert self.v.get('end',self.p['last'])<=tr['left']<=self.v['start']

def pairout(pair,h,detail,p):
    a,b=pair
    initial=[t for t in a.pref if t['hours']<=48][:10]
    before=[t for t in initial if t['left']>p['cut']]
    z=f.summarize(pair,h,detail)
    z.update(early=len(before),early_wins=sum(t['gain']>0 for t in before),
             early_net=round(sum(t['gain'] for t in before),5))
    if not h and detail:
        for t in z['trades']:t.pop('feature',None)
    return z

def stats(q,w,price,slow,s,cap):
    q['n']+=1;q['correct']+=w;q['model']+=s
    q['slow']+=int(slow is not None)
    if price is not None:
        gain=5*w-e.cost(price,5,.05)
        q['fill']+=1;q['win']+=w;q['net']+=gain;q['paid']+=price
        q['both']+=int(slow is not None)
def ratio(a,b):return round(a/b,6) if b else None
def values(q):
    return dict(n=q['n'],correct=q['correct'],score=ratio(q['model'],q['n']),fill=q['fill'],win=q['win'],net=round(q['net'],6),mean=ratio(q['net'],q['fill']),per=ratio(q['net'],q['n']),paid=ratio(q['paid'],q['fill']),slow=q['slow'],both=q['both'])

def diagnose(frames,st,en,w,r,p,tag,cohorts,strata,cases):
    if not r or not w:return
    grid={(en-fr[0])//U:fr for fr in frames}
    scope='later' if st>=p['validation_at']*U else 'earlier'
    proposal={sec:fr for sec,fr in grid.items() if c.first([fr],p) is not None}
    early=[s for s in grid if p['cut']<s<=p['start']]
    for u in p['starts']:
        fr=grid.get(u)
        if not fr:continue
        for area in ('all',scope):
            cohorts[area]['observed'+str(u)]['n']+=1
        if u not in proposal:continue
        side,s,cap,vol,mid=c.quote(fr,p)
        good=int(w==side);a,price=c.attempt(fr,1,p);_,slow=c.attempt(fr,2,p)
        flags=['qual'+str(u)]
        if cap>=p['rich']:
            flags+=['high'+str(u)]
            if u==p['cut']:
                prior=[h for h in early if h in proposal and c.quote(proposal[h],p)[0]==side]
                high=[h for h in prior if c.quote(proposal[h],p)[2]>=p['rich']]
                other=[h for h in early if h in proposal and h not in prior]
                old90=[h for h in prior if h<=p['primary']]
                filled=[h for h in prior if c.attempt(proposal[h],1,p)[1] is not None]
                full=len(early)==p['start']-p['cut']
                kind='existing' if prior else 'new' if full else 'unknown'
                flags.append(kind)
                if full:flags.append('intact_'+kind)
                if old90:flags.append('from90')
                if filled:flags.append('earlier_fill')
                if other:flags.append('opposite')
                if p['cut']+1 in prior:flags.append('continuous')
                if prior and p['cut']+1 not in prior:flags.append('returning')
                if prior and prior[0]==p['start']:flags.append('censored')
                bucket=('low' if cap<.95 else 'high')+'_'+('thin' if vol<50 else 'medium' if vol<100 else 'deep')
                for area in ('all',scope):
                    stats(strata[area][bucket][kind],good,price,slow,s,cap)
                    if full:stats(strata[area][bucket]['full_'+kind],good,price,slow,s,cap)
                def cost0(seq):return c.attempt(proposal[seq[0]],1,p)[1] if seq else None
                cases.append(dict(tag=tag,st=st//U,side=side,kind=kind,n=len(early),prior=prior[0] if prior else None,
                    high=high[0] if high else None,prior90=old90[0] if old90 else None,first_price=cost0(prior),price90=cost0(old90),
                    first_available=filled[0] if filled else None,prev_second=p['cut']+1 in prior,opposite=bool(other),
                    outcome=good,cap=cap,depth=round(vol,5),bucket=bucket,arrival=a,price=price))
        for area in ['all',scope,tag]:
            for flag in flags:stats(cohorts[area][flag],good,price,slow,s,cap)
    for h in (p['primary'],p['start']):
        seq=[i for i in proposal if p['cut']<i<=h]
        if not seq:continue
        key=seq[0];fr=proposal[key]
        side,s,cap,vol,mid=c.quote(fr,p)
        px=c.attempt(fr,1,p)[1];slow=c.attempt(fr,2,p)[1]
        hook=proposal.get(p['cut'])
        same=hook is not None and c.quote(hook,p)[0]==side
        flags=['lead'+str(h),'lead'+str(h)+('_present' if same else '_absent' if p['cut'] in grid else '_missing')]
        for area in ['all',scope]:
            for flag in flags:stats(cohorts[area][flag],int(w==side),px,slow,s,cap)

def overlap(groups,x,y):
    results={}
    for name,den in [('offers','n'),('trades','fill')]:
        a=b=n=cells=0
        for k,g in groups.items():
            l,r=g[x],g[y];m=min(l[den],r[den])
            if m:
                a+=m*l['net']/l[den];b+=m*r['net']/r[den];n+=m;cells+=1
        results[name]=dict(cells=cells,weight=n,left=ratio(a,n),right=ratio(b,n))
    return results

def evaluate(panels,p):
    assert os.environ['GITHUB_ACTIONS']=='true'
    d={};trace={};groups=defaultdict(lambda:defaultdict(Counter))
    strata=defaultdict(lambda:defaultdict(lambda:defaultdict(Counter)))
    cases=[];cover={};last=-1;changes=defaultdict(Counter)
    for tag in sorted(panels,key=lambda t:panels[t]['rows'][0][0]):
        panel=panels[tag];begin=panel['rows'][0][0]
        assert last<=begin and len(panel['rows'])==864
        accounts={(name,h):tuple(Account(p,v,begin+h*3600*U,stop) for stop in (False,True))
                  for name,v in p['profiles'].items() for h in p['offsets']}
        cover[tag]=panel['coverage']
        for i,(st,en,w,r,src) in enumerate(panel['rows']):
            assert st==begin+i*300*U and en==st+300*U
            frames=[(t,b,v,{int(k):a for k,a in arr.items()}) for t,b,v,arr,_ in src]
            assert all(x[0]<y[0] for x,y in zip(frames,frames[1:]))
            obs=annotations(frames,en,p)
            public={t:pr for t,b,v,arr,pr in src}
            windows={(h,p['last']):[fr for fr in frames if fr[0]>=en-h*U] for h in p['starts']}
            windows[p['primary'],p['cut']+1]=[z for z in windows[p['primary'],p['last']] if z[0]<en-p['cut']*U]
            cold=(obs[0],f.inputs(windows[p['cut'],p['last']],p)[1],obs[2])
            for (name,h),pair in accounts.items():
                if i<h*12 or h and i>=(h+48)*12:continue
                v=p['profiles'][name]
                seq=windows[v['start'],v.get('end',p['last'])]
                for acc in pair:acc.replay((st,en,w,r),seq,cold if v.get('cold') else obs,public)
            diagnose(frames,st,en,w,r,p,tag,groups,strata,cases)
            last=en
        # Compare settled legs individually. A different contract is not a matched price improvement.
        for name in [k for k in p['profiles'] if k in p['detail']]:
            before,after=[{t['start']:t for t in accounts[key,0][1].pref if t['hours']<=48} for key in ('base',name)]
            z=changes[name]
            for key in set(before)|set(after):
                x=before.get(key);y=after.get(key)
                if not x or not y:
                    label='removed' if x else 'added';t=x or y
                    z[label]+=1;z[label+'_net']+=t['gain']
                elif x['side']!=y['side']:
                    z['switched']+=1;z['switched_net']+=y['gain']-x['gain']
                else:
                    z['same']+=1;z['same_net']+=y['gain']-x['gain']
                    if y['t']<x['t']:
                        z['earlier']+=1;z['earlier_net']+=y['gain']-x['gain']
                        z['cheaper']+=int(y['price']<x['price'])
                    z['same_price']+=int(y['price']==x['price'])
        d[tag]={k:{str(h):pairout(accounts[k,h],h,k in p['detail'],p) for h in p['offsets']} for k in p['profiles']}
        trace[tag]={k:[p['codes'].index(s) for s in accounts[k,0][0].tags] for k in p['detail']}
    match={area:{'known':overlap(tab,'existing','new'),'complete':overlap(tab,'full_existing','full_new')} for area,tab in strata.items()}
    tallies={area:{k:values(q) for k,q in a.items()} for area,a in groups.items()}
    cells={area:{key:{k:values(q) for k,q in split.items()} for key,split in tab.items()} for area,tab in strata.items()}
    assert len(cases)==len({x['st'] for x in cases})
    assert sum(tallies['all'].get(k,{}).get('n',0) for k in ['existing','new','unknown'])==len(cases)
    return dict(blocks=d,trace=trace,cohorts=tallies,coverage=cover,cases=cases,strata=cells,overlap=match,matched_prefix=True,
                changes=changes,decision_invariance=True)

def verify(p):
    assert c.verify({**p,'profiles':p['synthetic']})
    s=10**15;end=s+300*U
    def frame(sec,score):
        t=end-sec*U
        return (t,[t,t,.94,.95,100.,100.],(score,.90),{1:[t+U,t+U,.93,.94,100.,100.]})
    pre=[frame(90,.99),frame(89,.99),frame(55,.998)]
    alt=pre+[frame(54,.001)]
    old=annotations(pre,end,p);new=annotations(alt,end,p)
    for t,b,v,arr in pre:
        assert all(x[t]==y[t] for x,y in zip(old,new))
    assert not old[2][pre[0][0]][1] and old[2][pre[2][0]][1]
    def simulate(key,seq,frames):
        a=Account(p,p['profiles'][key],s)
        a.replay((s,end,'up',end+900*U),seq,annotations(frames,end,p),{fr[0]:{} for fr in frames})
        return a.pref
    assert simulate('base',pre[2:],pre)[0]['left']==55
    assert simulate('t90',pre,pre)==simulate('t90',alt,alt)
    assert simulate('t90',pre,pre)[0]['left']==90
    assert simulate('twice',pre,pre)[0]['left']==89
    assert not simulate('watch',pre[2:],pre[2:])
    assert simulate('watch',pre[2:],pre)[0]['left']==55
    late=[frame(55,.99),frame(45,.99)]
    assert not simulate('watch',late,late)
    return True
