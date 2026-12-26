"""Ex ante signal-state annotations. Inputs exclude settlement and arrival records."""
import engine as e
from collections import Counter
U=e.U

def states(frames,end,p):
    hist={};out={}
    for t,book,est,_ in frames:
        assert book[0]<=t
        if t<end-p['start']*U:continue
        up=est[0]>=.5
        side='up' if up else 'down'
        score=est[0] if up else 1-est[0]
        spot=est[1] if up else 1-est[1]
        cap=round(e.offer(book,side)[0]+p['slip'],6)
        edge=score-e.cost(cap,1,p['fee'])
        valid=score>=p['threshold'] and cap<1 and edge+e.eps>=p['edge']
        prev=hist.get(t-U);old=hist.get(t-2*U)
        twice=bool(prev and prev[0]==side and prev[1] and valid)
        fresh=bool(twice and tuple(book[2:6])!=prev[2])
        firm=bool(twice and edge+e.eps>=prev[3])
        complete=bool(prev and old)
        def weak(i,current):
            if not complete:return False
            a,b=[v[4][i] if up else 1-v[4][i] for v in (old,prev)]
            return a>b+e.eps and b>current+e.eps
        fade=weak(0,score);dull=weak(1,spot)
        out[t]=(twice,fresh,firm,fade,dull,complete)
        hist[t]=(side,valid,tuple(book[2:6]),edge,est)
    return out

def exclude(mode,facts):
    twice,fresh,firm,fade,dull,complete=facts
    if mode=='persist':return not twice
    if mode=='update':return not fresh
    if mode=='margin':return not firm
    if mode=='slope':return fade
    if mode=='spotfall':return dull
    if mode=='joint':return fade and dull
    raise ValueError('mode')

def verify(p):
    now=10**15;end=now+120*U
    for up in [True,False]:
        def frame(j,s,x,px,qty=100):
            t=now+j*U
            b=(t,t,px-.01,px,110,qty) if up else (t,t,round(1-px,6),round(1-px+.01,6),qty,110)
            return (t,b,(s,x) if up else (1-s,1-x),{})
        fs=[frame(0,.99,.89,.85),frame(1,.98,.85,.85),frame(2,.97,.84,.83)]
        head=states(fs,end,p)
        assert head[now]==(False,)*6
        assert head[now+U]==(True,False,False,False,False,False)
        assert head[now+2*U]==(True,True,True,True,True,True)
        assert not any(states(fs[::2],end,p)[now+2*U])
        assert not states([fs[0],frame(1,.50,.5,.8),fs[2]],end,p)[now+2*U][0]
        assert states(fs+[frame(3,.02,.01,.2)],end,p)[now+2*U]==head[now+2*U]
        change=states(fs[:2]+[frame(2,.97,.88,.85,101)],end,p)[now+2*U]
        assert change==(True,True,False,True,False,True)
        assert exclude('slope',change) and not exclude('joint',change)
    return True

def cause(a,accounts,p):
    import bookstate
    modes=p['checks']
    info=Counter();cases={};markets=Counter()
    for k in p['sets']['clip18']:
        for off in p['offsets']:
            z=a.settled(accounts[k,off],48)[:10]
            loss=0;first=0
            for j,t in enumerate(z,1):
                bad=t['gain']<0
                if loss==1:
                    phase='late' if t['left']<=62 else 'early'
                    f=t['signals']
                    for mark in ['all',phase,'gap' if not f[5] else 'observed']+[mode for mode in modes if bookstate.exclude(mode,t['bookstate'])]:
                        info[mark+'_n']+=1;info[mark+'_loss']+=int(bad);info[mark+'_net']+=t['gain']
                    if bad:
                        info['next']+=int(first+1==j);info['gap_'+str(j-first)]+=1
                        markets[str(t['start']//U)]+=1
                        key=(t['t'],t['side'])
                        if key not in cases:
                            cases[key]=[t['start']//U,t['t'],t['side'],t['score'],t['spot'],t['cap'],int(t['retry_true']),list(map(int,f)),0]
                        cases[key][-1]+=1
                if bad:
                    if loss==0:first=j
                    loss+=1
    reps,status=bookstate.byslot(a,accounts,p)
    return dict(metrics=a.clean(info),markets=dict(markets),cases=list(cases.values()),reps=reps,status=status)

def aggregate(g,p):
    q=Counter();slots=Counter()
    for key,x in g['cause'].items():
        q.update(x['metrics']);slots.update(x['markets'])
    assert sum(slots.values())==q['all_loss']==g['conditions']['cool-clip']['total']['new_multi']
    g['diagnosis']=dict(metrics={k:round(v,6) for k,v in q.items()},distinct=len(slots),largest=slots.most_common(8))
    return g
