"""Paired accounting of calendar effects, independent of actual order handling."""
from collections import Counter
import arrival as a
import recovery as r
def pause(kind,seconds,prev,t,free):
    if not prev or t>=free+seconds*a.U:return False
    bad=prev[-1]['gain']<0
    if kind=='loss':return bad
    if kind=='first':return bad and sum(x['gain']<0 for x in prev)==1
    if kind=='win':return not bad
    if kind=='any':return True
    raise ValueError('pause')
def compare(accounts,d,p,tag):
    out={}
    for i in range(1,7):
        i=str(i);k,l='prefix'+i,'cool'+i
        q=Counter();info={}
        for off in p['offsets']:
            x,y=accounts[k,off],accounts[l,off]
            old,new=d[k][str(off)],d[l][str(off)]
            q.update(a.link(x,y,[old,new]))
            q['base']+=int(old['ok']);q['wait']+=int(new['ok'])
            q['b_low']+=int(old['free']<5);q['w_low']+=int(new['free']<5)
            q['two_before']+=int(bool(old['l2']));q['two_after']+=int(bool(new['l2']))
            q['earlier_cash']+=old['free'];q['later_cash']+=new['free']
            f,g=a.settled(x,48)[:10],a.settled(y,48)[:10]
            def key(t):return (t['t'],t['side'],t['price'])
            idx=0
            while idx<min(len(f),len(g)) and key(f[idx])==key(g[idx]):idx+=1
            if idx==len(f)==len(g):continue
            assert idx and f[idx-1]['gain']<0
            q['different']+=1
            if idx<len(f):
                z=f[idx];visible=z['t']*a.U-f[idx-1]['release_us']
                q['inside']+=int(visible<900*a.U)
                q['first_old']+=z['gain'];q['first_old_win']+=int(z['gain']>0)
                info[key(z)]=z['gain']
            if idx<len(g):
                z=g[idx];q['replacement']+=1
                q['first_new']+=z['gain'];q['first_new_win']+=int(z['gain']>0)
            q['base_extra']+=int(idx<len(f));q['from_idx']+=idx+1
        q['unique']=len(info);q['unique_net']=sum(info.values());q['unique_wins']=sum(gain>0 for gain in info.values())
        out[i]=a.clean(q)
    return out
def evaluate(panels,p):
    g=r.evaluate(panels,p)
    totals={}
    for i in range(1,7):
        q=Counter()
        for row in g['byday'].values():q.update(row[str(i)])
        assert q['base']+q['gained']-q['lost']==q['wait']
        totals[str(i)]=a.clean(q)
    g['waiting']=totals
    import terms
    return terms.finish(g,p)
def verify(p):
    q={**p,'runs':{**p['runs'],**p['verification_only']}}
    import terms
    assert r.verify(q) and terms.verify(q,r,a)
    tr={'price':.84,'cap':.84,'t':1,'q':5,'evidence_price':.81}
    public={a.U:{'1':[[.82,5]]}}
    assert not a.proof(tr,public,1,'paid') and a.proof(tr,public,1,'cap')
    assert a.proof(tr,{a.U:{'1':[[.81,5]]}},1,'paid')
    st=10**15;end=st+300*a.U;t=end-120*a.U
    arr=[t+a.U,t+a.U,.79,.80,100.,100.]
    fr=(t,[t,t,.84,.85,100.,100.],(.995,.90),{1:arr})
    for key,price in [('prefix1',.81),('cent1',.82),('limit1',.86)]:
        for px in [.81,.82]:
            account=r.Ledger(p,q['runs'][key],st)
            account.stats_on=True
            account.replay((st,end,'up',end+900*a.U),[fr],a.h.annotations([fr],end,p),{t:{'1':[[px,5]]}})
            assert bool(account.pref)==(px==.81)
            if account.pref:assert abs(account.pref[-1]['price']-price)<1e-6
            else:assert account.tags[-1]=='unconfirmed' and account.cash==10
            assert arr[3]==.80
    t=10**15;neg={'gain':-4};pos={'gain':.5}
    assert not pause('loss',900,[pos],t+1,t)
    assert pause('loss',900,[neg],t+1,t)
    assert not pause('loss',900,[neg],t+900*a.U,t)
    assert not pause('first',900,[neg,pos,neg],t+1,t)
    assert pause('first',900,[pos,neg],t+1,t)
    assert pause('any',900,[pos],t+1,t)
    return True
