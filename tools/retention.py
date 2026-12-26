"""Generic predicates, exact prefix checks and retrospective diagnostics for archived panels."""
from collections import Counter,defaultdict
import math
import engine as e, arrival as a, sizing as s
U=e.U

def history(frames):
    hist={};seen={}
    for t,b,v,_ in frames:
        assert b[0]<=t and t not in seen
        hist[t]=(seen.get(t-U),seen.get(t-2*U))
        seen[t]=v[0]
    return hist

def flags(B,side,m,x,cap,r,past):
    c=e.cost(cap,5,r)
    threat=B>10+e.eps and B-c<=10+e.eps
    if B<=c:return (threat,False,False,False,False,None,1.)
    plus=math.log1p((5-c)/B)
    loss=-math.log1p(-c/B)
    cutoff=loss/(plus+loss)
    lo=min((q if side=='up' else 1-q) for q in past) if None not in past else None
    nominal=min(m,x)>c/5
    spot=min(m,x)>cutoff
    stable=lo is not None and min(m,lo)>cutoff
    return (threat,nominal,spot,stable,spot and stable,lo,cutoff)

def allow(name,f):
    if name=='stop':return False
    if name=='all':return f[4]
    if not f[0]:return True
    if name=='bar':return f[4]
    if name in ('single','whole'):return f[5] is None or f[2] or f[3]
    if name=='floor':return False
    return f[{'spot':1,'log':2,'history':3,'joint':4}[name]]

def account(q,z):
    n=q['n48'];w=a.settled(z,48)
    above=q["cash"]>10
    late=[t for t in w[10:] if t['gain']<0]
    return dict(ok=1,more=int(q["cash"]>q["f"]),started=int(n>10),active=int(len(z.pref)>10 and z.pref[10]['fill_us']<=z.at+48*3600*U),
                twenty=int(n>=20),both=int(q['both']),drop=int(q['balance']<=10),high=int(above),
                idle=int(n==10 and not q['open'] and not q['locked']),nextloss=int(bool(late)),nextlosses=len(late),
                still=int(above and n>10),kept20=int(above and n>=20),allthree=int(above and q['both']),
                pending=int(q['balance']>10>=q['cash']),n48=n,cash=s.units(q['cash']),net=s.units(q['cash']-q['f']),
                below=int(any(t['after']<=10 for t in w[10:])),
                extra=sum(t['q']-5 for t in w[10:]))
def sig(t):return a.trade(t)+[t['q']]

def examine(ac,table,p):
    groups=defaultdict(Counter);changes=defaultdict(Counter);marks=defaultdict(Counter);markets=defaultdict(set)
    trace=[]; prefix=Counter()
    def mark(label,t):
        c=marks[label];c['n']+=1;c['win']+=int(t['gain']>0);c['net']+=s.units(t['gain'])
        c['retry']+=int(t['rejects']>0);c['later']+=int(t['lag']==2)
        markets[label].add(t['start']);markets[label+'_loss'].update([t['start']] if t['gain']<0 else [])
    for j in range(18):
        for o in p['offsets']:
            ix=str(j)+'_'+str(o)
            for g in p['groups']:
                v=table[g][ix]
                if v['ok']:groups[g].update(account(v,ac[g,j,o]))
            for key in p['contrasts']:
                l,r=key.split('-')
                v,u=table[l][ix],table[r][ix]
                b,c=ac[l,j,o],ac[r,j,o]
                lim=p['groups'][r].get('begin',10)
                assert list(map(sig,b.pref[:lim]))==list(map(sig,c.pref[:lim]))
                prefix[key]+=1
                if not v['ok']:continue
                if lim:assert u['ok'] and v['hr']==u['hr'] and v['f']==u['f']
                w=a.settled(b,48);z=a.settled(c,48)
                x=changes[key];x['ok']+=1
                x['add']+=int(u['both'] and not v['both']);x['loss']+=int(v['both'] and not u['both'])
                x['rescue']+=int(v['cash']<=10<u['cash']);x['fail']+=int(u['cash']<=10<v['cash'])
                x['recover']+=int(v['balance']<=10<u['cash']);x['done']+=int(v['balance']<=10<u['cash'] and u['n48']>=20)
                x['improved']+=int(u['cash']>v['cash']);x['worse']+=int(u['cash']<v['cash'])
                d=next((i for i,(y,h) in enumerate(zip(w,z)) if sig(y)!=sig(h)),min(len(w),len(z)))
                if d<max(len(w),len(z)):
                    x['changed']+=1
                    x['missing' if d>=len(w) or d>=len(z) else 'same' if w[d]['start']==z[d]['start'] else 'different']+=1
                    if d<len(w):x['firstbad']+=int(w[d]['gain']<0)
                    if d<len(z):x['altbad']+=int(z[d]['gain']<0)
            q=table['base'][ix]
            if not q['ok']:continue
            seq=a.settled(ac['base',j,o],48)
            for t in seq[10:]:
                mark('all',t)
                f=t['check']
                if f[0]:
                    mark('exposed',t)
                    mark('pass' if f[4] else 'veto',t)
                    if not f[4]:mark('missing' if f[5] is None else 'both' if not f[2] and not f[3] else 'current' if not f[2] else 'history',t)
            if q['balance']>10:continue
            d=max(i for i in range(10,len(seq)) if seq[i-1]['after']>10 and seq[i]['after']<=10)
            t=seq[d];f=t['check']
            assert t['gain']<0 and f[0]
            mark('cross',t);mark('clear' if f[4] else 'caught',t)
            for h in ['spot','log','history','joint']:
                if not allow(h,f):mark('veto_'+h,t)
            other=table['shield'][ix]
            new=a.settled(ac['shield',j,o],48)
            match=next((h for h in new if h['start']==t['start']),None)
            mark('reappears' if match else 'absent',t)
            if not f[4]:mark('retaken' if match else 'bypassed',t)
            trace.append([j,o,d+1,t['start']//U,t['t'],t['side'],t['cap'],t['score'],t['pre'][2],
                          round(f[5],6) if f[5] is not None else None,round(f[6],6),int(f[4]),t['rejects'],t['lag'],
                          seq[d-1]['after'],t['after'],q['cash'],other['cash'],other['n48'],match['t'] if match else None,
                          match['gain'] if match else None])
    for name,c in marks.items():
        c.update(mkts=len(markets[name]),bad=len(markets[name+'_loss']))
    return dict(groups=dict(groups),changes=dict(changes),marks=dict(marks),prefix=prefix,trace=trace)
def aggregate(rows,p):
    out=dict(rows=rows)
    for col in ['groups','changes','marks']:
        c=defaultdict(Counter)
        for info in rows.values():
            for k,w in info[col].items():c[k].update(w)
        out[col]=dict(c)
    counts=Counter()
    for info in rows.values():counts.update(info['prefix'])
    assert all(counts[k]==len(rows)*18*len(p['offsets']) for k in p['contrasts'])
    out['prefix']=dict(counts)
    return out
