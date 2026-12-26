"""Predetermined score combinations and offline decomposition on fixed windows."""
from collections import Counter,defaultdict
import engine as e
U=e.U

def measures(b,f,side,cap,rate,edge):
    s,x=f[:2];mid=(b[2]+b[3])/2
    if side=='down':s,x,mid=1-s,1-x,1-mid
    return dict(raw=s,proxy=x,market=mid,component=(s+x)/2,quoteavg=(s+mid)/2,
        combined=(s+x+mid)/3,intersection=(s+min(x,mid))/2,needed=e.cost(cap,1,rate)+edge)

def deny(z,k):
    return z[k]+e.eps<z['needed']

def verify():
    b=[0,0,.89,.90,90,100]
    u=measures(b,[.98,.88],'up',.91,.05,.02)
    d=measures([0,0,.10,.11,100,90],[.02,.12],'down',.91,.05,.02)
    assert all(abs(u[k]-d[k])<1e-9 for k in u)
    assert deny(u,'component') and not deny(u,'quoteavg') and deny(u,'combined') and deny(u,'intersection')
    assert not deny({**u,'needed':u['combined']},'combined')
    import arrival as a
    tr=dict(t=1,q=5,price=.94,cap=.94,evidence_price=.91)
    pr={U:{'1':[[.92,10],[.91,3],[.89,2]]}}
    assert a.proof(tr,pr,1,'paid') and not a.proof(tr,pr,1,'unit')
    assert a.proof(tr,{U:{'1':[[.91,5]]}},1,'unit')
    assert not a.proof({**tr,'q':6},{U:{'1':[[.91,5]]}},1,'unit')
    return True

def audit(accounts,p,a):
    variants=p['room_profiles']
    main=p['leader']
    sections=defaultdict(Counter);keys=defaultdict(set)
    summary={k:Counter() for k in variants}
    examples=[]
    def group(name,t,win):
        q=sections[name];z=t['mix']
        q['n']+=1;q['won']+=win;q['net']+=t['gain'];q['retry']+=bool(t['rejects'])
        q['single']+=t['single'];q['late']+=t['left']<=62
        keys[name].add(t['start'])
        if not win:keys[name+'-bad'].add(t['start'])
        for col,v in z.items():
            if col=='needed':continue
            q[col+'_sum']+=v
            q[col+'_brier']+=(v-win)**2
    for k in p['sets']['clip18']:
        for o in p['offsets']:
            seq=a.settled(accounts[k,o],48)[:10]
            first=next((j for j,t in enumerate(seq) if t['gain']<0),None)
            if first is None:continue
            tail=seq[first+1:];first_bad=seq[first]
            z=sections['cycle'];z['first']+=1;z['available']+=first<9
            z['restarted']+=bool(tail)
            restored=first_bad['after']>=10
            z['not_below']+=restored
            seen_bad=False
            for t in tail:
                if t['gain']<0:seen_bad=True;break
                if not restored and t['after']>=10:restored=True;z['restored']+=1
            z['restored_then_bad']+=restored and seen_bad
            z['bad_under']+=not restored and seen_bad
            z['still_below']+=not restored and not seen_bad
            for j,t in enumerate(tail):
                win=t['gain']>0
                fail=deny(t['mix'],main)
                group('all',t,win)
                group('next' if j==0 else 'subsequent',t,win)
                group('single' if t['single'] else 'pieces',t,win)
                group('over' if (tail[j-1] if j else first_bad)['after']>=10 else 'under',t,win)
                group('denied' if fail else 'allowed',t,win)
                if not win:break
    for family in variants:
        q=summary[family]
        for key in p['sets'][family+'18']:
            v=p['runs'][key];ref=v['reference'];mode=v['mix']
            for o in p['offsets']:
                left,right=[a.settled(accounts[z,o],48)[:10] for z in [ref,key]]
                i=next((i for i,t in enumerate(left) if t['gain']<0),None)
                first=(i+1) if i is not None else len(left)
                assert list(map(a.trade,left[:first]))==list(map(a.trade,right[:first]))
                assert i is not None or len(right)==len(left)
                if i is None:continue
                bad=[t for t in right[first:] if t['gain']<0]
                for t in right[first:]:
                    assert not deny(t['mix'],mode)
                    if t['gain']<0:break
                for t in left[first:]:
                    reject=deny(t['mix'],mode)
                    if reject:
                        q['flag']+=1;q['good']+=t['gain']>0;q['pnl']+=t['gain']
                    if t['gain']>0:continue
                    q['prior']+=1;q['denied']+=reject
                    if bad:
                        q['same' if bad[0]['start']==t['start'] else 'other']+=1
                        if reject:q['same_veto' if bad[0]['start']==t['start'] else 'other_veto']+=1
                    else:q['complete' if len(right)==10 else 'incomplete']+=1
                    if family==main:
                        examples.append([t['start']//U,t['t'],int(reject),bad[0]['start']//U if bad else 0,len(right),int(left[first-1]['after']<10)])
                    break
    for k,q in sections.items():
        q['markets']=len(keys[k]);q['bad_markets']=len(keys[k+'-bad'])
    return dict(stages={k:a.clean(q) for k,q in sections.items()},summary={k:a.clean(q) for k,q in summary.items()},examples=examples)

def finalize(g,p):
    parts=[row.pop('mixture') for row in g['cause'].values()]
    detail={tag:part['stages'] for tag,part in zip(g['cause'],parts)}
    stages=defaultdict(Counter);summary=defaultdict(Counter);cases=defaultdict(Counter)
    for part in parts:
        for k,q in part['stages'].items():stages[k].update(q)
        for k,q in part['summary'].items():summary[k].update(q)
        for st,t,veto,alt,n,below in part['examples']:
            q=cases[st];q['n']+=1;q['veto']+=veto;q['first_below']+=below
            q['same' if alt==st else 'other' if alt else 'complete' if n==10 else 'incomplete']+=1
    for k,q in summary.items():
        t=g['conditions'][('clipguard-' if k.endswith('guard') else 'clip-')+k]['total']
        assert q['prior']==t['old_multi']==q['same']+q['other']+q['complete']+q['incomplete']
        assert q['complete']==t['averted_ok'] and q['incomplete']==t['averted_incomplete']
    z=stages['cycle'];u=stages['all']
    assert u['n']-u['won']==z['restored_then_bad']+z['bad_under']==sum(x['n'] for x in cases.values())
    assert z['not_below']+z['restored']+z['bad_under']+z['still_below']==z['first']
    assert len(cases)==u['bad_markets']
    g['mixture']=dict(stages=stages,summary=summary,by_day=detail,second={str(k):q for k,q in cases.items()})
    return g
