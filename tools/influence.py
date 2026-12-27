"""Offline leave-one-market-out, grouped sensitivity, and exposure diagnostics."""
from collections import Counter,defaultdict
from statistics import mean
import engine as e, arrival as a, recovery as rec, sizing as s, matched, handoff, retention
U=e.U
H=48*3600*U
DAY=86400*U
units=s.units

def finish(z):
    done=a.settled(z,48)[:10]
    end=done[-1]['after'] if len(done)==10 else z.totals(48)['free']
    return (int(len(done)==10 and end>10),int(len(done)==10),units(end),len(done))
def clone(p,v,x,state,prior):
    cash,release,n=state
    y=rec.Ledger(p,dict(v),x.at)
    y.pref=list(x.pref[:n]);y.pnl=[t['gain'] for t in y.pref]
    y.cash=cash;y.release=release
    assert n<10 and (not n or release==y.pref[-1]['release_us'])
    assert units(cash)==units(y.pref[-1]['after'] if n else 10)
    handoff.prepare(y,prior)
    return y
def difference(u,v):
    k=next((i for i in range(min(len(u),len(v))) if matched.execution(u[i])!=matched.execution(v[i])),min(len(u),len(v)))
    if k==max(len(u),len(v)):return None
    return k,min(w[k]['start'] for w in (u,v) if k<len(w))

class Study:
    def __init__(self,p,ac,vv,prior,begin):
        self.p=p;self.ac=ac;self.vv=vv;self.prior=prior;self.begin=begin
        self.focus={k:z for k,z in ac.items() if k[0] in p['omit']}
        self.pending={(j,o) for j in range(18) for o in p['offsets']}
        self.pairs=defaultdict(list);self.active=[];self.drops=defaultdict(dict)
        self.masked={}
        for k,z in self.focus.items():
            g,j,o=k
            for mode in p['masks']:
                self.masked[mode,k]=clone(p,vv[g,j],z,(10.,0,0),prior)
    def pre(self,st):
        self.before={k:(z.cash,z.release,len(z.pref)) for k,z in self.focus.items() if z.at<=st<z.at+H and len(z.pref)<10 and not z.lock}
    def after(self,st):
        for j,o in tuple(self.pending):
            x,y=[self.ac[k,j,o] for k in ('base','delay')]
            if st<x.at:continue
            if st>=x.at+H or x.lock or y.lock or len(x.pref)!=len(y.pref):
                self.pending.remove((j,o));continue
            i=len(x.pref)
            if not i:continue
            u,v=x.pref[-1],y.pref[-1]
            if matched.execution(u)==matched.execution(v):
                if i>=10:self.pending.remove((j,o))
                continue
            self.pending.remove((j,o))
            if max(u['release_us'],v['release_us'])>x.at+H:continue
            assert u['start']==v['start']==st and u['side']==v['side'] and u['q']==v['q']==5
            assert u['release_us']==v['release_us'] and x.attempts[st][0]==y.attempts[st][0]
            self.pairs[st].append((j,o,i,units(v['gain']-u['gain'])))
        self.active=[z for z in self.active if st<z.at+H and len(z.pref)<10 and not z.lock]
        ready=list(self.active)
        for (mode,k),z in self.masked.items():
            if not z.at<=st<z.at+H or len(z.pref)>=10 or z.lock:continue
            if mode=='cluster' and st in self.pairs:continue
            if mode.startswith('day') and int(mode[-1])==(st-self.begin)//DAY:continue
            ready.append(z)
        for k,state in self.before.items():
            z=self.focus[k];n=state[2]
            if len(z.pref)==n and not z.lock:continue
            assert (z.pref[-1]['start'] if len(z.pref)>n else z.lock['start'])==st
            g,j,o=k
            y=clone(self.p,self.vv[g,j],z,state,self.prior)
            self.active.append(y)
            self.drops[k][st]=y
        return ready

def totals(vs,offsets):
    vals=list(vs.values())
    return dict(n=len(vals),ok=sum(t[0] for t in vals),ten=sum(t[1] for t in vals),cash=sum(t[2] for t in vals),
            full=sum(all(vs[j,o][0] for j in range(18)) for o in offsets),fills=sum(t[3] for t in vals))
