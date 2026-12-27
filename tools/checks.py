"""Chronological offline experiment runner. No trading interface."""
from collections import Counter
import math
import engine as e
from engine import U

def kind(raw,limit,pad,room,want=5):
    reason='outside' if raw>limit+e.eps else 'buffer' if raw+pad>limit+e.eps else 'inside'
    if room+e.eps<want:reason+='_thin'
    return reason

def admit(mode,new,ok,one):
    if mode=='postonly' and not one:return True
    if mode in ('newer','refresh','postonly') and not new:return False
    if mode in ('within','refresh','postonly') and not ok:return False
    return True

def stop_here(mode,price,quantity):
    if mode=='priced':return price
    if mode=='shallow':return quantity
    assert mode=='joint'
    return price and quantity

def verify_retry():
    for a in [True,False]:
        for b in [True,False]:
            assert stop_here('joint',a,b)==(a and b) and stop_here('priced',a,b)==a and stop_here('shallow',a,b)==b
    assert [kind(px,.82,.01,size) for px,size in [(.83,6),(.83,2),(.82,5),(.82,4),(.81,4),(.81,6)]]==['outside','outside_thin','buffer','buffer_thin','inside_thin','inside']
    for a in (0,1):
        for b in (0,1):
            assert admit('newer',a,b,False)==a and admit('within',a,b,True)==b
            assert admit('refresh',a,b,False)==(a and b)
            assert admit('postonly',a,b,False) and admit('postonly',a,b,True)==(a and b)
    return True


