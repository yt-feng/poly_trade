"""Offline account-level validation. Sealed aggregate and path diagnostics."""
from collections import Counter,defaultdict
from statistics import mean,median
import os,multiprocessing,hashlib,stratify,retention,matched,handoff,interruptions as influence
import targets, replacement, engine as e, recovery as rec, arrival as a, sizing as s, horizon as h
U=e.U
money=a.money
def guard():
    x=dict(gain=-4.,debit=4.,q=5);y=dict(gain=1.,debit=4.,q=5)
    assert not any(s.eligible(z) for z in ([],[x],[y,x],[y,y],[x,x,y]))
    assert s.eligible([x,y])
    for r in [.05,.07]:
        v=dict(clip=True,allocation='step')
        assert s.choose(v,r,.94,[x],10,0)==.94
        assert s.choose(v,r,.94,[x,y],10,0)==.89
        assert s.choose({**v,'allocation':'skip'},r,.94,[x,y],10,0)==None
        assert s.choose({**v,'allocation':'equal'},r,.94,[x,y],10,0)==.92 if r==.05 else s.choose({**v,'allocation':'equal'},r,.94,[x,y],10,0)==.91
        assert s.choose(v,r,.74,[x,y],10,0)==.74
    return True
def run_variant(p,g,j):
    z=p['groups'][g].copy()
    src=z.pop('source_variant','clip')
    return dict(p['runs'][p['sets'][src+'18'][j]],regime=True,**z)
def prior(z):
    if hasattr(z,'first_n') and len(z.pref)>z.first_n:
        z.v.pop('room',None)
        z.v.pop('restore_twice',None)
        z.v.pop('filter_event',None)
    k=len(z.pref)%10
    prev=z.pref[-k:] if k else []
    z.screen=z.v.get('screen') if len(z.pref)>=z.v.get('begin',10) else None
    if z.v.get('then') and len(z.pref)>=20:z.screen=z.v['then']
    z.v['screen_name']=z.screen
    z.policy=stratify.active(z.v,prev,len(z.pref)<10)
    z.v['allocation']=z.policy
    targets.bind(z)
    z.cross=bool(z.v.get('carry') and z.pref and not k and z.pref[-1]['gain']<0)
    z.digest=tuple((t['t'],t['price'],t['q'],t['gain']) for t in z.pref)
