"""Decision-only transforms; accounting only after replay."""
from collections import Counter
import engine as e
import flow
U=e.U

def tape(frames):
    history={};state={}
    for t,b,_,_ in frames:
        assert t not in history and b[0]<=t
        history[t]=b
        state[t]={}
        for side in ['up','down']:
            rows=[]
            for i in range(5):
                x=history.get(t-i*U)
                if x is None:break
                rows.append(flow.orient(x,side))
            bear=reverse=imb=False
            if len(rows)>=3:
                m=[(x[0]+x[1])/2 for x in rows[:3]]
                bear=m[0]<m[1]-e.eps and m[1]<m[2]-e.eps
                reverse=m[0]<m[1]-e.eps and m[1]>m[2]+e.eps
            if len(rows)==5:
                diffs=[x[2]-x[3] for x in rows]
                imb=5*diffs[0]<sum(diffs)-e.eps
            state[t][side]=(bear,reverse,imb)
    return state

def adjusted(v,side,cap,spot,features,prior,failed,r,margin,recent=(False,False,False)):
    policy=v['quote_rule']
    assert len(prior)<10
    loss=any(x['gain']<0 for x in prior)
    adverse=flow.avoid('jointq',features)
    soft=spot+e.eps<e.cost(cap,1,r)+margin
    if loss and ((policy in ('book','pair') and adverse) or (policy in ('spot','dual') and soft) or (policy=='union' and (soft or adverse))):
        return None
    bear,reverse,imb=recent
    if loss and ((policy=='fall' and bear) or (policy=='bounce' and reverse)):return None
    cut=v['delta'] if policy=='drift' and imb or policy=='lateflow' and loss and imb else 0.
    if policy in ('one','deeper','frozen'):cut=v['delta']
    if (policy=='rich' and cap>=v['pivot']) or (loss and policy=='post') or (loss and policy=='weak' and adverse) or (loss and policy=='cautious' and soft):cut=v['delta']
    if policy in ('either','both'):
        premium=cap>=v['pivot']
        if (premium or loss) if policy=='either' else (premium and loss):cut=v['delta']
    bound=round(cap-cut,6)
    if side in failed and policy in ('stick','pair','dual','union','first'):
        if policy=='first':return None
        bound=min(bound,failed[side][0])
    if bound<=0:return None
    return bound

def evaluate(a,accounts,d,p):
    out={}
    for key,v in p['runs'].items():
        row=Counter()
        ref=v['reference']
        for o in p['offsets']:
            base,acc=accounts[ref,o],accounts[key,o]
            x,y=d[ref][str(o)],d[key][str(o)]
            row.update(a.link(base,acc,[x,y]))
            left,right=(a.settled(q,48)[:10] for q in (base,acc))
            if v.get('unlock') or v.get('room') or v.get('guard') or v.get('quote_rule') in ('book','spot','weak','cautious','post','both'):
                n=x['l1'] or len(left)
                assert len(right)>=n
                assert [a.trade(t) for t in left[:n]]==[a.trade(t) for t in right[:n]]
                if not x['l1']:assert x['free']==y['free'] and x['n']==y['n']
            if x['l2']:
                row['repeat_saved']+=int(not y['l2'])
                row['repeat_saved_done']+=int(not y['l2'] and y['n']==10)
            row['new_repeat']+=int(not x['l2'] and bool(y['l2']))
            if not o:
                row['main_slots']+=len(right)
                for j,t in enumerate(right):
                    for k in ('all','retry' if t['retry_true'] else 'initial','cut' if t['cap']<t['orig']-e.eps else 'unchanged','post' if sum(b['gain']<0 for b in right[:j])==1 else 'other','vulnerable' if t['price']>t['orig']-.01+e.eps else 'survive'):
                        row[k+'_n']+=1;row[k+'_wins']+=int(t['gain']>0)
                        row[k+'_net']+=t['gain'];row[k+'_paid']+=t['price']
                    if t['retry_true'] and t['cap']>t['failed_cap']+e.eps:
                        row['raised']+=1;row['raised_net']+=t['gain']
            for changed,old in ((False,left),(True,right)):
                labs={t['start'] for t in (left if changed else right)}
                name='added' if changed else 'removed'
                for t in old:
                    if t['start'] not in labs:
                        row[name+'_won']+=int(t['gain']>0)
                        row[name+'_pnl']+=t['gain']
        out[key]=a.clean(row)
    return out

