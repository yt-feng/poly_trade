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
    used=sum(units(x['debit']) for x in prev)
    return used+units(e.cost(cap,6,r))<ceiling(v,r,len(prev)+1,t,origin)+credit(v,prev,6)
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
    if info:
        if q==6:
            assert v.get('size_rule') and fits(v,r,new,prev,t,origin)
            line+=credit(v,prev,6)-credit(v,prev,5)
        return new,[cap,used,line,units(e.cost(cap,q,r)),units(e.cost(new,q,r)),(origin+48*3600*e.U-t)//e.U]
    return new
def verify():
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