def path(z,off):
    v=z.v
    x=a.settled(z,48);w=x[:10];n=len(w);b=z.totals(48)
    loss=[i+1 for i,t in enumerate(w) if t['gain']<0]
    f=w[-1]['after'] if n==10 else b['free']
    second=x[19]['after'] if len(x)>=20 else None
    paid2=x[19]['hours'] if second is not None else None
    u=x[len(x)//10*10:]
    late=[j for j in range(10,len(x),10) if x[j-1]['gain']<0]
    short=sum(x[j]['t']*U<x[j-1]['release_us']+900*U for j in late)
    if v.get('carry'):assert not short
    check=10
    for i,t in enumerate(x):
        assert not i or x[i-1]['release_us']<t['t']*U
        check=money(check+t['gain'])
        assert abs(t['after']-check)<.00001 and t['debit']<=(t['after']-t['gain'])*.60+e.eps
        prev=x[i-i%10:i]
        active=stratify.active(v,prev,i<10)
        if s.eligible(prev) and active:
            five=s.debit(t['cap'],t['rate'])
            if active=='equal':
                used=sum(s.units(y['debit']) for y in prev)
                assert used+(10-len(prev))*five<45000000+s.credit(v,prev,5)
                assert used+s.units(e.cost(t['cap'],t['q'],t['rate']))+(9-len(prev))*five<45000000+s.credit(v,prev,t['q'])
            else:assert five<4500000
    hold=int(bool(z.lock and z.lock['t']*U<=z.at+48*3600*U))
    end=z.totals(72) if not off else None
    return dict(n=n,won=sum(t['gain']>0 for t in w),f=f,pend=b['pending'] if n<10 else 0,
        hr=z.pref[9]['hours'] if len(z.pref)>=10 else None,l1=(loss+[0])[0],l2=(loss+[0,0])[1],
        six=sum(t['q']-5 for t in w),n48=len(x),cash=b['free'],balance=b['balance'],open=b['pending'],locked=hold,
        c20=second,h20=paid2,tail=money(sum(t['gain'] for t in u)),boundary=len(late),fast=short,
        net2=money(second-f) if second is not None else None,both=bool(second is not None and second>f>10),
        end=[end['n'],end['free'],end['pending']] if end else None,
        ok=bool(n==10 and f>10),robust=bool(n==10 and f-max(0,max(t['gain'] for t in w))>10+1e-7))
def stage(w,out,unique):
    neg=[j for j,t in enumerate(w) if t['gain']<0]
    if not neg or neg[0]+1>=len(w):return
    f=neg[0]+1;stop=neg[1]+1 if len(neg)>1 else len(w)
    for j in range(f,stop):
        t=w[j];k=j+1;A=t['accounting']
        gross=s.units(t['after']-t['gain']);liquid=gross*3//5
        assert t['q']==5 and A[1]==sum(s.units(u['debit']) for u in w[:j])
        cap=4500000*k-A[1]
        assert cap==gross-500000*k and A[4]<cap and A[4]<=liquid
        key='next' if j==f else 'later'
        typ='cash' if liquid<cap else 'budget'
        cats=[key,key+'_'+typ,key+('_premium' if A[4]>=4500000 else '_normal')]
        if j==f and stop>f+1:cats.append('matched_first')
        if j==f+1:cats.append('matched_second')
        for name in cats:
            q=out[name];q['n']+=1;q['wins']+=int(t['gain']>0)
            for col,val in dict(raw=A[3],limit=A[4],paid=s.units(t['debit']),cash=liquid,room=cap,
                                pnl=s.units(t['gain']),cash_balance=gross).items():q[col]+=val
            q['discount']+=int(A[4]<A[3]);q['raw_cash']+=int(A[3]>liquid)
            q['raw_room']+=int(A[3]>=cap);q['cash_binds']+=int(typ=='cash')
            q['expensive']+=int(s.units(t['debit'])>=4500000)
            q['actual_retry']+=int(t['rejects']>0)
            unique[name].add(t['start'])
            if t['gain']<0:unique[name+'_bad'].add(t['start'])
def compare(x,y,left,right,cnt,strict):
    w=a.settled(x,48)[:10];v=a.settled(y,48)[:10]
    j=0
    while j<min(len(w),len(v)) and a.trade(w[j])==a.trade(v[j]):j+=1
    if j<max(len(w),len(v)):
        if strict:assert s.eligible(w[:j])
        cnt['changed']+=1
        if j<len(w) and j<len(v):
            cnt['same' if w[j]['start']==v[j]['start'] else 'other']+=1
        else:cnt['cut']+=1
    if left['l2'] and not right['l2']:cnt['averted']+=1
    if not left['l2'] and right['l2']:cnt['new']+=1
    for name,u,z in [('lost',w,v),('added',v,w)]:
        taken={t['start'] for t in z}
        for t in u:
            if t['start'] in taken:continue
            cnt[name]+=1;cnt[name+'_wins']+=int(t['gain']>0);cnt[name+'_net']+=s.units(t['gain'])
def aslog(t):
    return [t['start']//U,t['t'],t['side'],t['q'],t['orig'],t['cap'],t['price'],t['debit'],t['gain'],t['after'],t['release_us']//U,t['rejects'],t['accounting'][1],t['accounting'][2],t['lag']]

def one(tag):
    panels,p=_data
    rows=panels[tag]['rows'];begin=rows[0][0]
    assert len(rows)==864
    vv={(g,j):run_variant(p,g,j) for g in p['groups'] for j in range(18)}
    ac={(g,j,o):rec.Ledger(p,dict(v),begin+o*3600*U) for (g,j),v in vv.items() for o in p['offsets']}
    slots={i:[z for (g,j,o),z in ac.items() if o<=i and (not o or i<o+48)] for i in range(72)}
    for z in ac.values():
        handoff.prepare(z,prior)
        z.key=(z.at,z.v['scale'],z.v.get('charge_pad'),z.v.get('mode'),z.v.get('ack_time'),z.v.get('clip'))
        assert not z.v.get('hold') and not z.v.get('snapshot_gate')
    study=influence.Study(p,ac,vv,prior,begin)
    for k,z in ac.items():
        z.market_end={} if k[0]=='base' else None
    probe=e.Ledger(p,'primary',begin)
    skipped=0;reused=0
    for i,(st,en,w,r,src) in enumerate(rows):
        assert st==begin+i*300*U and en==st+300*U
        frames=[(t,b,v,{int(k):a1 for k,a1 in arr.items()}) for t,b,v,arr,_ in src]
        assert all(x[0]<y[0] for x,y in zip(frames,frames[1:]))
        probe.r=p['old'] if st<p['regime_at']*U else p['fee']
        seq=[fr for fr in frames if fr[0]>=en-p['start']*U and probe.propose([fr])]
        if not seq:skipped+=1;continue
        obs=h.annotations(frames,en,p)
        obs[2]['past']=retention.history(frames)
        obs[2]['confirmed']={fr[0]:('up' if fr[2][0]>=.5 else 'down') for fr in seq}
        public={t:pr for t,b,v,arr,pr in src}
        lag=1+hashlib.sha256(str(st//U).encode('ascii')).digest()[0]%2
        lags=[None,1,2,1+((st//(300*U)+3)%2),1+((st//(300*U)+4)%2),lag,3-lag]
        cache={}
        study.pre(st)
        for phase in (0,1):
            current=slots[i//12] if phase==0 else study.after(st)
            for z in current:
                if phase and z.release>=seq[-1][0]:continue
                if z.lock:continue
                if z.v.get('target') and z.v['target'][1]<=s.debit(.20,p['fee']):continue
                ll=lags[z.v['clock']]
                # Cache only current-slot transitions at identical timestamps and identical executed histories.
                first=phase and len(z.pref)==z.first_n
                k=(z.key,ll,z.policy,z.screen,z.cross,z.digest,z.cash,z.release,z.v.get('restore_twice'),z.v.get('room'),z.v.get('filter_event'),z.v.get('target'))
                if k in cache:
                    reused+=1
                    z.cash,z.release,z.lock,tr,attempt,quote,obs0,last=cache[k]
                    if not phase and z.market_end is not None:z.market_end[st]=last
                    if first:
                        z.quote_obs+=obs0[0];z.money_obs+=obs0[1];z.block_obs+=obs0[2]
                    if quote:z.quotes.setdefault(len(z.pref),quote)
                    if attempt:z.attempts[st]=attempt
                    if tr is not None:
                        z.pref.append(tr);z.pnl.append(tr['gain']);prior(z)
                    continue
                n=len(z.pref)
                z.resume_obs=[0,0,0]
                z.replay((st,en,w,r),seq,obs,public)
                if first:
                    z.quote_obs+=z.resume_obs[0];z.money_obs+=z.resume_obs[1];z.block_obs+=z.resume_obs[2]
                if len(z.pref)>n:
                    tr=z.pref[-1]
                    tr['prior_same']=obs[2]['confirmed'].get((tr['t']-1)*U)==tr['side']
                assert z.lag==ll
                if len(z.pref)>n:prior(z)
                if st in z.attempts:z.attempts[st][1]=z.tags[-1]
                if z.firstproposed:z.quotes.setdefault(n,z.firstproposed)
                cache[k]=(z.cash,z.release,z.lock,z.pref[-1] if len(z.pref)>n else None,z.attempts.get(st),z.firstproposed,z.resume_obs,z.tags[-1])
                if not phase and z.market_end is not None:z.market_end[st]=z.tags[-1]
        study.post(st)
    table={};logs={};out=defaultdict(Counter);unique=defaultdict(set);cmp=defaultdict(Counter)
    examples=[]
    for (g,j,o),z in ac.items():
        targets.validate(z)
        table.setdefault(g,{})[str(j)+'_'+str(o)]=path(z,o)
        if z.v.get('filter_event'):
            replacement.gated(z.pref,0,z.v['filter_event'])
        if g=='base':stage(a.settled(z,48)[:10],out,unique)
        if not o and j in (0,1) and g in p['logs']:
            logs.setdefault(g,{})[str(j)]=[aslog(t) for t in a.settled(z,72)]
    for k in p['contrasts']:
        l,r=k.split('-')
        for j in range(18):
            for o in p['offsets']:
                ix=str(j)+'_'+str(o)
                x=table[l][ix];y=table[r][ix]
                if p['groups'][r].get('subsequent'):
                    assert [x[t] for t in ['f','n','l1','l2']]==[y[t] for t in ['f','n','l1','l2']]
                compare(ac[l,j,o],ac[r,j,o],x,y,cmp[k],False)
    detail=influence.examine(ac,table,p,study,rows)
    follow=targets.continuation(table,p)
    for g in p['omit']:detail[g]['follow']={k:v for k,v in follow.items() if k.startswith(g)}
    for key,q in out.items():
        q['mkts']=len(unique[key]);q['bad']=len(unique[key+'_bad'])
    return tag,table,logs,dict(out),dict(cmp),[skipped,reused,detail]

def stats(rows,offsets):
    n=len(rows)
    blocks=[rows[i:i+18] for i in range(0,n,18)]
    assert all(len(b)==18 for b in blocks)
    def count(f):return sum(int(bool(f(r))) for r in rows)
    def avg(f,cond=lambda z: True,fn=mean):
        x=[f(r) for r in rows if cond(r)]
        return money(fn(x)) if x else None
    def allpass(f):return sum(all(f(r) for r in b) for b in blocks)
    done=lambda r:r['n']==10
    hit=lambda r:r['ok']
    out=dict(n=n,ten=count(done),ok=count(hit),free=avg(lambda r:r['f']),hours=avg(lambda r:r['hr'],done),
        multi=count(lambda r:r['l2']),six=count(lambda r:r['six']),num6=sum(r['six'] for r in rows),
        robust=allpass(lambda r:r['robust']),full=allpass(hit),ontime=allpass(done),
        gain48=count(lambda r:r['cash']>10),cash=avg(lambda r:r['cash']),paid=avg(lambda r:r['balance']),
        pending=count(lambda r:r['open']),locked=count(lambda r:r['locked']),n48=avg(lambda r:r['n48']),
        twenty=count(lambda r:r['n48']>=20),p20=count(lambda r:r['c20'] is not None and r['c20']>10),
        second=count(lambda r:r['net2'] is not None and r['net2']>0),both=count(lambda r:r['both']),
        secondnet=avg(lambda r:r['net2'],lambda r:r['net2'] is not None),
        allboth=allpass(lambda r:r['both']),all48=allpass(lambda r:r['cash']>10),
        drop=count(lambda r:r['ok'] and r['cash']<=10),drop_paid=count(lambda r:r['ok'] and r['balance']<=10),
        cross=sum(r['boundary'] for r in rows),fast=sum(r['fast'] for r in rows),
        up72=count(lambda r:r['end'] and r['end'][1]>10),mean72=avg(lambda r:r['end'][1],lambda r:r['end']),
        open72=count(lambda r:r['end'] and r['end'][2]),median72=avg(lambda r:r['end'][1],lambda r:r['end'],median))
    return out

def execute(panels,p):
    assert os.environ['GITHUB_ACTIONS']=='true' and guard() and replacement.sanity() and targets.verify()
    global _data
    _data=(panels,p)
    tags=sorted(panels,key=lambda t:panels[t]['rows'][0][0])
    assert len(tags)==10
    for i,t in enumerate(tags):
        if i:assert panels[tags[i-1]]['rows'][-1][1]<=panels[t]['rows'][0][0]
    d={};logs={};audit={};stage_sums=defaultdict(Counter);comp=defaultdict(Counter);daystage={}
    with multiprocessing.get_context('fork').Pool(2) as pool:
        for t,table,tx,st,cnt,info in pool.imap(one,tags,chunksize=1):
            d[t]=table;logs[t]=tx;audit[t]=info;daystage[t]=st
            for key,q in st.items():stage_sums[key].update(q)
            for key,q in cnt.items():comp[key].update(q)
    analysis=influence.aggregate({t:item.pop() for t,item in audit.items()},p)
    del _data
    targets.roll(analysis,p)
    slots={**{t:[t] for t in tags},'all':tags,'recent':tags[7:],'exclude':[t for t in tags if t!='dec10'],**{'omit_'+t:[v for v in tags if v!=t] for t in tags}}
    strata={}
    for f,indices in [('raw',range(6)),('pad',range(6,12)),('full',range(12,18))]+[('clock'+str(j+1),range(j,18,6)) for j in range(6)]:
        strata[f]={}
        for g in p['groups']:
            rows=[d[t][g][str(j)+'_'+str(o)] for t in tags for o in p['offsets'] for j in indices]
            strata[f][g]=dict(n=len(rows),ok=sum(x['ok'] for x in rows),ten=sum(x['n']==10 for x in rows),both=sum(x['both'] for x in rows),free=money(mean(x['f'] for x in rows)))
    result={};pairs={}
    for k,scope in slots.items():
        blocks={g:[d[t][g][str(j)+'_'+str(o)] for t in scope for o in p['offsets'] for j in range(18)] for g in p['groups']}
        result[k]={g:stats(rows,p['offsets']) for g,rows in blocks.items()}
        pairs[k]={}
        for name in p['contrasts']:
            l,r=name.split('-')
            x,y=blocks[l],blocks[r]
            def changes(f):return sum(1 for b,c in zip(x,y) if f(b,c))
            def allup(arr):return [all(v['ok'] for v in arr[i:i+18]) for i in range(0,len(arr),18)]
            a1,a2=allup(x),allup(y)
            up=sum(v and not u for u,v in zip(a1,a2));down=sum(u and not v for u,v in zip(a1,a2))
            pairs[k][name]=dict(added=changes(lambda b,c:c['ok'] and not b['ok']),lost=changes(lambda b,c:b['ok'] and not c['ok']),up=up,down=down,
                faster=changes(lambda b,c:b['n']==c['n']==10 and b['hr']>c['hr']),slower=changes(lambda b,c:b['n']==c['n']==10 and b['hr']<c['hr']),
                restore=changes(lambda b,c:b['cash']<=10<c['cash']),reduce=changes(lambda b,c:c['cash']<=10<b['cash']))
    for tab in d.values():
        for g,acc in tab.items():
            if g not in p['omit']:
                for ix,q in acc.items():
                    acc[ix]={z:q[z] for z in 'n ok f hr l1 l2 c20 net2 both n48 cash balance open end'.split()}
    return dict(analysis=analysis,blocks=d,strata=strata,logs=logs,summary=result,contrasts=pairs,stages=dict(stage_sums),byday=daystage,changed=dict(comp),audit=audit,matched_prefix=True,tags=tags)

