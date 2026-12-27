"""Fixed horizon, integer fee-inclusive decisions. No order interface."""
from collections import Counter,defaultdict
from statistics import mean
import engine as e, sizing as s,arrival as a
M=e.U
assert M==1000000
def rules(variant):
    v={}
    if variant in ('combo','low'):v.update(branch='small',initial=True)
    if variant in ('clip','pass','combo'):v['recover']='pass' if variant=='pass' else 'clip'
    if variant in ('keep','drop'):v['excess']='pass' if variant=='drop' else 'clip'
    return v
def bind(z):
    z.v['target']=bound(z.v,z.pref)
def bound(v,h):
    n=len(h)
    if n>=10 and v.get('excess'):
        return (v['excess'],s.units(h[-1]['after'])-10*M)
    if n>=10 or not v.get('recover') or sum(q['gain']<0 for q in h)<2:return None
    left=10-n
    gross=s.units(h[-1]['after'])-10*M+5*M*left
    # Integer d strictly below this ceiling iff d * left < gross
    return (v['recover'],(gross+left-1)//left)
def allowed(v,r,cap):
    mark=v.get('target')
    if not mark or s.debit(cap,r)<mark[1]:return cap
    mode,line=mark
    if mode=='pass' or line<=s.debit(.20,r):return None
    val=s.max_tick(r,line)
    assert .2<=val<cap and s.debit(val,r)<line
    return val
def verify():
    for r in (.05,.07):
        line=s.debit(.74,r)
        assert allowed(dict(target=('pass',line)),r,.74) is None
        assert allowed(dict(target=('clip',line)),r,.74)==.73
        assert allowed(dict(target=('clip',line+1)),r,.74)==.74
        assert allowed(dict(target=('clip',0)),r,.74) is None
    a1=[dict(gain=-4.,after=6.),dict(gain=-2.,after=4.)]
    assert bound(rules('clip'),a1)==('clip',4250000)
    assert bound(rules('combo'),a1)==('clip',4250000)
    assert not bound(rules('drop'),a1)
    assert bound(rules('keep'),a1*5)==('clip',-6000000)
    return True
def validate(z):
    for i,t in enumerate(z.pref):
        x=bound(z.v,z.pref[:i])
        if x:
            assert s.units(e.cost(t['cap'],t['q'],t['rate']))<x[1]
            if i>=10:
                assert s.units(t['after'])>10*M
            else:
                assert s.units(t['debit'])*(10-i)<s.units(z.pref[i-1]['after'])+(10-i)*5*M-10*M
def continuation(table,p):
    out={}
    for hour in (48,72):
        for g in p['omit']:
            for j in range(18):
                for o in ([0] if hour==72 else p['offsets']):
                    ix=str(j)+'_'+str(o);r=table[g][ix]
                    for mode in ('','_keep','_drop'):
                        t=table[g+mode][ix]
                        for k in ('ok','hr','n','f','l1','l2'):assert t[k]==r[k]
                        n,cash,op=t['end'] if hour==72 else (t['n48'],t['cash'],t['open'])
                        paid=r['ok']
                        if mode and paid:assert cash>10
                        v=out.setdefault(g+mode+str(hour),Counter())
                        v.update(n=1,up=int(cash>10),cash=s.units(cash),count=n)
                        if not paid:continue
                        v.update(ok=1,better=int(cash>r['f']),worse=int(cash<r['f']),same=int(cash==r['f']),held=int(cash>10),
                            entered=int(n>10 or bool(op)),more=int(n>10),twenty=int(n>=20),paid=n-10,open=int(bool(op)),
                            stop=s.units(r['f']),after=s.units(cash))
    return out
def roll(rows,p):
    for scope in ('all','exclude','recent'):
        keys=list(rows['rows'])
        if scope=='recent':keys=keys[-3:]
        if scope=='exclude':keys=[k for k in keys if k!='dec10']
        for g in p['omit']:
            grid=defaultdict(Counter)
            for t in keys:
                for k,v in rows['rows'][t][g]['follow'].items():grid[k].update(v)
            rows[scope][g]['follow']=dict(grid)
    return rows