def finish(g,p):
    more={}
    for k in p['runs']:
        z=Counter()
        for row in g['effects'].values():z.update(row[k])
        assert abs(z['change']-z['pending_delta']-sum(z[t+'_net'] for t in ('same','shifted','switched','gone','new')))<.0001
        if p['runs'][k].get('quote_rule') in ('stick','pair','dual','union'):assert z['raised']==0
        more[k]=dict(z)
    g['totals']={k:{f:round(val,6) for f,val in z.items()} for k,z in more.items()}
    def pairs(tagset,profile,base):
        q=Counter()
        for t in tagset:
            for off in p['offsets']:
                outcomes=[]
                for variant in (base,profile):
                    group=[g['blocks'][t][k][str(off)] for k in p['sets'][variant+'18']]
                    outcomes.append(all(z['ok'] for z in group))
                    q[variant+'_all']+=int(outcomes[-1])
                    q[variant+'_min']+=min(z['free'] for z in group)
                    q[variant+'_early']+=int(all(z['ok'] for z in group[:6]))
                q['gained']+=int(outcomes==[False,True])
                q['lost']+=int(outcomes==[True,False])
                q['same']+=int(all(outcomes))
        return {n:round(x,6) for n,x in q.items()}
    g['paired']={}
    for base,k in p['contrast_keys']:
        z={'total':pairs(g['blocks'],k,base)}
        z.update({tag:pairs([tag],k,base) for tag in g['blocks']})
        for variant in (base,k):
            assert z['total'][variant+'_all']==g['joint'][variant+'18']['all']['passed']
        g['paired'][base+'-'+k]=z
    for key in ('effects','stages','byday','miss'):g.pop(key,None)
    for row in g['trace'].values():
        for k,v in row.items():row[k]=''.join(format(i,'x') for i in v)
    def totals(base,name,tags):
        q=Counter()
        for t in tags:
            for u,v in zip(p['sets'][base+'18'],p['sets'][name+'18']):
                for off in p['offsets']:
                    l,r=[g['blocks'][t][key][str(off)] for key in (u,v)]
                    q['n']+=1
                    for mark,rec in (('old_',l),('new_',r)):
                        q[mark+'cash']+=rec['free']
                        q[mark+'ten']+=int(rec['n']==10)
                        q[mark+'pass']+=int(rec['ok'])
                        q[mark+'fail9']+=int(not rec['ok'] and rec['wins']==9 and rec['n']==10)
                        q[mark+'multi']+=bool(rec['l2'])
                        q[mark+'six']+=bool(rec.get('extra'))
                        q[mark+'more']+=rec.get('extra',0)
                        q[mark+'time']+=rec['hours'] if rec['n']==10 else 0
                        q[mark+'above']+=int(rec['h48'][1]>10)
                        q[mark+'balance']+=rec['h48'][1]
                        q[mark+'low']+=int(rec['free']<5)
                    if l['l2'] and not r['l2']:
                        q['averted']+=1
                        q['averted_ok']+=int(r['ok'])
                        q['averted_incomplete']+=int(r['n']<10)
                    q['new_second']+=int(not l['l2'] and bool(r['l2']))
                    q['first_loss']+=int(l['l1']>0)
                    q['same_start']+=int(l['l1']==r['l1'])
                    q['faster']+=int(r['n']==l['n']==10 and r['hours']<l['hours'])
                    q['slower']+=int(r['n']==l['n']==10 and r['hours']>l['hours'])
                    q['added']+=int(r['ok'] and not l['ok'])
                    q['lost']+=int(l['ok'] and not r['ok'])
                    q['up']+=int(r['free']>l['free'])
                    q['down']+=int(r['free']<l['free'])
                    q['ten_new']+=int(r['n']==10 and l['n']<10)
                    q['ten_lost']+=int(r['n']<10 and l['n']==10)
        assert q['new_pass']-q['old_pass']==q['added']-q['lost']
        assert q['new_ten']-q['old_ten']==q['ten_new']-q['ten_lost']
        assert q['old_multi']-q['new_multi']==q['averted']-q['new_second']
        assert q['averted']==q['averted_ok']+q['averted_incomplete']
        if name=='postonly' and base=='clip':assert q['same_start']==q['n']
        for prefix in ('old_','new_'):
            q[prefix+'hours']=q[prefix+'time']/q[prefix+'ten'] if q[prefix+'ten'] else 0
            for label in ('cash','balance'):q[prefix+label]/=q['n']
        return {k:round(v,6) for k,v in q.items()}
    g['conditions']={}
    for base,k in p['contrast_keys']:
        z={'total':totals(base,k,g['blocks'])}
        dates=list(g['blocks'])
        assert len(dates)==10
        z.update({t:totals(base,k,[t]) for t in dates})
        z['without']=totals(base,k,[d for d in dates if d!=p['exclude']])
        z['recent']=totals(base,k,dates[7:])
        z['sensitivity']=[totals(base,k,[d for d in dates if d!=t]) for t in dates]
        g['conditions'][base+'-'+k]=z
    import signals
    import bookstate
    stats={}
    for name in ['clip']+p['room_profiles']:
        total=Counter()
        for z in g['cause'].values():total.update(z[name])
        if name=='clip':
            stats[name]={k:round(v,6) for k,v in total.items()}
            continue
        prefix='clipguard' if name=='observedguard' else 'clip'
        q=g['conditions'][prefix+'-'+name]['total']
        assert total['n']==q['n']==900
        assert total['ten_now']-total['ten_no']==q['new_ten']-q['old_ten']
        assert total['distinct_path']>=q['added']+q['lost']
        stats[name]={k:round(v,6) for k,v in total.items()}
    g['audit']=stats
    return g

