"""Bounded offline quote diagnostics. No account, trading or network dependencies."""
import csv
from collections import Counter
from datetime import datetime, timedelta
import math

def stamp(s):
    x=datetime.fromisoformat(s)
    if x.tzinfo is None:
        raise ValueError('missing clock')
    return x

def numeric(x):
    v=float(x)
    if not math.isfinite(v):
        raise ValueError('invalid number')
    return v

def select(f, p):
    # Decision inputs are deliberately restricted to prefix fields.
    asks={s:numeric(f[f'buy_{s}_price_2m']) for s in ('up','down')}
    if asks['up']==asks['down']:
        return None
    side=sorted(asks, key=asks.get)[p['side_rank']]
    delta=numeric(f['mid_up_prob_change_2m'])*(1 if side=='up' else -1)
    offering=numeric(f[f'buy_{side}_size_2m'])
    demand=numeric(f[f'sell_{side}_size_2m'])
    for x,(lo,hi) in [(asks[side],p['price_range']),(delta,p['change_range'])]:
        if not lo-1e-10<=x<=hi+1e-10:
            return None
    if min(offering,demand)<=0:
        return None
    return side,asks[side],demand>=offering*p['imbalance_min']

def snapshot(data,side,kind,target,close,p):
    if data[kind+'_quote_status']!='selected' or data[kind+'_full_book_valid']!='True':
        return None
    ts=stamp(data[kind+'_quote_ts'])
    if ts>=close or not 0<=(ts-target).total_seconds()<=p['tolerance']:
        return None
    # Source fields follow the taker's action. buy_size = ask, sell_size = bid.
    action='buy' if kind=='entry' else 'sell'
    price=numeric(data[f'{kind}_{action}_{side}_cents'])/100
    capacity=numeric(data[f'{kind}_{action}_{side}_size'])*p['depth_factor']
    if not 0<price<1 or capacity<0:
        return None
    return ts,price,capacity

def entry(d,side,ask,decision,close,cash,p):
    q=snapshot(d,side,'entry',decision+timedelta(seconds=p['entry_wait']),close,p)
    if q is None:
        return 'missing_entry'
    when,raw,depth=q
    paid=raw+p['slip']
    if not 0<paid<1 or paid>ask+p['limit_add']+1e-10:
        return 'limit'
    per=paid+p['fee']*paid*(1-paid)
    units=math.floor(min(depth,cash*p['budget_fraction']/per)+1e-10)
    if units<p['min_units'] or units*paid+1e-10<p['min_amount']:
        return 'entry_depth' if math.floor(depth+1e-10)<max(p['min_units'],math.ceil(p['min_amount']/paid-1e-10)) else 'budget'
    return when,raw,per,units

def closing(d,side,position,close,p):
    when,raw,per,units=position
    q=snapshot(d,side,'exit',when+timedelta(seconds=p['exit_wait']),close,p)
    if not q:
        return 'missing_exit'
    ts,price,depth=q
    if depth+1e-10<units:
        return 'thin_exit'
    px=price-p['slip']
    if not 0<px<1:
        return 'invalid_exit'
    return max(close+timedelta(seconds=p['release_delay']),ts),px-p['fee']*px*(1-px),price