class Track(e.Ledger):
    def __init__(self,p,v,start,stop=False):
        super().__init__({**p,**v},'primary',start)
        self.v=v
        if v.get("late"):self.lag=p["slow"]
        self.stop=stop
        self.events=Counter()
        self.retry_stats=Counter();self.retry_ids=[];self.first_reject=None
        self.tags=[]
        self.closed=None

    def market(self,row,frames):
        if self.v.get('regime'):self.r=self.p['old'] if row[0]<self.p['regime_at']*U else self.p['fee']
        if self.lock:return 'unresolved'
        if self.stop and len(self.pref)>=self.p['n']:return 'stopped'
        if not frames:return 'no_frame'
        if self.v['cadence']!='fast' and not any((row[1]-f[0])%(self.p['step']*U)==0 for f in frames):return 'no_frame' 
        p=self.p; v=self.v
        self.failed_caps={}
        rejected=[];clock_done=-1;checked=0
        observe=len(self.pref)<10 and row[0]<self.at+48*3600*U
        wait=-1;tries=0;last='no_signal'
        for frame in frames:
            t,b,f,arr=frame
            if t<=wait:continue
            # Only read a current received snapshot, not the simulated cause.
            if rejected and checked<len(rejected) and v.get('snapshot_gate'):
                if b[0]<=clock_done:continue
                checked=len(rejected)
                prior_side=rejected[-1][0]
                bound=self.failed_caps[prior_side][0]
                raw,size=e.offer(b,prior_side)
                affordable=raw+p['slip']<=bound+e.eps
                shallow=size*p['depth']+e.eps<p['min_qty']
                stop=stop_here(v['snapshot_gate'],affordable,shallow)
                if observe:
                    known=rejected[-1][1]=='depth'
                    self.retry_stats['checks']+=1
                    self.retry_stats['known']+=int(known)
                    self.retry_stats['local']+=int(affordable and shallow)
                    self.retry_stats['matched']+=int(known and affordable and shallow)
                    self.retry_stats['stops']+=int(stop)
                    self.retry_stats['stopped_known']+=int(stop and known)
                    self.retry_stats['delay']+=(t-clock_done)/U
                if stop:return 'veto'

            grid=(row[1]-t)%(p['step']*U)==0
            if v['cadence']=='normal' and not grid:continue
            if v['cadence']=='again' and not tries and not grid:continue
            if v.get('cooldown') and self.pref and t>self.release and self.pref[-1]['gain']<0 and t<self.release+v['cooldown']*U:
                last='cooldown'
                continue
            picked=self.propose([frame])
            if not picked:continue
            _,s,score,cap,_,_=picked
            if v.get('growth') and t>self.release:
                q=p['min_qty']
                debit=e.cost(cap,q,self.r)
                close=(b[2]+b[3])*.5
                book_p=close if s=='up' else 1-close
                prob=score*(1-v.get('shrink',0))+book_p*v.get('shrink',0)
                if debit<self.cash and prob*math.log1p((q-debit)/self.cash)+(1-prob)*math.log1p(-debit/self.cash)<=0:
                    if not tries:last='growth'
                    continue
            if rejected:
                assert clock_done<t
                fresh=b[0]>clock_done
                inside=e.offer(b,s)[0]+p['slip']<=cap+e.eps
                mode=v.get('retry_mode')
                one=False
                if mode=='postonly':
                    n=len(self.pref)%10
                    one=bool(n and sum(z['gain']<0 for z in self.pref[-n:])==1)
                if not admit(mode,fresh,inside,one):
                    self.declined=True
                    if observe:self.retry_stats['skip_seconds']+=1
                    continue
            w=f[1] if s=='up' else 1-f[1]
            unit=e.cost(cap,1,self.r)
            if cap+e.eps<v.get('min_cap',0) or cap>v.get('max_cap',1)+e.eps:
                if not tries:last='price_band'
                continue
            if ('confirm' in v and w<=v['confirm']) or (tries and 'recheck' in v and w<=v['recheck']) or (
                    v.get('require_margin') and w-unit+e.eps<v.get('margin',p['edge'])):
                self.events['blocked_later' if tries else 'blocked_initial']+=1
                if not tries:last='confirmation'
                continue
            if 'ceiling' in v and t>self.release:
                self.p['scale']=min(v['scale'],v['ceiling']/self.cash) if self.cash>0 else 0
                if v.get('size_rule') and self.p['scale']*self.cash+e.eps>=6:
                    import sizing
                    k=len(self.pref)%10
                    prev=self.pref[-k:] if k else []
                    origin=self.pref[-1-k]['release_us'] if len(self.pref)>k else self.at
                    if not sizing.fits(v,self.r,cap,prev,t,origin):self.p['scale']=0
            if v.get('cross') and self.lag in arr:
                z=list(arr[self.lag])
                ask,_=e.offer(z,s)
                if ask<=cap+e.eps and ask+p['slip']>cap+e.eps:
                    if s=='up':z[3]=round(cap-p['slip'],6)
                    else:z[2]=round(1-cap+p['slip'],6)
                    frame=(t,b,f,{self.lag:tuple(z)})
            alternative=False
            if v.get('boundary') and w>=p['threshold'] and w-unit+e.eps>=p['edge']:
                if self.lag in arr and e.offer(arr[self.lag],s)[0]<=cap+e.eps:
                    # Sensitivity only. Charge the full cap on a qualifying arrival.
                    z=list(arr[self.lag])
                    alternative=e.offer(z,s)[0]+p['slip']>cap+e.eps
                    if s=='up':z[3]=round(cap-p['slip'],6)
                    else:z[2]=round(1-cap+p['slip'],6)
                    frame=(t,b,f,{self.lag:tuple(z)})
            if v.get('paycap') and self.lag in arr:
                z=list(arr[self.lag])
                if e.offer(z,s)[0]+p['slip']<=cap+e.eps:
                    if s=='up':z[3]=round(cap-p['slip'],6)
                    else:z[2]=round(1-cap+p['slip'],6)
                    frame=(t,b,f,{self.lag:tuple(z)})
            base_price=None
            if 'charge_pad' in v and self.lag in arr:
                assert not v.get('paycap') and not v.get('boundary') and not v.get('cross')
                z=list(arr[self.lag])
                base_price=round(e.offer(z,s)[0]+p['slip'],6)
                if base_price<=cap+e.eps:
                    adjusted=round(min(cap,base_price+v['charge_pad']),6)
                    if s=='up':z[3]=round(adjusted-p['slip'],6)
                    else:z[2]=round(1-adjusted+p['slip'],6)
                    frame=(t,b,f,{self.lag:tuple(z)})
            if hasattr(self,'resume_obs') and t>self.release:
                self.resume_obs[0]=1
                self.resume_obs[1]|=int(e.cost(cap,5,self.r)>self.cash*.6+e.eps)
                self.resume_obs[2]|=int(e.cost(cap,5,self.r)>self.cash+e.eps)
            last=super().step(row,[frame]);tries+=1
            if last in ('positive','negative') and 'charge_pad' in v:
                tr=self.pref[-1]
                assert base_price is not None and base_price<=tr['price']+e.eps
                assert abs(tr['price']-min(cap,base_price+v['charge_pad']))<e.eps
                tr['evidence_price']=base_price
            if last in ('positive','negative'):
                prior=self.failed_caps.get(s)
                tr=self.pref[-1]
                assert abs(tr['cap']-cap)<e.eps and (not prior or t>prior[1])
                tr.update(raw_spot=w,retry_true=bool(prior),failed_cap=prior[0] if prior else None)
            if last in ('price','depth'):
                assert t<arr[self.lag][0]
                self.failed_caps[s]=(cap,arr[self.lag][0])
            if last in ('price','depth'):
                clock_done=arr[self.lag][0]+U*v.get('ack_time',0)
                raw,volume=e.offer(arr[self.lag],s)
                code=kind(raw,cap,p['slip'],volume*p['depth'])
                if not v.get('scale'):
                    assert code!='inside' and (last=='price')==('inside' not in code)
                elif code=='inside':code='six_thin'
                if hasattr(self,'attempts') and row[0] not in self.attempts:
                    self.attempts[row[0]]=[(t,s,cap,arr[self.lag][0],last),None]
                rejected.append((s,last,code,clock_done))
                if observe:
                    self.retry_stats['failures']+=1
                    self.retry_stats[code]+=1
                    if len(rejected)==1:
                        self.retry_stats['markets']+=1
                        losses=sum(x['gain']<0 for x in self.pref)
                        self.first_reject=(code,min(2,losses))
            if last in ('positive','negative'):
                tr=self.pref[-1]
                tr['rejects']=len(rejected)
                tr['prior_error']=rejected[-1][2] if rejected else None
                tr['first_error']=rejected[0][2] if rejected else None
                tr['repeated']=int(bool(rejected) and rejected[-1][0]==s)
                tr['since_ack']=(t-clock_done) if rejected else None
                tr['refresh']=int(b[0]>clock_done) if rejected else None
                tr['inside']=int(e.offer(b,s)[0]+p['slip']<=cap+e.eps) if rejected else None
                if rejected:
                    assert tr['since_ack']>0
                    if v.get('retry_mode') in ('no_price','no_depth','disable'):
                        assert v['retry_mode']!='disable'
                        assert all(('no_'+x[1])!=v['retry_mode'] for x in rejected)
            if hasattr(self,'assess'):self.assess(row,frame,picked,last)
            if last=='budget':
                self.events['notional_min' if cap*p['min_qty']+e.eps<self.amt else 'cash_cap']+=1
            self.events[last]+=1
            if last in ('positive','negative'):
                tr=self.pref[-1]
                assert tr['t']*U==t and t<tr['fill_us']<row[1]<=tr['release_us']
                if len(self.pref)>1:assert self.pref[-2]['release_us']<t
                assert self.cash>=-e.eps and tr['q']*cap+e.eps>=self.amt
                assert tr['q']>=p['min_qty']
                if not p['scale']:assert tr['q']==p['min_qty']
                if 'ceiling' in v:assert tr['q']<=v['ceiling']
                if tries>1 and 'recheck' in v:assert w>v['recheck']
                tr.update(try_n=tries,spot=round(w,6),rate=self.r)
                if v.get("paycap"):assert abs(tr['price']-cap)<e.eps
                if v['cadence']=='normal' or (v['cadence']=='again' and tries==1):assert grid
                if v.get('cooldown') and len(self.pref)>=2 and self.pref[-2]['gain']<0:assert t>=self.pref[-2]['release_us']+v['cooldown']*U
                assert tr['debit']<=(tr['after']-tr['gain'])*p['fraction']+.00001
                if tries>1:self.events['recovered']+=1
                return last
            if last in ('price','depth') and v.get('retry_mode') in ('disable','no_'+last):return last
            if not v.get('retry'):return last
            if last in ('price','depth'):wait=arr[self.lag][0]+U*v.get('ack_time',0)
            elif last in ('thin','budget','pending'):wait=t
            else:return last
        return last

    def totals(self,hours):
        limit=self.at+hours*3600*U
        done=[z for z in self.pref if z['release_us']<=limit]
        open_=[z for z in self.pref if z['fill_us']<=limit<z['release_us']]
        settled=done[-1]['after'] if done else self.p['cash']
        debit=sum(z['debit'] for z in open_)
        unresolved=bool(self.lock and self.lock['t']*U<=limit)
        if unresolved:debit+=self.lock['cost']
        assert len(open_)+unresolved<=1
        return dict(n=len(done),balance=settled,free=round(settled-debit,6),pending=len(open_)+int(unresolved),
                    wins=sum(z['gain']>0 for z in done),recovered=sum(z['try_n']>1 for z in done))

    def summarize(self,prints,detail,hours):
        n=self.p['n'];first=self.pref[:n];initial=self.p['cash']
        for tr in self.pref:
            a=tr['fill_us']
            qty=sum(vol for r,x,px,vol in prints.get((tr['start'],tr['side']),[])
                    if a<=x<=r<=a+self.p['witness']*U and px<=tr['cap']+e.eps)
            tr['volume']=round(qty,4)
            tr['supported']=qty+e.eps>=tr['q']
        tenth=first[-1] if len(first)==n else None
        s=dict(target=bool(tenth and tenth['release_us']<=self.at+48*3600*U and tenth['after']>initial),
               first_hours=tenth['hours'] if tenth else None,first_cash=tenth['after'] if tenth else None,
               first_wins=sum(z['gain']>0 for z in first),
               first_supported=sum(z['supported'] for z in first),ex_best=self.report()['first_ex_best'] if tenth else None,
               h48=self.totals(48),horizon=self.totals(hours),locked=bool(self.lock))
        if detail:
            s.update(start_us=self.at,h24=self.totals(24),trades=self.pref,counts=dict(Counter(self.tags)),
                first48=dict(Counter(self.tags[:576])),events=dict(self.events),signals=dict(self.m),
                initial=initial,unresolved=self.lock,after_last=round(self.cash,6))
        return s

