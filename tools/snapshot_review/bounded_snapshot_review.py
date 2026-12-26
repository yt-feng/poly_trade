"""Bounded historical event review. Offline only. No order interface."""
import csv, math
from collections import Counter
from datetime import datetime as dt
S=('up','down')
EPS=1e-8

def ts(v):
    z=dt.fromisoformat(v)
    assert z.tzinfo
    return int(z.timestamp())

def num(v):
    x=float(v)
    assert math.isfinite(x)
    return x

def cost(a,r):
    return a+r*a*(1-a)
def net(b,r):
    return b-r*b*(1-b)

def snapshot(d,k,target,close,p):
    if d[k+'_quote_status']!='selected' or d[k+'_full_book_valid']!='True':
        return None
    t=ts(d[k+'_quote_ts'])
    if t>=close or not target<=t<=target+p['tol']:
        return None
    return t, {s:tuple((num(d[f'{k}_{a}_{s}_cents'])/100,num(d[f'{k}_{a}_{s}_size'])) for a in ('buy','sell')) for s in S}

def records(root,p):
    keys={v[0]:v[1:] for v in p['signals']}
    assert len(keys)==len(p['signals'])
    ordered=[]
    with (root/'features.csv').open() as a,(root/'quote-cash-domains.csv').open() as b:
        for f,d in zip(csv.DictReader(a),csv.DictReader(b),strict=True):
            mid=f['market_id']
            t=ts(f['decision_ts'])
            c=ts(f['market_close_ts'])
            assert mid==d['market_id'] and t==ts(d['decision_ts'])==ts(f['first_quote_ts'])+120 and t<c
            fav=f['side']
            for k,act in [('entry','buy'),('exit','sell')]:
                if d[k+'_quote_status']=='selected' and d[k+'_available_shares']:
                    assert num(d[k+'_available_shares'])==num(d[f'{k}_{act}_{fav}_size'])
            prefix={s:(num(f[f'buy_{s}_price_2m']),num(f[f'buy_{s}_size_2m']),num(f[f'sell_{s}_size_2m'])) for s in S}
            estimate=None
            if mid in keys:
                side,t0,a0,e=keys[mid]
                assert side==fav and ts(t0)==t and abs(num(a0)-prefix[side][0])<EPS
                estimate=num(e)
            entry=snapshot(d,'entry',t+p['entry_wait'],c,p)
            ex=snapshot(d,'exit',entry[0]+p['exit_wait'],c,p) if entry else None
            ordered.append((t,f['slug'],mid,c,prefix,fav,num(f['mid_up_prob_change_2m']),estimate,entry,ex))
    seen=set()
    rows=[]
    for row in sorted(ordered,key=lambda r:r[:3]):
        if row[1] not in seen:
            rows.append(row)
            seen.add(row[1])
    assert sum(r[7]!=None for r in rows)==len(keys)
    return rows

def exit_at(row,p,side,q,r,allow):
    t,_,mid,c,pre,fav,delta,e,ent,ex=row
    if not ex:
        return 'missing'
    when=ex[0]
    price,size=ex[1][side][1]
    if price>p['slip'] and size*p['depth']+EPS>=q:
        return when,net(price-p['slip'],r),0
    if not allow or mid not in p['traces']:
        return 'thin_or_invalid'
    original,entry_time,trace=p['traces'][mid]
    if original!=side or ts(entry_time)!=ent[0] or len(trace)<2:
        return 'no_retry_witness'
    first=trace[0]
    if not first[2] or ts(first[2])!=when or abs(num(first[3])-price)>EPS or abs(num(first[4])-size)>EPS:
        return 'cannot_match'
    for i,arr,selected,bid,depth in trace[1:]:
        if i>p['max_retry'] or ts(arr)!=when+p['retry_wait'] or not selected:
            return 'bad_clock'
        when=ts(selected)
        if not ts(arr)<=when<=ts(arr)+p['tol'] or when>=c or when>ent[0]+p['exit_wait']+p['retry_end']:
            return 'bad_clock'
        if num(depth)*p['depth']+EPS>=q and num(bid)>p['slip']:
            return when,net(num(bid)-p['slip'],r),i
    return 'retry_exhausted'

def proposal(row,p,mode,cash,scaled):
    t,_,mid,c,pre,fav,delta,e,ent,ex=row
    if mode=='saved':
        if e is None: return None
        s=fav
    elif mode=='low':
        if pre[S[0]][0]==pre[S[1]][0]:return None
        s=min(S,key=lambda k:pre[k][0])
        a,ask,bid=pre[s]
        if not p['bounds'][0]-EPS<=a<=p['bounds'][1]+EPS or delta*(1 if s==S[0] else -1)>p['delta']+EPS or min(ask,bid)<=0 or bid<ask*p['imbalance']:
            return None
    else:
        s=fav
        a,ask,bid=pre[s]
        if mode=='support' and bid<ask*p['imbalance']:return None
    n=max(p['min_units'],math.floor(cash*p['scale']+EPS)) if scaled else math.inf
    return s,n