def evaluate(rows,p,group):
    stats=Counter()
    attempted=Counter()
    locked=False
    lock_detail=None
    release=None
    start=rows[0][0]
    last=rows[-1][0]
    cash=p['cash']
    independent=[]
    quotes=[]
    prefix=[]
    n=0
    net=0.
    for decision,close,signal,d in rows:
        if not signal or (group=='target' and not signal[2]) or (group=='other' and signal[2]):
            continue
        side,ask,_=signal
        stats['signals']+=1
        # Matched price-only attribution, never credited to any portfolio.
        q=snapshot(d,side,'entry',decision+timedelta(seconds=p['entry_wait']),close,p)
        if q and q[1]+p['slip']<=ask+p['limit_add']+1e-10 and q[1]+p['slip']<1:
            exit_quote=snapshot(d,side,'exit',q[0]+timedelta(seconds=p['exit_wait']),close,p)
            if exit_quote and exit_quote[1]>p['slip']:
                a,b=q[1]+p['slip'],exit_quote[1]-p['slip']
                gross=exit_quote[1]-q[1]
                fee=p['fee']*(a*(1-a)+b*(1-b))
                quotes.append((gross,b-a-fee,fee))
        # Isolated fixed-cash diagnostics never feed back into the ledger.
        shadow=entry(d,side,ask,decision,close,p['cash'],p)
        if isinstance(shadow,str):
            attempted[shadow]+=1
        else:
            exit_obs=closing(d,side,shadow,close,p)
            if isinstance(exit_obs,str):
                attempted[exit_obs]+=1
            else:
                attempted['complete']+=1
                independent.append((exit_obs[2]-shadow[1],exit_obs[1]-shadow[2]))
        if locked:
            stats['blocked_by_lock']+=1
            continue
        if release is not None and decision<=release:
            stats['pending']+=1
            continue
        pos=entry(d,side,ask,decision,close,cash,p)
        if isinstance(pos,str):
            stats[pos]+=1
            continue
        when,price,cost,units=pos
        before=cash
        cash-=units*cost
        assert cash>=-1e-8
        stats['opened']+=1
        result=closing(d,side,pos,close,p)
        if isinstance(result,str):
            stats[result]+=1
            locked=True
            lock_detail=dict(before=round(before,6),debit=round(units*cost,6),units=units,
                             reason=result,decision=decision.isoformat(),entry=when.isoformat(),
                             exit=d['exit_quote_ts'],ask=price,bid_cents=d[f'exit_sell_{side}_cents'],
                             exit_size=d[f'exit_sell_{side}_size'])
            continue
        release,proceeds,_=result
        cash+=units*proceeds
        n+=1
        net+=cash-before
        if len(prefix)<p['n']:
            prefix.append(dict(elapsed_h=round((release-start).total_seconds()/3600,4),
                               units=units,after=round(cash,6),change=round(cash-before,6)))
    assert sum(attempted.values())==stats['signals']
    assert stats['opened']==n+int(locked)
    assert sum(stats[k] for k in ['pending','blocked_by_lock','limit','missing_entry','entry_depth','budget','opened'])==stats['signals']
    def mean(k):
        return round(math.fsum(r[k] for r in independent)/len(independent),8) if independent else None
    return dict(matched_prices_only=len(quotes),price_only_averages=[round(math.fsum(x[i] for x in quotes)/len(quotes),8) for i in range(3)] if quotes else None,
                scope=len(rows),first_decision=start.isoformat(),last_decision=last.isoformat(),
                ledger=dict(stats),completed=n,unresolved=int(locked),lock_detail=lock_detail,ending_liquid=round(cash,6),
                settled_change=round(net,6),prefix=prefix,isolated=dict(attempted),
                isolated_gross_per_unit=mean(0),isolated_net_per_unit=mean(1),
                isolated_positive=sum(v[1]>0 for v in independent))

def review(root,p):
    with (root/'features.csv').open() as a,(root/'quote-cash-domains.csv').open() as b:
        ordered=[]
        for f,d in zip(csv.DictReader(a),csv.DictReader(b),strict=True):
            assert f['market_id']==d['market_id'] and stamp(f['decision_ts'])==stamp(d['decision_ts'])
            for kind,act in [('entry','buy'),('exit','sell')]:
                if d[kind+'_quote_status']=='selected' and d[kind+'_available_shares']:
                    assert numeric(d[kind+'_available_shares'])==numeric(d[f"{kind}_{act}_{f['side']}_size"])
            decision=stamp(f['decision_ts'])
            close=stamp(f['market_close_ts'])
            assert decision==stamp(f['first_quote_ts'])+timedelta(seconds=120) and decision<close
            ordered.append((decision,f['slug'],f['market_id'],close,select(f,p),d))
    rows=[]
    seen=set()
    for decision,slug,_,close,signal,d in sorted(ordered,key=lambda r:r[:3]):
        if slug in seen:
            continue
        seen.add(slug)
        rows.append((decision,close,signal,d))
    cuts=[0]+[int(len(rows)*q) for q in p['cuts']]+[len(rows)]
    blocks=[rows[i:j] for i,j in zip(cuts,cuts[1:])]+[rows]
    reports=[{g:evaluate(block,p,g) for g in ['target','control','other']} for block in blocks]
    return dict(rows=len(ordered),distinct=len(rows),blocks=reports,model_fits=0,
                new_data=False,verified_canary_fills=0,actual_fills=0,live_orders_enabled=False)