def health(rows,p):
    result=[]
    for i in range(3):
        slots=rows[i*288:(i+1)*288]
        cnt=Counter(markets=len(slots),valid=0,complete=0,resolved=0,seconds=0,both=0,longest=0)
        missing=0
        for st,en,w,r,src in slots:
            arr=[a for t,b,v,a,_ in src if en-p['start']*U<=t<=en-p['last']*U]
            cnt['valid']+=int(bool(arr))
            cnt['resolved']+=int(bool(w and r))
            cnt['complete']+=int(len(arr)==1+p['start']-p['last'])
            cnt['seconds']+=len(arr)
            cnt['both']+=sum(1 for v in arr if 1 in map(int,v) and 2 in map(int,v))
            missing=0 if arr else missing+1
            cnt['longest']=max(cnt['longest'],missing)
        result.append(cnt)
    return result

def exposure(ac,table,p,study,g):
    keys=[(j,o) for o in p['offsets'] for j in range(18)]
    baseline={(j,o):finish(ac[g,j,o]) for j,o in keys}
    old=totals(baseline,p['offsets'])
    modes={}
    for mode in p['masks']:
        new={};c=Counter()
        for k in keys:
            y=study.masked[mode,(g,*k)]
            x=ac[g,*k]
            src=a.settled(x,48)[:10];alt=a.settled(y,48)[:10]
            if mode=='empty':
                assert list(map(retention.sig,src))==list(map(retention.sig,alt))
                assert finish(y)==baseline[k]
            if mode=='cluster':assert not any(t['start'] in study.pairs for t in y.pref)
            if mode.startswith('day'):assert all((t['start']-study.begin)//DAY!=int(mode[-1]) for t in y.pref)
            new[k]=finish(y)
            c['new']+=int(new[k][0]>baseline[k][0]);c['lost']+=int(new[k][0]<baseline[k][0])
        modes[mode]=dict(totals(new,p['offsets']),**c)
    markets=defaultdict(dict);summary=Counter();lines=[];steady={}
    for j,o in keys:
        k=g,j,o;x=ac[k];start=baseline[j,o]
        assert start[0]==table[g][str(j)+'_'+str(o)]['ok'] and start[2]==units(table[g][str(j)+'_'+str(o)]['f'])
        tests=study.drops[k]
        assert {t['start'] for t in a.settled(x,48)[:10]}<=set(tests)
        flags=[];vals=[start[2]]
        for st,y in tests.items():
            assert all(t['start']!=st for t in y.pref)
            new=finish(y);flags.append(new[0]);vals.append(new[2])
            markets[st][j,o]=new
        steady[j,o]=int(start[0] and all(flags))
        lost=flags.count(0) if start[0] else 0
        added=sum(flags) if not start[0] else 0
        summary.update(n=len(flags),lost=lost,new=added,stable=steady[j,o],vulnerable=int(lost>0),salvage=int(added>0),floor=min(vals),ceiling=max(vals))
        lines.append([j,o,len(flags),lost,added,min(vals),max(vals)])
    summary['full']=sum(all(steady[j,o] for j in range(18)) for o in p['offsets'])
    summary['mkts']=len(markets)
    changes=[]
    for st,data in sorted(markets.items()):
        sums=totals({**baseline,**data},p['offsets'])
        adds=sum(v[0]>baseline[k][0] for k,v in data.items())
        loss=sum(v[0]<baseline[k][0] for k,v in data.items())
        assert sums['ok']-old['ok']==adds-loss
        changes.append([st//U,len(data),adds,loss,*[sums[k]-old[k] for k in ['ok','ten','cash','full']]])
    return dict(baseline=old,modes=modes,summary=summary,changes=changes,paths=lines)

def groups(ac,table,p,study):
    clusters=[]
    for st,cases in sorted(study.pairs.items()):
        cnt=Counter()
        for j,o,i,d in cases:
            v,w=[table[g][str(j)+'_'+str(o)] for g in ('base','delay')]
            cnt.update(fast=int(v['ok']),slow=int(w['ok']),new=int(w['ok'] and not v['ok']),lost=int(v['ok'] and not w['ok']),
                       cash=units(w['f']-v['f']),same=int(not d))
        clusters.append([st//U,len(cases),*[cnt[x] for x in ('fast','slow','new','lost','cash','same')]])
    tails={}
    for pair in p['contrasts']:
        l,r=pair.split('-')
        by=defaultdict(Counter)
        for j in range(18):
            for o in p['offsets']:
                i=str(j)+'_'+str(o)
                v,w=table[l][i],table[r][i]
                x,z=ac[l,j,o],ac[r,j,o]
                assert list(map(retention.sig,x.pref[:10]))==list(map(retention.sig,z.pref[:10]))
                # Include any pending entry, but never value it as a settlement.
                fx=lambda h:[t for t in h.pref if t['fill_us']<=h.at+H]
                hit=difference(fx(x),fx(z))
                if not hit:
                    assert v['cash']==w['cash'] and v['both']==w['both']
                    continue
                idx,st=hit;assert idx>=10
                by[st].update(n=1,pre=int(idx<20),add=int(w['both'] and not v['both']),lose=int(v['both'] and not w['both']),
                   over=int(w['cash']>10)-int(v['cash']>10),money=units(w['cash']-v['cash']),
                   completed=int(w['n48']>=20)-int(v['n48']>=20))
        tails[pair]=[[st//U,*[v[k] for k in ('n','pre','add','lose','over','money','completed')]] for st,v in sorted(by.items())]
    return clusters,tails
def examine(ac,table,p,study,rows):
    omit={k:exposure(ac,table,p,study,k) for k in p['omit']}
    clusters,tails=groups(ac,table,p,study)
    counts=defaultdict(Counter)
    for (g,j,o),z in ac.items():
        q=table[g][str(j)+'_'+str(o)]
        if q['ok']:counts[g].update(retention.account(q,z))
    return dict(omit=omit,clusters=clusters,tails=tails,coverage=health(rows,p),accounts=counts)
def distribution(pairs):
    # Count, concentration and leave-one-cluster-out effects, not independent trials.
    n=sum(q[0] for q in pairs);impact=sum(q[1] for q in pairs)
    if not n:return {}
    shifted=[(impact-v)/(n-u) for u,v in pairs if n>u]
    return dict(n=n,count=len(pairs),net=impact,equal=round(mean(v/u for u,v in pairs),8),raw=round(impact/n,8),
        effective=round(n*n/sum(u*u for u,v in pairs),3),largest=max(u for u,v in pairs),
        positive=sum(v>0 for u,v in pairs),negative=sum(v<0 for u,v in pairs),
        low=min((impact-v for u,v in pairs)),high=max((impact-v for u,v in pairs)),
        min_rate=round(min(shifted),8) if shifted else None,max_rate=round(max(shifted),8) if shifted else None)
def aggregate(rows,p):
    out=dict(rows=rows)
    accounts=defaultdict(Counter)
    for q in rows.values():
        for g,v in q['accounts'].items():accounts[g].update(v)
    out['accounts']=dict(accounts)
    for label,keys in [('all',list(rows)),('exclude',[t for t in rows if t!='dec10']),('recent',list(rows)[-3:])]:
        data=[c for t in keys for c in rows[t]['clusters']]
        if label=='all':
            assert len(data)==p['expect_clusters'] and sum(c[1] for c in data)==p['expected_n']
            assert sum(c[4] for c in data)==p['expected_up'] and sum(c[5] for c in data)==p['expected_down']
            assert sum(c[6] for c in data)==p['expected_money']
        scope={'clusters':distribution([(c[1],c[4]-c[5]) for c in data]),'tails':{},'omit':{}}
        for pair in p['contrasts']:
            legs=[c for t in keys for c in rows[t]['tails'][pair]]
            scope['tails'][pair]=dict(both=distribution([(c[1],c[3]-c[4]) for c in legs]),high=distribution([(c[1],c[5]) for c in legs]),
                    cash=sum(c[6] for c in legs),complete=sum(c[7] for c in legs),add=sum(c[3] for c in legs),lost=sum(c[4] for c in legs))
        for g in p['omit']:
            controls=Counter();metrics=Counter();modes=defaultdict(Counter)
            for t in keys:
                v=rows[t]['omit'][g];metrics.update(v['summary']);controls.update(v['baseline'])
                for mode,r in v['modes'].items():modes[mode].update(r)
            changes=[c for t in keys for c in rows[t]['omit'][g]['changes']]
            metrics.update(down=sum(c[4]<0 for c in changes),up=sum(c[4]>0 for c in changes),lost_any=sum(c[3]>0 for c in changes))
            worst=min(changes,key=lambda c:c[4]);best=max(changes,key=lambda c:c[4])
            scope['omit'][g]=dict(metrics=metrics,control=controls,modes=dict(modes),worst=worst,best=best,
                mincash=min(changes,key=lambda c:c[6]),maxcash=max(changes,key=lambda c:c[6]))
        by={k:{r[0]:r for t in keys for r in rows[t]['omit'][k]['changes']} for k in p['omit']}
        spread=[]
        for st in sorted(set(by['base'])|set(by['delay'])):
            def delta(k):return by[k][st][4] if st in by[k] else 0
            spread.append([st,delta('base'),delta('delay'),delta('delay')-delta('base')])
        scope['slow_minus_fast']=dict(min=min(spread,key=lambda c:c[3]),max=max(spread,key=lambda c:c[3]),n=len(spread))
        out[label]=scope
    return out