def verify(p,r,a):
    st=10**15;en=st+300*U;t=en-120*U
    def fr(t,ask,late,down=False):
        def book(u,px):
            return [u,u,round(1-px if down else px-.01,6),round(1-px+.01 if down else px,6),110.,100.]
        return (t,book(t,ask),(.005,.1) if down else (.995,.90),{1:book(t+U,late)})
    def play(v,frames,px,down=False):
        z=r.Ledger(p,v,st);z.stats_on=True
        pub={f[0]:{'1':[[px,2],[px,3]]} for f in frames}
        z.replay((st,en,'down' if down else 'up',en+900*U),frames,a.h.annotations(frames,en,p),pub)
        return z
    v=p['runs']['cool1']
    for down in [False,True]:
        for cut in (0,.01,.02):
            plan={**v,'quote_rule':'one','delta':cut}
            for late in (.83,.84,.85):
                x=play(plan,[fr(t,.85,late,down)],.80,down)
                assert bool(x.pref)==(late+.01<=.86-cut+e.eps)
                if x.pref:
                    tr=x.pref[0];assert abs(tr['price']-late-.01)<e.eps and abs(tr['cap']-.86+cut)<e.eps
            assert not play(plan,[fr(t,.85,.80,down)],.82,down).pref
    fs=[fr(t,.84,.86),fr(t+U,.85,.80),fr(t+2*U,.86,.86)]
    assert play(v,fs,.80).pref[-1]['cap']==.87
    lock={**v,'quote_rule':'stick'}
    assert not play(lock,fs,.80).pref
    x=play(lock,[*fs,fr(t+4*U,.86,.84)],.80)
    assert x.pref[-1]['cap']==.85 and x.pref[-1]['t']==t//U+4
    feat=(-.5,-100,0,0,0)
    guard={**v,'quote_rule':'book'}
    assert adjusted(guard,'up',.89,.75,feat,[],{},.05,.02)==.89
    assert adjusted(guard,'up',.89,.75,feat,[{'gain':-3}],{},.05,.02) is None
    seq=[fr(t+i*U,ask,.84) for i,ask in enumerate([.84,.86,.85,.83,.82])]
    seq[-1][1][4]=90.
    both=tape(seq);last=seq[-1][0]
    assert both[t+2*U]['up']==(False,True,False) and both[last]['up']==(True,False,True)
    assert both[last]['down']==(False,False,False)
    assert tape(seq[:3])[t+2*U]==both[t+2*U]
    assert tape(seq[:3]+seq[4:])[last]['up']==(False,False,False)
    for name in ('either','both'):
        for before in ([],[{'gain':-1}]):
            for top in (False,True):
                cap=.9 if top else .89
                v={'quote_rule':name,'pivot':.9,'delta':.01}
                expected=(top or bool(before)) if name=='either' else (top and bool(before))
                assert abs(adjusted(v,'up',cap,.93,feat,before,{},.05,.02)-(cap-.01*int(expected)))<e.eps
    import sizing
    import signals
    import bookstate
    assert sizing.verify() and signals.verify(p) and bookstate.verify()
    v={**p['runs']['cool1'],'sizing':True,'clip':True,'charge_pad':1.}
    for down in (False,True):
        assert not play(v,[fr(t,.91,.89,down)],.81,down).pref
        assert not play(v,[fr(t,.91,.83,down)],.85,down).pref
        pos=play(v,[fr(t,.91,.83,down)],.84,down).pref[0]
        assert pos['cap']==pos['price']==.89 and pos['evidence_price']==.84
    for rule in ('average','single'):
        v={**p['runs']['cool1'],'sizing':True,'scale':.5,'ceiling':6,'size_rule':rule}
        for bal in (10.,11.99,12.,13.):
            for top in (.7,.84):
                for volume in (5,6):
                    acc=r.Ledger(p,v,st);acc.cash=bal;acc.stats_on=True
                    f=fr(t,top,.68)
                    acc.replay((st,en,'up',en+900*U),[f],a.h.annotations([f],en,p),{t:{'1':[[.69,volume]]}})
                    count=6 if bal>=12 and (top==.7 or rule=='average') else 5
                    if volume>=count:
                        assert acc.pref[0]['q']==count and acc.pref[0]['after']==round(bal+count-e.cost(.69,count,.05),6)
                    else:assert not acc.pref and acc.cash==bal
    return True

