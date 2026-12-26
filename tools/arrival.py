"""Offline paired clocks and settled budget controls."""
from collections import Counter,defaultdict
from statistics import mean,median
import os
import horizon as h,evidence as old,engine as e,calibration as cal
U=e.U
def money(x):return round(x,6)
def units(x):return int(round(x*1000000))
def clean(q):return {k:money(v) for k,v in q.items()}
def debit_limit(cap,rate,prior,rule):
    k=len(prior);assert k<10
    x=units(e.cost(cap,5,rate));used=sum(units(t['debit']) for t in prior)
    if rule=='single':return 10*x<45000000
    if rule=='remaining':return used+(10-k)*x<45000000
    if rule=='prefix':return used+x<4500000*(k+1)
    if rule=='last':return k<9 or used+x<45000000
    return True
def qty(rows,limit):return sum(q for px,q in rows if px<=limit+e.eps)
def proof(tr,public,lag,mode):
    rows=public[tr['t']*U].get(str(lag),[])
    if mode=='unit':return any(px<=tr.get('evidence_price',tr['price'])+e.eps and q>=tr['q']-e.eps for px,q in rows)
    if mode=='one':return any(px<=tr['price']+e.eps and q>=tr['q']-e.eps for px,q in rows)
    return qty(rows,tr.get('evidence_price',tr['price']) if mode=='paid' else tr['cap'])>=tr['q']-e.eps