def try_buy(row,plan,p,mode,cash,r,floor,strict=False):
    t,_,mid,c,pre,fav,delta,e,ent,ex=row
    s,n=plan
    a,ask,bid=pre[s]
    if mode in ('support','baseline') and min(ask,bid)*p['depth']+EPS<n:
        return 'initial_depth'
    if not ent:return 'no_entry'
    (raw,depth),(_,pressure)=ent[1][s]
    paid=raw+p['slip']
    if not 0<raw<paid<1:return 'invalid'
    if mode=='saved':
        if not p['slip']<e<1 or net(e-p['slip'],r)-cost(paid,r)+EPS<p['edge']:
            return 'limit'
    elif raw>a+EPS:return 'limit'
    if not strict and mode=='support' and pressure<depth:return 'lost_support'
    price=cost(paid,r)
    cap=math.floor(depth*p['depth']+EPS)
    budget=math.floor(cash*p['fraction']/price+EPS)
    if strict:
        budget=math.floor(cash*p['fraction']/cost(a+p['slip'],r)+EPS)
        fixed=min(n,budget)
        if cap<fixed:return 'entry_depth'
        q=fixed
    else:
        q=min(cap,budget,n)
    if q<p['min_units'] or q*paid+EPS<floor:
        if cap<p['min_units'] or cap*paid+EPS<floor:return 'entry_depth'
        return 'budget_or_minimum'
    return s,q,q*price

def record(t0):
    return dict(start=t0,counts=Counter(),prefix=[],pnl=[],locked=None)

def finish(log,cash):
    pnl=log.pop('pnl')
    changes=[x['delta'] for x in log['prefix']]
    return dict(**log,n=len(pnl),wins=sum(x>0 for x in pnl),liquid=round(cash,6),
                closed_pnl=round(sum(pnl),6),without_best=round(sum(pnl)-max([0]+pnl),6),
                prefix_ex_best=round(sum(changes)-max([0]+changes),6),prefix_wins=sum(x>0 for x in changes))

def account(rows,p,strict,stress):
    r,rate=p['fees']
    cash=shadow=p['cash']
    release=0
    stats=Counter()
    prefix=[]
    pnl=[]
    lock=None
    start=rows[0][0]
    audit=[]
    for row in rows:
        t,_,mid,c,pre,fav,delta,e,ent,ex=row
        if lock:
            audit.append('locked')
            continue
        plan=proposal(row,p,'support',shadow,True)
        if plan is None:
            audit.append('no_signal')
            continue
        if t<=release:
            audit.append('waiting')
            continue
        if strict and (pre[fav][0]+p['slip']>=1 or pre[fav][0]*p['min_units']<p['base_amount']):
            audit.append('cap')
            continue
        pos=try_buy(row,plan,p,'support',shadow,r,p['base_amount'],strict)
        if isinstance(pos,str):
            audit.append(pos)
            continue
        s,q,debit=pos
        ask=ent[1][s][0][0]+p['slip']
        true_debit=round(q*cost(ask,rate),5)
        before=cash
        shadow-=debit
        cash-=true_debit
        assert cash+EPS>=shadow>=-EPS
        observed=exit_at(row,p,s,q,r,False)
        if isinstance(observed,str) or ex[1][s][1][0]<=p['slip']+stress or ask+stress>=1:
            lock=dict(t=t,reason=observed if isinstance(observed,str) else 'stress_price',q=q,debit=true_debit)
            audit.append('open')
            continue
        last,sale,_=observed
        bid=ex[1][s][1][0]-p['slip']
        proceeds=round(q*net(bid,rate),5)
        shadow+=sale*q
        cash+=proceeds
        assert cash+EPS>=shadow and release<t<ent[0]<last<c
        release=c+p['release']
        val=cash-before
        pnl.append(val)
        audit.append('win' if val>0 else 'loss')
        if len(prefix)<p['n']:
            prefix.append(dict(t=t,buy=ent[0],sell=last,release=release,hours=round((release-start)/3600,5),
                side=s,q=q,ask=round(ask,6),bid=round(bid,6),display=ex[1][s][1][1],debit=true_debit,
                proceeds=proceeds,after=round(cash,6),change=round(val,6),base=round(shadow,6),
                buffer=round(cash-shadow,6)))
    stats.update(audit)
    first=pnl[:p['n']]
    assert len(audit)==len(rows)
    return dict(start=start,stop=rows[-1][0],markets=len(rows),summary=stats,n=len(pnl),wins=stats['win'],
       lock=lock,liquid=round(cash,6),base=round(shadow,6),closed_net=round(sum(pnl),6),
       ex_best=round(sum(pnl)-max([0]+pnl),6),first_ex_best=round(sum(first)-max([0]+first),6),
       first_wins=sum(v>0 for v in first),prefix=prefix)

def review(root,p):
    rows=records(root,p)
    blocks={'full':rows,'late':rows[int(len(rows)*p['cut']):]}
    k=p['partitions']
    for i in range(k):
        blocks[str(i+1)]=rows[i*len(rows)//k:(i+1)*len(rows)//k]
    out={}
    for key,group in blocks.items():
        out[key]={'held':account(group,p,False,0),'precommitted':account(group,p,True,0),
                  'adverse':account(group,{**p,'slip':p['slip']+p['stress_tick']},False,0)}
    counts={}
    for method in ('held','precommitted','adverse'):
        samples=[out[str(i+1)][method] for i in range(k)]
        complete=[z for z in samples if z['n']>=p['n']]
        gains=[z for z in complete if z['prefix'][-1]['after']>p['cash']]
        counts[method]=dict(segments=k,completed=len(complete),positive=len(gains),
             robust=sum(z['first_ex_best']>0 for z in gains),unlocked=sum(z['lock']==None for z in gains))
    return dict(rows=len(rows),counts=counts,blocks=out,actual_fills=0,live_orders_enabled=False)
