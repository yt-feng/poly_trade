"""Group accounting in integer money. No order interface."""
from functools import lru_cache
import engine as e
M=1000000
def units(x):return round(x*M)
@lru_cache(maxsize=4096)
def debit(cap,r):return units(e.cost(cap,5,r))
@lru_cache(maxsize=16)
def slot(r):
    return max(debit(i/100,r) for i in range(1,100) if debit(i/100,r)<4500000)
def ceiling(v,r,k,t,origin):
    assert 1<=k<=10 and origin<=t
    limit=4500000*k
    if v.get('hold') and (not v.get('pace') or 10*(t-origin)>=k*48*3600*e.U):
        limit=45000000-(10-k)*slot(r)
    assert 4500000*k<=limit<=45000000
    return limit
def credit(v,prev,q):
    if not v.get('size_rule'):return 0
    bonus=sum(x['q']-5 for x in prev)+q-5
    assert 0<=bonus<=10
    if v['size_rule']=='average':return 900000*bonus
    assert v['size_rule']=='single'
    return M*max(0,bonus-1)
def fits(v,r,cap,prev,t,origin):
    if v.get('target') and units(e.cost(cap,6,r))>=v['target'][1]:return False
    used=sum(units(x['debit']) for x in prev)
    if v.get('allocation')=='equal' and eligible(prev):
        expected=used+units(e.cost(cap,6,r))+(9-len(prev))*debit(cap,r)
        if expected>=45000000+credit(v,prev,6):return False
    return used+units(e.cost(cap,6,r))<ceiling(v,r,len(prev)+1,t,origin)+credit(v,prev,6)
def liquid(v,r,prior,raw,top):
    mode=v.get('room')
    if not mode or not prior:return top
    losses=sum(t['gain']<0 for t in prior)
    if v.get('single_only') and losses!=1:return top
    if not losses or (mode=='once' and losses!=1) or (mode=='twice' and losses<2):return top
    assert mode in ('once','twice','any','touch') and v['fraction']==.6
    available=units(prior[-1]['after'])*3//5
    if debit(top,r)<=available or debit(.20,r)>available:return top
    lo=20;hi=min(99,(units(top)-1)//10000)
    if hi<lo:return top
    while lo<hi:
        mid=(lo+hi+1)//2
        if debit(mid/100,r)<=available:lo=mid
        else:hi=mid-1
    if mode=='touch' and lo/100+e.eps<raw-.01:return top
    assert lo/100<top and debit(lo/100,r)<=available and (lo==99 or debit((lo+1)/100,r)>available)
    return lo/100
def verify_room():
    v={'room':'any','fraction':.6}
    neg={'after':7.,'gain':-4.};pos={'after':7.,'gain':1.}
    assert liquid(v,.05,[],.94,.89)==.89
    assert liquid(v,.05,[pos],.94,.89)==.89
    assert liquid(v,.05,[neg],.94,.89)==.83
    assert liquid(v,.05,[neg],.94,.81)==.81
    assert liquid({**v,'room':'touch'},.05,[neg],.94,.89)==.89
    assert liquid({**v,'room':'touch'},.05,[neg],.84,.84)==.83
    assert liquid({**v,'room':'twice'},.05,[neg],.84,.84)==.84
    assert liquid({**v,'room':'once'},.05,[neg,neg],.84,.84)==.84
    assert liquid({**v,'room':'twice'},.05,[neg,neg],.84,.84)==.83
    assert liquid({**v,'room':'touch','single_only':True},.05,[neg,neg],.84,.84)==.84
    assert liquid({**v,'room':'touch','single_only':True},.05,[neg],.84,.84)==.83
    assert liquid(v,.05,[{**neg,'after':1.5}],.93,.89)==.89
    return True

def eligible(prev):
    return len(prev)>=2 and prev[-1]['gain']>0 and sum(x['gain']<0 for x in prev)==1

def limit(mode,k,used):
    if mode in ('step','skip'):return 4500000
    assert mode=='equal'
    return (45000000-used+10-k)//(11-k)

@lru_cache(maxsize=8192)
def max_tick(r,lim):
    low,high=0,99
    while low<high:
        mid=(low+high+1)//2
        if debit(mid/100,r)<lim:low=mid
        else:high=mid-1
    return low/100

def choose(v,r,cap,prev,t,origin,info=False,q=5):
    k=len(prev)+1
    used=sum(units(x['debit']) for x in prev)
    line=ceiling(v,r,k,t,origin)+credit(v,prev,5)
    before=debit(cap,r)
    new=cap
    if used+before>=line:
        if not v.get('clip'):return None
        low,high=0,min(99,(units(cap)-1)//10000)
        while low<high:
            mid=(low+high+1)//2
            if used+debit(mid/100,r)<line:low=mid
            else:high=mid-1
        if low<20:return None
        new=low/100
        assert new<cap and used+debit(new,r)<line and (cap<(low+1)/100 or line<=used+debit((low+1)/100,r))
    new=liquid(v,r,prev,cap,new)
    mode=v.get('allocation')
    if mode and eligible(prev):
        lim=limit(mode,k,used-credit(v,prev,5))
        if debit(new,r)>=lim:
            if mode=='skip':return None
            new=min(new,max_tick(r,lim))
            if new<.20:return None
        assert debit(new,r)<lim
    if v.get('target'):
        import targets
        new=targets.allowed(v,r,new)
        if new is None:return None
    if info:
        if q==6:
            assert v.get('size_rule') and fits(v,r,new,prev,t,origin)
            line+=credit(v,prev,6)-credit(v,prev,5)
        return new,[cap,used,line,units(e.cost(cap,q,r)),units(e.cost(new,q,r)),(origin+48*3600*e.U-t)//e.U]
    return new
def verify():
    assert verify_room()
    def parse(k,paid,top,sec=0,**v):
        return choose(v,.05,top,[{'debit':4.5}]*(k-2)+[{'debit':round(paid-(k-2)*4.5,6)}],sec*e.U,0)
    assert parse(8,31.4775,.9,clip=True)==.89
    assert parse(8,31.4775,.9) is None
    assert parse(8,31.4775,.9,hold=True)==.90
    assert parse(10,40.4775,.9,hold=True,clip=True)==.89
    assert parse(8,31.4775,.9,138239,hold=True,pace=True) is None
    assert parse(8,31.4775,.9,138240,hold=True,pace=True)==.9
    assert choose({'clip':True},.05,.9,[],0,0)==.89
    assert choose({'clip':True},.05,.88,[],0,0)==.88
    assert choose({'clip':True},.05,.901,[],0,0)==.89
    for rate in (.05,.07):
        for k in range(1,11):
            for name in ({},{'hold':True},{'hold':True,'pace':True}):
                line=ceiling(name,rate,k,48*3600*e.U,0)
                assert line+(10-k)*slot(rate)<=45000000
                if k==10:assert line==45000000
    for rule in ('average','single'):
        v={'size_rule':rule}
        for n in range(11):
            hist=[{'q':6}]*n+[{'q':5}]*(10-n)
            total=45000000+credit(v,hist[:-1],hist[-1]['q'])
            if rule=='single':assert total==(sum(t['q'] for t in hist)-max(t['q'] for t in hist))*M
            else:assert total==(50+n)*900000
        assert fits(v,.05,.82,[{'debit':3.7,'q':5}],1,0)
        assert not fits(v,.05,.96,[{'debit':4.49,'q':5}],1,0)
    return True