def replay(root,source,p,stats):
    import milli,race,timing
    start=milli.epoch(p['days'][0])*U
    prints={};audit=Counter();profiles=p['profiles']
    loader=race.days if p['feed']=='race' else milli.days
    pairs={}
    for k,v in profiles.items():
        for h in p['offsets']:
            stamp=start+h*3600*U
            pairs[k,h]=(Track(p,v,stamp),Track(p,v,stamp,True))
    reasons={};codes={};obs=Counter()
    for i,item in enumerate(loader(root,source,p,prints,stats)):
        st,en,w,rec,book,spots,feeds=item
        assert st==start+i*300*U and en-st==300*U
        audit['markets']+=1
        audit['book']+=int(bool(book))
        audit['resolved']+=int(w in ('up','down') and bool(rec))
        rule=milli.market_rules.get(st//U)
        if rule:audit['reported_rate_'+str(rule[0])]+=1
        audit['opening_exact']+=int(any(x==st and r<=en for r,x,val in feeds['grid']))
        row,available=timing.views(item,p)
        # Matched eligibility, independent of signal, trade or outcome.
        before={fr[0] for fr in available['legacy']}
        after={fr[0] for fr in available['direct']}
        available['sameold']=[fr for fr in available['legacy'] if fr[0] in after]
        available['samenew']=[fr for fr in available['direct'] if fr[0] in before]
        for name,fr in available.items():obs[name]+=int(bool(fr))
        for (k,h),pair in pairs.items():
            if i<12*h or (h and i>=12*(h+48)):continue
            view=available[profiles[k]['source']]
            for tr in pair:
                tr.tags.append(tr.market(row,view))
    assert i==863
    out={}
    for (k,h),(live,halt) in pairs.items():
        assert halt.pref==live.pref[:10]
        assert len(live.tags)==(576 if h else 864)
        described=k in p['trace'] and h==0
        z=live.summarize(prints,True,48 if h else 72)
        snap=halt.totals(48)
        assert z['target']==(snap['n']==10 and snap['free']>10)
        rec={x:z[x] for x in ('target','first_hours','first_cash','first_wins','first_supported','ex_best','h48','horizon')}
        rec['stop48']=snap
        rec['positive48']=snap['n']==10 and snap['free']>10
        rec['robust']=bool(z['target'] and z['ex_best']>0)
        rec['support10']=bool(z['target'] and z['first_supported']==10)
        rec['unknown']=bool(live.lock)
        rec['cash_cap']=live.events['cash_cap'];rec['notional_min']=live.events['notional_min']
        if h==0:
            rec['counts']=z['counts'];rec['first48']=z['first48']
        if described:
            for tag in live.tags:codes.setdefault(tag,chr(65+len(codes)))
            rec['trace']=''.join(codes[tag] for tag in live.tags)
            rec['trades']=z['trades'][:50]
        elif k in p['trace']:
            rec['first10']=[[tr['start'],tr['t'],tr['release_us'],tr['gain'],tr['after']] for tr in z['trades'][:10]]
        out.setdefault(k,{})[str(h)]=rec
    return dict(blocks=out,quality=stats,integrity=audit,observations=obs,codes=codes,matched_prefix=True,
                synthetic_clock_and_future_invariance=timing.verify())
def run(root,config,source):
    import hashlib,traceback
    from pathlib import Path
    assert hashlib.sha256(Path(e.__file__).read_bytes()).hexdigest()==config['sha']
    result={}
    for key,days in config['base']['windows'].items():
        p={**config['base'],'days':days,'feed':config['base']['feeds'][key]}
        stats={}
        try:
            src={k:source[k] for k in (p['feed'],'labels')}
            result[key]=replay(root,src,p,stats)
        except Exception as exc:
            result[key]=dict(error=type(exc).__name__,diagnostic=str(exc).splitlines()[0][:180] if str(exc) and 'https' not in str(exc) else None,
                quality=stats,locations=[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)])
    return result
