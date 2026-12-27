"""Research-only summaries on shared risk sets, repeated record keys, and settled exits."""
from collections import Counter,defaultdict
from statistics import mean
import arrival as a,sizing as s
U=a.U

def active(v,prev,first):
    if not s.eligible(prev) or v.get('initial') and not first:return None
    mode=v.get('branch')
    if not mode or v.get('subsequent') and first:return None
    k=len(prev)+1
    available=s.units(prev[-1]['after'])*3//5
    room=4500000*k+s.credit(v,prev,5)-sum(s.units(y['debit']) for y in prev)
    tests={'all':True,'low':available<room,'high':available>=room,'index':k<=6,'small':available<5000000}
    confirm=v.get('prior_ack')
    if confirm and (prev[-1]['rejects']>0)!=(confirm=='retried'):return None
    return 'equal' if tests[mode] else None

def summary(values):
    n=len(values)
    if not n:return {'n':0}
    return dict(n=n,wins=sum(t['gain']>0 for t in values),cash=round(mean(t['after']-t['gain'] for t in values),6),
                cost=round(mean(t['debit'] for t in values),6),net=round(mean(t['gain'] for t in values),6))
def overlap(legs,func):
    cells=defaultdict(lambda:[[],[]])
    for k,low,t in legs:cells[func(k,t)][0 if low else 1].append(t)
    def block(seq):
        seq=list(seq)
        if not seq:return None
        avg=lambda side:round(mean(mean(t['gain'] for t in cell[side]) for cell in seq),6)
        return [len(seq),*[sum(len(cell[i]) for cell in seq) for i in [0,1]],avg(0),avg(1)]
    shared=[v for v in cells.values() if v[0] and v[1]]
    return dict(total=len(cells),common=block(shared),available=[sum(bool(v[i]) for v in cells.values()) for i in (0,1)],
                equal=[round(mean(mean(t['gain'] for t in v[i]) for v in cells.values() if v[i]),6) if any(v[i] for v in cells.values()) else None for i in (0,1)])

def examine(ac,table,p):
    rows=[];crossings=[];ret=defaultdict(Counter);cases=[]
    def brief(t):return [t['start']//U,t['t'],t['side'],t['q'],t['cap'],t['price'],t['gain'],t['after']]
    for j in range(18):
      for o in p['offsets']:
        ix=str(j)+'_'+str(o)
        base=a.settled(ac['base',j,o],48)
        for i,t in enumerate(base[:10]):
            if not s.eligible(base[:i]):continue
            k=i+1;cash=s.units(base[i-1]['after']);line=k*4500000-t['accounting'][1]
            low=cash*3//5<line
            assert line==cash-500000*k and low==(cash>1250000*k)
            assert k>6 or low
            assert not (low and k>=7) or cash*3//5>5000000
            rows.append([k,low,t])
        for g in p['track']:
            x=a.settled(ac[g,j,o],48);q=table[g][ix];c=ret[g]
            if not q['ok']:continue
            c['ok']+=1
            below=[i for i in range(10,len(x)) if x[i-1]['after']>10>=x[i]['after']]
            c['ever']+=int(bool(below))
            c['rebound']+=int(bool(below) and q['balance']>10)
            c['openonly']+=int(q['balance']>10>=q['cash'])
            c['remain']+=int(q['cash']>10)
            c['short']+=int(len(x)<20)
            c['later']+=int(q['both'] and q['balance']<=10)
            if q['balance']>10:continue
            c['out']+=1
            assert below
            i=below[-1];y=x[i]
            c['second' if i<20 else 'following']+=1
            c['repeated']+=int(len(below)>1)
            c['unfinished']+=int(len(x)<20)
            if g in ('base','small','initial'):
                crossings.append([g,j,o,i+1,len(below),x[i-1]['after'],q['f'],q['balance'],q['cash'],*brief(y),brief(x[below[0]])[0]])
        for l,r in [('base','small'),('scale','larger'),('unit','unitsmall'),('delay','delaysmall'),('joint','jointsmall')]:
            w,v=[a.settled(ac[g,j,o],48)[:10] for g in (l,r)]
            pos=0
            while pos<min(len(w),len(v)) and a.trade(w[pos])==a.trade(v[pos]):pos+=1
            if pos==max(len(w),len(v)):continue
            assert s.eligible(w[:pos])
            assert s.units(w[pos-1]['after'])*3//5<5000000
            left,right=table[l][ix],table[r][ix]
            if left['ok']!=right['ok']:
                cases.append([l,r,j,o,int(right['ok']),pos,w[pos-1]['after'],[brief(t) for t in w[pos:]],[brief(t) for t in v[pos:]]])
    return rows,crossings,dict(ret),cases

def aggregate(packs,p):
    rows=[];crossings=[];ret=defaultdict(Counter);examples=[]
    for tag,(legs,cx,z,cs) in packs.items():
        rows+=legs
        crossings.extend([[tag]+t for t in cx])
        examples.extend([[tag]+q for q in cs])
        for g,c in z.items():ret[g].update(c)
    def density(rows):
        def cell(k,l):
            seq=[t for i,low,t in rows if (not k or i==k) and low==l]
            q=summary(seq)
            if seq:
                q.update(contracts=len(set(t['start'] for t in seq)),could=sum(s.units(t['after']-t['gain'])*3//5<5000000 for t in seq),
                    actual=sum(s.units(t['after']-t['gain'])*3//5<t['accounting'][3] for t in seq),
                    reduced=sum(t['accounting'][4]<t['accounting'][3] for t in seq))
            return q
        return [[k,cell(k,True),cell(k,False)] for k in [0,*range(3,11)]]
    match={}
    specs=dict(position=lambda k,t:k,market=lambda k,t:t['start'],side=lambda k,t:(t['start'],t['side']),
        position_side=lambda k,t:(k,t['start'],t['side']),tick=lambda k,t:(t['start'],t['t'],t['side']),
        joint=lambda k,t:(k,t['start'],t['t'],t['side']),balance=lambda k,t:(k,s.units(t['after']-t['gain'])))
    for k,fn in specs.items():match[k]=overlap(rows,fn)
    attrib={}
    for g in ('base','small','initial'):
        by=defaultdict(list)
        for row in crossings:
            if row[1]!=g:continue
            by[row[10]].append(row)
        out=[]
        for st,r in by.items():
            out.append([st,r[0][0],len(r),len(set(t[3] for t in r)),len(set(t[2] for t in r)),len(set(t[11] for t in r)),len(set(t[12] for t in r)),sum(t[4]<=20 for t in r),
                 round(mean(t[6] for t in r),5),round(mean(t[16] for t in r),5),round(mean(t[17] for t in r),5)])
        out.sort(key=lambda v:(-v[2],v[0]))
        assert sum(x[2] for x in out)==ret[g]['out']
        attrib[g]=dict(n=len(out),top1=sum(t[2] for t in out[:1]),top3=sum(t[2] for t in out[:3]),top5=sum(t[2] for t in out[:5]),rows=out)
    for c in ret.values():
        assert c['ok']==c['remain']+c['openonly']+c['out'] and c['ever']==c['rebound']+c['out'] and c['out']==c['second']+c['following']
    return dict(density=density(rows),match=match,attrib=attrib,flow=dict(ret),examples=examples,crossings=crossings)

