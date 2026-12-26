"""Fixed-time best-quote differences and matched diagnostics for archived observations."""
from collections import Counter,defaultdict
from statistics import median,mean
import engine as e, flow
U=e.U
def observe(frames):
    h={};out={}
    for t,b,v,_ in frames:
        assert b[0]<=t and t not in h
        h[t]=(b,v[0])
        side='up' if v[0]>=.5 else 'down'
        cur=flow.orient(b,side)
        mid=(cur[0]+cur[1])/2
        def orient_score(x):return x if side=='up' else 1-x
        items=[]
        for i in range(6):
            pair=h.get(t-i*U)
            if pair is None:break
            items.append((flow.orient(pair[0],side),orient_score(pair[1])))
        fixed=[mid,cur[1]-cur[0],cur[2],cur[3],len(items)]
        if len(items)<6:
            out[t]=fixed+[None]*8
            continue
        book=[z[0] for z in reversed(items)]
        xb=xa=stable=0.
        for (u,w,oldb,olda),(x,y,B,A) in zip(book,book[1:]):
            db=B*(x>=u)-oldb*(x<=u)
            da=A*(y<=w)-olda*(y>=w)
            xb+=db;xa+=da
            stable+=(db if x==u else 0)-(da if y==w else 0)
        db=sum(z[2] for z in book[1:])/5
        da=sum(z[3] for z in book[1:])/5
        depth=(db+da)/2
        start=(book[0][0]+book[0][1])/2
        spread=book[0][1]-book[0][0]
        out[t]=fixed+[(xb-xa)/depth,xb/db,xa/da,mid-start,items[0][1]-items[-1][1],spread,stable/depth,(xb-xa-stable)/depth]
    return out

def exclude(m,x):
    mid,sp,B,A,n,net,buy,sell,move,model,old,fixed,changed=x
    if m=='opposed':return mid<.5-e.eps
    if m=='either':return exclude('opposed',x) or exclude('shock',x)
    if n<6:return False
    if m=='weak':return net < -e.eps
    if m=='shock':return net<=-1+e.eps
    if m=='bidloss':return buy<=-1+e.eps
    if m=='supply':return sell>=1-e.eps
    if m=='split':return move<=-old+e.eps and model>=-e.eps
    raise ValueError(m)

def verify():
    for side in ('up','down'):
        def f(i,b=.70,a=.71,B=100,A=100,s=.96):
            t=(1000+i)*U;v=s if side=='up' else 1-s
            x=[b,a,B,A] if side=='up' else [round(1-a,6),round(1-b,6),A,B]
            return (t,[t,t,*x],(v,v),{})
        fr=[f(i) for i in range(5)]
        def last(z):return observe(z)[1005*U]
        assert last(fr+[f(5)])[5]==0
        fall=fr+[f(5,.68,.69)]
        x=last(fall)
        assert x[5]==-2 and x[6]==-1 and x[7]==1 and x[11]==0 and x[12]==-2
        assert all(exclude(k,x) for k in ('weak','shock','bidloss','supply','split','either'))
        assert not exclude('opposed',x)
        assert not exclude('split',last(fr+[f(5,.68,.69,s=.93)]))
        assert not exclude('shock',last(fall[1:]))
        high=last(fr+[f(5,A=300)])
        assert high[11]==high[5] and high[12]==0 and exclude('supply',high) and not exclude('bidloss',high)
        assert exclude('opposed',last([f(5,.4,.45)]))
        assert last(fall+[f(6,.2,.3)])==x
    return True