class Ledger(h.Account):
    def propose(self,frames):
        pick=super().propose(frames)
        if not pick:return None
        t,side,score,cap,vol,arr=pick
        if t<=self.release:return pick
        rule=self.v.get('debits')
        if rule:
            k=len(self.pref)%10
            prev=self.pref[-k:] if k else []
            if prev:assert prev[-1]['release_us']<t
            if self.v.get('quote_rule'):
                from terms import adjusted
                x=frames[0][2][1];spot=x if side=='up' else 1-x
                adjusted_cap=adjusted(self.v,side,cap,spot,self.feature[t],prev,self.failed_caps,self.r,self.p['edge'],self.context[t][side])
                if adjusted_cap is None:
                    self.declined=True
                    return None
                assert 0<adjusted_cap<=cap+e.eps
                cap=adjusted_cap
                pick=t,side,score,cap,vol,arr
            if self.v.get('sizing'):
                import sizing
                assert rule=='prefix'
                origin=self.pref[-1-k]['release_us'] if len(self.pref)>k else self.at
                cap=sizing.choose(self.v,self.r,cap,prev,t,origin)
                if cap is None:
                    self.declined=True;self.screened=True
                    return None
                pick=t,side,score,cap,vol,arr
            elif not debit_limit(cap,self.r,prev,rule):
                self.declined=True;self.screened=True
                return None
        stable=self.v.get('repeat')
        if stable and (not self.hist[t][0] or stable=='steady' and self.prev[t-U][1]>cap+e.eps):
            self.declined=True;return None
        return pick
    def replay(self,row,frames,obs,public):
        self.public_now=public;self.screened=False
        clock=self.v['clock']
        self.lag=clock if clock in (1,2) else 1+((row[0]//(300*U)+clock)%2)
        if clock in (5,6):
            import hashlib
            bit=hashlib.sha256(str(row[0]//U).encode('ascii')).digest()[0]%2
            self.lag=1+(bit if clock==5 else 1-bit)
        super().replay(row,frames,obs,public)
        if self.screened:self.events['debits']+=1
        if self.tags[-1] in ('positive','negative'):
            tr=self.pref[-1];tr['lag']=self.lag
            assert 5<=tr['q']<=self.v.get('ceiling',5) and tr['price']<=tr['cap']+e.eps
            if self.v['mode']!='quote':
                assert tr['support'] and proof(tr,public,self.lag,self.v['mode'])
            if self.v.get('debits') and len(self.pref)%10==0:
                import sizing
                chunk=self.pref[-10:]
                assert sum(units(t['debit']) for t in chunk)<45000000+sizing.credit(self.v,chunk[:-1],chunk[-1]['q'])
                if self.v.get('size_rule')!='average' and sum(t['gain']<0 for t in chunk)<=1:
                    assert sum(units(t['gain']) for t in chunk)>0
        if len(self.tags)==576:self.screen48=self.events['debits']
    def market(self,row,frames):
        mode=self.v['mode']
        cash,r=self.cash,self.release
        status=super().market(row,frames)
        if mode!='quote' and status in ('positive','negative') and not proof(self.pref[-1],self.public_now,self.lag,mode):
            self.pref.pop();self.pnl.pop();self.cash,self.release=cash,r
            return 'unconfirmed'
        return status
def arrival(f,pr,lag,p):
    t,_,_,arr=f
    side,s,cap,vol,mid=cal.quote(f,p)
    why,px=cal.attempt(f,lag,p)
    if lag not in arr:return [why,None,None,None,None,0,0,0]
    b=arr[lag];ask,depth=e.offer(b,side)
    assert t+lag*U<=b[1]<=b[0]<=t+(lag+1)*U
    records=pr.get(str(lag),[])
    paid=round(ask+p['slip'],6)
    return [why,b[0]-t,ask,round(depth,6),px,round(qty(records,cap),8),round(qty(records,paid),8),max([0]+[q for price,q in records if price<=paid+e.eps])]
def supported(a,mode):
    if a[4] is None:return False
    return mode=='quote' or a[{'cap':5,'paid':6,'one':7}[mode]]>=5-e.eps
def amount(a,win,p):return 5*win-e.cost(a[4],5,p['fee'])
def add_pair(q,a,b,win,mode,p):
    u=supported(a,mode);v=supported(b,mode)
    x=amount(a,win,p) if u else 0
    y=amount(b,win,p) if v else 0
    key='both' if u and v else 'only1' if u else 'only2' if v else 'neither'
    q['n']+=1;q[key]+=1;q[key+'_correct']+=win
    q[key+'_1']+=x;q[key+'_2']+=y
    q['net1']+=x;q['net2']+=y;q['delta']+=y-x
    q['n1']+=int(u);q['n2']+=int(v);q['win1']+=int(u)*win;q['win2']+=int(v)*win
    if u and v:
        q['better']+=int(b[4]<a[4]);q['worse']+=int(b[4]>a[4]);q['equal']+=int(b[4]==a[4])
        q['shared']+=int(a[1]==b[1]);q['overlap']+=int(abs(a[1]-b[1])<=U)
    if u!=v:
        miss=b if u else a
        q[key+'_'+(miss[0] if miss[0]!='fill' else 'prints')]+=1
    for i,t in enumerate([a,b],1):
        if supported(t,'cap') and not supported(t,'paid'):
            q['cap_only'+str(i)]+=1;q['cap_only_pnl'+str(i)]+=amount(t,win,p)
        if t[1] is not None:q['has'+str(i)]+=1;q['delay'+str(i)]+=t[1]
def diag(tag,st,en,w,r,frames,pr,p,cases,stats):
    initial=cal.first(frames,p)
    if initial is None:return
    t=initial[0];side,s,cap,vol,mid=cal.quote(initial,p)
    a,b=[arrival(initial,pr[t],i,p) for i in [1,2]]
    win=int(w==side) if r and w else None
    cases.append([tag,st//U,side,(en-t)//U,round(s,6),cap,round(vol,5),win,a,b])
    area='later' if st>=p['validation_at']*U else 'earlier'
    for scope in ('all',area,tag):
        for mode in ['quote','cap','paid','one']:
            q=stats[scope][mode]
            if win is not None:add_pair(q,a,b,win,mode,p)
            else:q['unknown']+=1
def settled(acc,hours):
    cutoff=acc.at+hours*3600*U
    return [t for t in acc.pref if t['release_us']<=cutoff]
def describe(acc,off):
    done=settled(acc,48 if off else 72)
    ten=settled(acc,48)[:10];n=len(ten)
    first=acc.pref[9] if len(acc.pref)>=10 else None
    final=acc.totals(48 if off else 72);h48=acc.totals(48)
    free=ten[-1]['after'] if n==10 else h48['free']
    cost=money(sum(t['debit'] for t in ten));wins=sum(t['gain']>0 for t in ten)
    receipt=sum(t['q'] for t in ten if t['gain']>0)
    assert abs((10+receipt-cost)-(ten[-1]['after'] if n else 10))<1e-5
    ok=n==10 and free>10
    if n==10 and wins==9:assert ok==(cost<receipt)
    row=dict(n=n,wins=wins,cost=cost,free=free,pending=0 if n==10 else h48['pending'],ok=ok,
        hours=first['hours'] if first else None,first=first['after'] if first else None,
        robust=bool(ok and free-max([0]+[t['gain'] for t in ten])>10+1e-7),
        h48=[h48['n'],h48['free']],end=[final['n'],final['free'],final['pending']],
        excluded=acc.tags[:576].count('unconfirmed'),screen=acc.screen48,lock=bool(acc.lock))
    if acc.v.get('size_rule'):
        row.update(extra=sum(t['q']-5 for t in ten),payout=receipt)
    if not off:
        seq=[done[j:j+10] for j in range(10,len(done)-9,10)]
        row.update(after_n=max(0,len(done)-10),after_net=money(sum(t['gain'] for t in done[10:])),
          groups=len(seq),groups_up=sum(sum(t['gain'] for t in s)>1e-7 for s in seq))
    return row
def trade(t):
    return [t[k] for k in ['start','t','side','lag','try_n','score','cap','price','debit','gain','after','fill_us','release_us']]
def link(a,b,allrows):
    legs=[{t['start']:t for t in settled(x,48)[:10]} for x in [a,b]]
    q=Counter()
    for st in sorted(legs[0].keys()|legs[1].keys()):
        x,y=[u.get(st) for u in legs]
        k='new' if not x else 'gone' if not y else 'switched' if x['side']!=y['side'] else 'same' if x['t']==y['t'] else 'shifted'
        q[k]+=1;q[k+'_net']+=(y['gain'] if y else 0)-(x['gain'] if x else 0)
    for i,row in enumerate(allrows):
        q['pending_delta']+=(1 if i==0 else -1)*(10+row.get('payout',5*row['wins'])-row['cost']-row['free'])
    q['change']=allrows[1]['free']-allrows[0]['free']
    assert abs(q['change']-q['pending_delta']-sum(q[k+'_net'] for k in ['new','gone','switched','same','shifted']))<.00002
    q['gained']=int(allrows[1]['ok'] and not allrows[0]['ok']);q['lost']=int(allrows[0]['ok'] and not allrows[1]['ok'])
    return clean(q)
def stats(d,p):
    out={}
    for k,v in p['runs'].items():
        def agg(tags,offsets):
            seq=[d[t][k][str(o)] for t in tags for o in offsets]
            control=[d[t][v['reference']][str(o)] for t in tags for o in offsets]
            vals=[z['free'] for z in seq];ten=[z for z in seq if z['n']==10]
            nine=[z for z in ten if z['wins']==9]
            c=dict(n=len(seq),ten=len(ten),ok=sum(z['ok'] for z in seq),robust=sum(z['robust'] for z in seq),
                mean=money(mean(vals)),median=money(median(vals)),minimum=min(vals),pending=sum(z['pending'] for z in seq),
                hours=money(median(z['hours'] for z in ten)) if ten else None,below=sum(z['free']<5 for z in seq),
                nine=len(nine),nine_fail=sum(not z['ok'] for z in nine),fail9=sum(z['n']==9 for z in seq),
                added=sum(a['ok'] and not b['ok'] for a,b in zip(seq,control)),lost=sum(b['ok'] and not a['ok'] for a,b in zip(seq,control)),
                saved=sum(b['n']==10 and b['wins']==9 and not b['ok'] and a['ok'] for a,b in zip(seq,control)),
                stranded=sum(b['n']==10 and b['wins']==9 and not b['ok'] and a['n']<10 for a,b in zip(seq,control)),
                lost_finish=sum(b['n']==10 and a['n']<10 for a,b in zip(seq,control)))
            if len(offsets)==1:
                c.update(all5=sum(all(z['ok'] for z in d[t][k].values()) for t in tags),
                    endmed=money(median(z['end'][1] for z in seq)),endup=sum(z['end'][1]>10 for z in seq),
                    both=sum(z['end'][1]>10 and z['ok'] for z in seq),endpend=sum(z['end'][2] for z in seq),
                    follow=money(sum(z['after_net'] for z in seq)),extra=sum(z['after_n'] for z in seq),
                    groups=sum(z['groups'] for z in seq),groups_up=sum(z['groups_up'] for z in seq))
            return c
        tags=list(d);off=p['offsets']
        out[k]=dict(all=agg(tags,off),main=agg(tags,[0]),earlier=agg(tags[:7],off),later=agg(tags[7:],off))
    return out

def evaluate(panels,p):
    assert os.environ['GITHUB_ACTIONS']=='true'
    d={};last=-1;cases=[];diagstats=defaultdict(lambda:defaultdict(Counter))
    change=defaultdict(lambda:defaultdict(Counter));pairrows={};trades={};trace={};reasons={}
    for tag in sorted(panels,key=lambda t:panels[t]['rows'][0][0]):
        panel=panels[tag];begin=panel['rows'][0][0]
        assert last<=begin and len(panel['rows'])==864
        assert (len(d)>=7)==(begin>=p['validation_at']*U)
        accounts={(name,off):Ledger(p,v,begin+off*3600*U) for name,v in p['runs'].items() for off in p['offsets']}
        for i,(st,en,w,r,src) in enumerate(panel['rows']):
            assert st==begin+i*300*U and en==st+300*U
            frames=[(t,b,v,{int(k):a for k,a in arr.items()}) for t,b,v,arr,_ in src]
            assert all(x[0]<y[0] for x,y in zip(frames,frames[1:]))
            obs=h.annotations(frames,en,p)
            public={t:pr for t,b,v,arr,pr in src}
            windows={k:[fr for fr in frames if fr[0]>=en-k*U] for k in (55,90,120)}
            diag(tag,st,en,w,r,windows[120],public,p,cases,diagstats)
            for (name,off),acc in accounts.items():
                if i<off*12 or off and i>=(off+48)*12:continue
                acc.replay((st,en,w,r),windows[acc.v['start']],obs,public)
            last=en
        d[tag]={k:{str(o):describe(accounts[k,o],o) for o in p['offsets']} for k in p['runs']}
        trades[tag]={k:[trade(t) for t in accounts[k,0].pref[:10]] for k in p['record']}
        trace[tag]={k:[p['codes'].index(mark) for mark in accounts[k,0].tags] for k in p['record']}
        reasons[tag]={k:dict(Counter(accounts[k,0].tags[:576])) for k in p['runs']}
        pairrows[tag]={}
        for pair,(k1,k2) in p['pairs'].items():
            for o in p['offsets']:
                q=link(accounts[k1,o],accounts[k2,o],[d[tag][k1][str(o)],d[tag][k2][str(o)]])
                for area in ['all','later' if begin>=p['validation_at']*U else 'earlier']+(['main'] if o==0 else []):change[pair][area].update(q)
                if not o:pairrows[tag][pair]=q
    assert len(cases)==len({t[1] for t in cases})
    for v in diagstats.values():
        for q in v.values():
            assert abs(q['delta']-(q['both_2']-q['both_1']+q['only2_2']-q['only1_1']))<1.e-5
            assert q['n']==sum(q[k] for k in ('only1','only2','both','neither'))
    def flat(r):return {k:{nm:clean(v) for nm,v in g.items()} for k,g in r.items()}
    return dict(blocks=d,summary=stats(d,p),changes=flat(change),stages=flat(diagstats),cases=cases,trades=trades,
                trace=trace,reasons=reasons,pairrows=pairrows,matched_prefix=True,guarded=True)

def verify(p):
    assert old.verify(p)
    assert debit_limit(.89,.05,[{'debit':4.50}]*9,'remaining')
    assert not debit_limit(.90,.05,[{'debit':4.50}]*9,'remaining')
    assert not debit_limit(.9,0,[],'remaining')
    tr={'price':.90,'cap':.93,'q':5,'t':0}
    witness={0:{'1':[[.90,2],[.91,4]],'2':[[.89,2],[.89,4]]}}
    assert proof(tr,witness,1,'cap') and not proof(tr,witness,1,'paid')
    assert proof(tr,witness,2,'paid') and not proof(tr,witness,2,'one')
    st=10**15;end=st+300*U;t=end-120*U
    def trial(pr,win,name,px=.88):
        fr=(t,[t,t,.85,.88,100.,100.],(.995,.90),{1:[t+U,t+U,.84,px,100.,100.],2:[t+2*U,t+2*U,.84,px,100.,100.]})
        z=Ledger(p,p['runs'][name],st)
        z.replay((st,end,win,end+900*U),[fr],h.annotations([fr],end,p),{t:{'1':pr,'2':pr}})
        return z
    for win in ('up','down'):
        assert not trial([],win,'main1').pref
        assert trial([[.89,5]],win,'main1').pref[0]['lag']==1
        assert trial([[.89,5]],win,'main2').pref[0]['lag']==2
        assert not trial([[.89,5]],win,'main2',.92).pref
    return True
