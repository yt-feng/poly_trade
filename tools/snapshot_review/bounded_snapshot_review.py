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

def try_buy(row,plan,p,mode,cash,r,floor):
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
    if mode=='support' and pressure<depth:return 'lost_support'
    price=cost(paid,r)
    cap=math.floor(depth*p['depth']+EPS)
    budget=math.floor(cash*p['fraction']/price+EPS)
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

def run(rows,p,mode,r,floor,scaled=True,allow=False):
    cash=p['cash']
    log=record(rows[0][0])
    reasons=log['counts']
    release=0
    for row in rows:
        t,_,mid,c,pre,fav,delta,e,ent,ex=row
        plan=proposal(row,p,mode,cash,scaled)
        if not plan:continue
        reasons['signals']+=1
        if log['locked']:
            reasons['blocked']+=1
            continue
        if t<=release:
            reasons['waiting']+=1
            continue
        position=try_buy(row,plan,p,mode,cash,r,floor)
        if isinstance(position,str):
            reasons[position]+=1
            continue
        s,q,debit=position
        assert cash+EPS>=debit
        cash-=debit
        reasons['opened']+=1
        res=exit_at(row,p,s,q,r,allow)
        if isinstance(res,str):
            log['locked']=dict(decision=t,entry=ent[0],reason=res,q=q,debit=round(debit,6),observed_depth=ex[1][s][1][1] if ex else None)
            continue
        last,sale,idx=res
        assert t<ent[0]<last<c
        release=c+p['release']
        reasons['retry_success']+=int(idx>0)
        cash+=sale*q
        change=sale*q-debit
        log['pnl'].append(change)
        if len(log['prefix'])<p['n']:
            log['prefix'].append(dict(decision=t,entry=ent[0],exit=last,release=release,side=s,q=q,debit=round(debit,6),retry=idx,
                delta=round(change,6),after=round(cash,6),hours=round((release-log['start'])/3600,4)))
    assert reasons['opened']==len(log['pnl'])+int(bool(log['locked']))
    return finish(log,cash)

def pair(rows,p,r,floor,slip,depth):
    cash=p['cash']
    log=record(rows[0][0])
    m=log['counts']
    release=0
    for row in rows:
        t,_,mid,c,pre,fav,delta,e,ent,ex=row
        limits=[pre[s][0]+slip for s in S]
        if sum(limits)-2*slip<1-EPS:m['gross']+=1
        unit=sum(cost(x,r) for x in limits)
        if unit>=1-EPS or min(limits)<=0 or max(limits)>=1:continue
        m['net']+=1
        qmin=max(p['min_units'],math.ceil(floor/min(limits)-EPS))
        cap=math.floor(min(pre[s][1] for s in S)*depth+EPS)
        if cap>=qmin and unit*qmin<=p['cash']+EPS:m['fixed_budget']+=1
        if log['locked'] or t<=release:
            m['blocked']+=1
            continue
        q=min(cap,math.floor(cash/unit+EPS))
        if q<qmin:
            m['size_or_budget']+=1
            continue
        if ent is None:
            m['missing']+=1
            continue
        legs=[]
        for s,limit in zip(S,limits):
            price,vol=ent[1][s][0]
            amt=price+slip
            if 0<price and amt<=limit+EPS and vol*depth+EPS>=q and amt*q+EPS>=floor:
                legs.append((s,cost(amt,r)*q))
        if not legs:
            m['none']+=1
            continue
        before=cash
        cash-=sum(x[1] for x in legs)
        assert cash>=-EPS
        if len(legs)==1:
            s=legs[0][0]
            m['only_'+s]+=1
            response=exit_at(row,p,s,q,r,False)
            if isinstance(response,str):
                log['locked']=dict(side=s,q=q,decision=t,reason=response)
                continue
            cash+=response[1]*q
        else:
            m['both']+=1
            cash+=q
        release=c+p['release']
        log['pnl'].append(cash-before)
        if len(log['prefix'])<p['n']:
            log['prefix'].append(dict(decision=t,q=q,legs=len(legs),after=round(cash,6),delta=round(cash-before,6),hours=round((release-log['start'])/3600,4)))
    return finish(log,cash)

def review(root,p):
    rows=records(root,p)
    saved=[row for row in rows if row[7]!=None]
    high,low=p['fees']
    base,old=p['base_amount'],p['legacy_amount']
    out=dict(rows=len(rows),first=rows[0][0],last=rows[-1][0],saved_count=len(saved),live_orders_enabled=False,actual_fills=0,verified_canary_fills=0)
    out['saved']={tag:run(saved,p,'saved',fee,amt,True,allow) for tag,fee,amt,allow in [
        ('original_cost',high,base,True),('reduced_cost',low,base,True),('without_retry',high,base,False),
        ('legacy_floor',high,old,True),('shares_only',high,0,True)]}
    for key,g in [('all',rows),('late',rows[int(len(rows)*p['cut']):])]:
        block={}
        for mode in ['low','support','baseline']:
            block[mode]={tag:run(g,p,mode,r,base) for tag,r in [('original_cost',high),('reduced_cost',low)]}
        block['low']['amount_only']=run(g,p,'low',high,base,False)
        block['pair']={tag:pair(g,p,r,a,s,d) for tag,r,a,s,d in [
            ('original_cost',high,base,p['slip'],p['depth']),('reduced_cost',low,base,p['slip'],p['depth']),
            ('legacy_floor',high,old,p['slip'],p['depth']),('ideal',0,0,0,1)]}
        out[key]=block
    return out