def short(x):return None if x is None else round(x,7)
def byslot(a,accounts,p):
    slots=defaultdict(list);status={m:Counter() for m in p['checks']}
    for i,key in enumerate(p['sets']['clip18']):
        for off in p['offsets']:
            base=a.settled(accounts[key,off],48)[:10]
            seen=0
            for j,t in enumerate(base):
                lost=t['gain']<0
                if seen==1:
                    slots[t['start']//U].append((t,i,off,j+1))
                    for m,row in status.items():
                        veto=exclude(m,t['bookstate'])
                        if not (lost or veto):continue
                        other=p['sets'][m+'18'][i]
                        peer=accounts[other,off]
                        seq=a.settled(peer,48)[:10]
                        tr=next((u for u in seq if u['start']==t['start']),None)
                        if lost:
                            row['prior_loss']+=1
                            row['would_veto']+=veto
                            if tr:
                                row['reverse' if tr['side']!=t['side'] else 'same_time' if tr['t']==t['t'] else 'later' if tr['t']>t['t'] else 'earlier']+=1
                            else:row['absent']+=1
                            bad=[u for u in seq if u['gain']<0]
                            if len(bad)>=2:
                                row['same_second' if bad[1]['start']==t['start'] else 'replaced_second']+=1
                            else:row['recovered' if len(seq)==10 else 'unfinished']+=1
                        if veto:
                            mark='bad' if lost else 'good'
                            row[mark+'_veto']+=1
                            row[mark+'_same_market']+=int(bool(tr))
                            row[mark+'_same_direction']+=int(bool(tr) and tr['side']==t['side'])
                            if tr and tr['side']==t['side']:assert tr['t']!=t['t'] or sum(v['gain']<0 for v in seq if v['start']<tr['start'])!=1
                        if lost and not tr:
                            idx=(t['start']-peer.at)//(300*U)
                            assert 0<=idx<576
                            row['status_'+peer.tags[idx]]+=1
                if lost:seen+=1
                if seen>=2:break
    reps=[]
    for st,rows in sorted(slots.items()):
        t,i,off,rank=min(rows,key=lambda r:(r[0]['t'],r[1],r[2]))
        pos=sum(r[0]['gain']>0 for r in rows)
        bad=len(rows)-pos
        category='mixed' if pos and bad else 'bad' if bad else 'good'
        x=t['bookstate']
        reps.append(dict(st=st,decision=t['t'],side=t['side'],outcome=category,wins=pos,losses=bad,rank=rank,rule=p['sets']['clip18'][i],
            offset=off,pre=list(map(short,x)),flags=[m for m in p['checks'] if exclude(m,x)],score=t['score'],spot=t['spot'],
            cap=t['cap'],original=t['orig'],witness=t.get('evidence_price',t['price']),paid=t['price'],net=t['gain'],retry=int(t['retry_true']),
            left=t['left'],release=t['release_us']/U,seen=len(rows),first_tick=int(t['left']==p['start'])))
    return reps,status

def finish(g,p):
    allrows=[];pairs=[];counts=Counter();metrics={m:Counter() for m in p['checks']}
    for tag,part in g['cause'].items():
        rows=part['reps']
        for m,vals in part['status'].items():metrics[m].update(vals)
        for r in rows:
            r['tag']=tag;allrows.append(r)
            counts[r['outcome']]+=1
        for r in rows:
            if r['outcome']!='bad':continue
            choices=[x for x in rows if x['outcome']=='good' and x['side']==r['side'] and (x['left']<=62)==(r['left']<=62)
                     and abs(x['pre'][0]-r['pre'][0])<=.10+e.eps]
            if not choices:continue
            win=min(choices,key=lambda x:(abs(x['pre'][0]-r['pre'][0]),abs(x['left']-r['left']),abs(x['st']-r['st']),x['st']))
            pairs.append([r,win])
    assert len({r['st'] for r in allrows})==len(allrows)
    assert counts['bad']+counts['mixed']==g['diagnosis']['distinct']
    for m,c in metrics.items():
        q=g['conditions']['clip-'+m]['total']
        assert c['same_second']+c['replaced_second']+c['recovered']+c['unfinished']==q['old_multi']
        assert c['prior_loss']==sum(c[k] for k in ['earlier','later','same_time','reverse','absent'])==q['old_multi']
        assert c['recovered']==q.get('averted_ok',0) and c['unfinished']==q.get('averted_incomplete',0)
        assert c['bad_veto']==g['diagnosis']['metrics'].get(m+'_loss',0)
    def stats(rows):
        res={'n':len(rows)}
        if not rows:return res
        for i,key in enumerate(['mid','spread','bidqty','askqty','coverage','net','buy','sell','move','model','old','fixed','changed']):
            a=[r['pre'][i] for r in rows if r['pre'][i]!=None];res[key]=short(median(a)) if a else None
        for k in ['left','score','spot','original','paid','net_gain']:
            res[k]=short(median([r[k if k!='net_gain' else 'net'] for r in rows]))
        res['retried']=sum(r['retry'] for r in rows)
        res['first_tick']=sum(r['first_tick'] for r in rows)
        res['late']=sum(r['left']<=62 for r in rows)
        res['complete']=sum(r['pre'][4]==6 for r in rows)
        res['improved']=sum(r['witness']<r['original']-e.eps for r in rows)
        for m in p['checks']:res[m]=sum(m in r['flags'] for r in rows)
        return res
    obs={k:stats([r for r in allrows if r['outcome']==k]) for k in ['bad','good','mixed']}
    obs.update(paired_l=stats([x for x,y in pairs]),paired_w=stats([y for x,y in pairs]))
    usable=[(x,y) for x,y in pairs if x['pre'][4]==y['pre'][4]==6]
    obs.update(full_l=stats([x for x,y in usable]),full_w=stats([y for x,y in usable]))
    g['study']=dict(groups=obs,matched=[[r['st'],w['st']] for r,w in pairs],unique_controls=len({w['st'] for r,w in pairs}),status=metrics,
        pairwins={m:[sum(m in x['flags'] and m not in y['flags'] for x,y in usable),sum(m not in x['flags'] and m in y['flags'] for x,y in usable)] for m in p['checks']})
    return g
