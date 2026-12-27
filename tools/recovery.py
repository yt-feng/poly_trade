"""Finite-horizon cash eligibility audit. Backtest only."""
import os,math
from collections import defaultdict,Counter
import arrival as a,coherence as c,engine as e,horizon as h
from statistics import median,mean
U=e.U
def allow(rule,B,C,k,spent,losses,spread,vol,spot,cap,fee):
    if rule=='same':return losses>0 or k==9 or .60*(B-C)+e.eps>=C
    if rule=='reserve':return losses>0 or k==9 or .60*(B-C)+e.eps>=4.50
    if rule=='all8':return spent+a.units(C)<4000000*(k+1)
    if rule=='after':return not losses or spent+(10-k)*a.units(C)<40000000
    if rule=='flex':return not losses or spent+a.units(C)<40000000
    if rule=='spare':return losses<1 or k==9 or B-C>=5-e.eps
    if rule=='spot':return spot-e.cost(cap,1,fee)+e.eps>=.02
    if rule=='narrow':return spread<=.01+e.eps
    if rule=='size':return vol>=100-e.eps
    if rule=='match':return spread<=.01+e.eps and vol>=100-e.eps
    if rule=='switch':return not losses or (spread<=.01+e.eps and vol>=100-e.eps)
    if rule in ('cool','pause'):return True
    assert not rule
    return True
def count(q,score,win,net=0):
    q['n']+=1;q['wins']+=win;q['score']+=score;q['square']+=(score-win)**2;q['net']+=net
def metrics(q):
    n=q['n']
    if not n:return {'n':0}
    return dict(n=n,wins=q['wins'],score=a.money(q['score']/n),actual=a.money(q['wins']/n),gap=a.money((q['score']-q['wins'])/n),brier=a.money(q['square']/n),net=a.money(q['net']))
def levels(vol,cap,spread,score,spot):
    return ['all','thin' if vol<100 else 'deep','expensive' if cap>=.9 else 'cheap','tight' if spread<=.01+e.eps else 'wide','top' if score>=.99 else 'ordinary','spot_ok' if spot>=.95 else 'spot_low']
def early(v,prev,side,t,release):
    if not prev or prev[-1]['gain']>=0 or t>=release+900*U:return False
    mode=v.get('unlock')
    if not mode or sum(q['gain']<0 for q in prev)!=1:return True
    assert release==prev[-1]['release_us']<t
    assert mode in ('turn','follow','both')
    same=prev[-1]['side']==side
    return not (mode=='both' or (mode=='follow')==same)

def verify_unlock():
    t=1000*U
    z={'gain':-4,'side':'up','release_us':t}
    for key,b1,b2 in [(None,True,True),('turn',True,False),('follow',False,True),('both',False,False)]:
        v={'unlock':key}
        assert early(v,[z],'up',t+U,t)==b1 and early(v,[z],'down',t+U,t)==b2
        assert early(v,[z,z],'up',t+U,t) and early(v,[z,z],'down',t+U,t)
        assert not early(v,[z],'up',t+900*U,t)
        assert not early(v,[{**z,'gain':.2}],'up',t+U,t)
    return True

def debug_next(self,tr):
    prev=(len(self.pref)-1)%10
    info=[None,None,0]
    if not prev or self.v.get('rule')!='cool':return info
    group=self.pref[-prev-1:-1]
    if sum(x['gain']<0 for x in group)!=1:return info
    t=tr['t']*U
    last=group[-1]
    assert t>last['release_us']
    if last['gain']<0 and t<last['release_us']+900*U:
        assert not early(self.v,group,tr['side'],t,last['release_us'])
        info[2]=1 if last['side']==tr['side'] else -1
    for j,lag in enumerate([1,5]):
        ts=((tr['fill_us']+U-1)//U+lag)*U
        b=self.hist['pressure'].get(ts)
        if b is not None:
            m=b[0] if self.prev[ts][0]==tr['side'] else 1-b[0]
            info[j]=round(m-tr['debit']/tr['q'],7)
    return info


def explain(self,row):
    if not self.first_reject:return
    code,nloss=self.first_reject
    bank=self.retry_stats
    def count_key(name,value=1):
        bank['seen_'+name]+=value
        bank['recovery_'+code+'_'+name]+=value
        bank['stage'+str(nloss)+'_'+name]+=value
    count_key('all')
    last=self.tags[-1]
    if last not in ('positive','negative'):
        count_key('unseen' if last=='unconfirmed' else 'other')
        return
    tr=self.pref[-1]
    assert tr['first_error']==code
    if tr['release_us']>self.at+48*3600*U:
        count_key('pending')
        return
    count_key('fill')
    count_key('win',int(tr['gain']>0))
    count_key('gain',tr['gain'])
    count_key('same',tr['repeated'])
    count_key('bad2',int(nloss==1 and tr['gain']<0))
    count_key('fresh',tr['refresh'])
    count_key('fits',tr['inside'])
    count_key('both',tr['refresh']*tr['inside'])
    count_key('seconds',tr['since_ack']/U)
    count_key('debit',tr['debit'])
    self.retry_ids.append((row[0],code,nloss,tr['gain']>0))


class Ledger(a.Ledger):
    def __init__(self,p,v,start):
        super().__init__(p,v,start)
        self.blocked=[];self.stages=defaultdict(Counter);self.policy_blocked=0
    def propose(self,frames):
        pick=super().propose(frames)
        if not pick:return None
        t,side,score,cap,vol,arr=pick
        if t<=self.release:return pick
        if self.v.get('restore_twice') and self.hist['confirmed'].get(t-U)!=side:
            self.declined=True;self.skipped=True
            return None
        from waiting import pause
        rule=self.v.get('rule')
        if not rule:return pick
        k=len(self.pref)%10
        prev=self.pref[-k:] if k else []
        if prev:assert prev[-1]['release_us']<t
        losses=sum(q['gain']<0 for q in prev)
        spent=sum(a.units(q['debit']) for q in prev)
        b=frames[0][1];spot=frames[0][2][1];spot=spot if side=='up' else 1-spot
        if not allow(rule,self.cash,e.cost(cap,5,self.r),k,spent,losses,b[3]-b[2],vol,spot,cap,self.r) or (
           rule=='cool' and early(self.v,prev,side,t,self.release) or rule=='pause' and pause(self.v['kind'],self.v['duration'],prev,t,self.release)):
            self.declined=True;self.skipped=True
            return None
        if not k and self.v.get('carry') and self.pref and early(self.v,self.pref[-1:],side,t,self.release):
            self.declined=True;self.skipped=True
            return None
        if self.pass_market:return None
        if self.v.get('filter_event') and len(self.pref)<10 and self.cash*.6>=5:
            import replacement
            visible=replacement.flags(self.hist['pressure'][t],spot,cap,self.r)
            if replacement.decline(self.v['filter_event'],visible):
                self.declined=True;self.skipped=True
                return None
        if self.v.get('screen_name'):
            import retention
            f=retention.flags(self.cash,side,score,spot,cap,self.r,self.hist['past'][t])
            if not retention.allow(self.v['screen_name'],f):
                if self.v['screen_name'] in ('bar','whole'):self.pass_market=True
                self.declined=True;self.skipped=True
                return None
        if self.v.get('mix') and losses==1:
            import mixture
            z=mixture.measures(b,frames[0][2],side,cap,self.r,self.p['edge'])
            if mixture.deny(z,self.v['mix']):
                self.declined=True;self.skipped=True;self.denied.add(t)
                return None
        mode=self.v.get('guard')
        if mode and losses==1:
            import signals
            import bookstate
            if bookstate.exclude(mode,self.hist['pressure'][t]):
                self.declined=True;self.skipped=True;self.denied.add(t)
                return None
        if hasattr(self,'quotes') and self.firstproposed is None and len(self.pref)<10 and t<self.at+48*3600*U:
            self.firstproposed=[t//U,int(side=='up'),a.units(cap),int(e.cost(cap,5,self.r)<=self.cash*.6+e.eps)]
        return pick
    def assess(self,row,frame,pick,last):
        # Diagnostics only. Called after a hypothetical attempt, before retry. Never mutates order state.
        st,en,w,r=row
        t,side,score,cap,vol,arr=pick
        if t>=self.at+48*3600*U or last=='pending':return
        n=len(self.pref)-int(last in ('positive','negative'))
        if n>=10:return
        if not self.seen_attempt and self.stats_on and w and r:
            self.seen_attempt=True
            win=int(w==side)
            count(self.stages['opportunity'],score,win)
            if last not in ('thin','budget'):
                count(self.stages['affordable'],score,win)
                if last in ('positive','negative') and a.proof(self.pref[-1],self.public_now,self.lag,self.v['mode']):
                    count(self.stages['immediate'],score,win,self.pref[-1]['gain'])
        if last!='budget' or self.cash_miss or not n:return
        if cap*5+e.eps<self.p['amount'] or e.cost(cap,5,self.r)<=self.cash*.60+e.eps or self.lag not in arr:return
        op=arr[self.lag];ask,size=e.offer(op,side);px=round(ask+self.p['slip'],6)
        if px>cap+e.eps or size*self.p['depth']+e.eps<5:return
        if self.v.get('paycap'):px=cap
        fake={'price':px,'cap':cap,'q':5,'t':t//U}
        if not a.proof(fake,self.public_now,self.lag,self.v['mode']):return
        if op[0]+U>self.at+48*3600*U:return
        loss=sum(z['gain']<0 for z in self.pref)
        self.cash_miss=[n,loss,int(e.cost(cap,5,self.r)<=self.cash+e.eps),t//U,a.money(self.cash),a.money(e.cost(cap,5,self.r))]
    def replay(self,row,frames,obs,public):
        self.firstproposed=None;self.pass_market=False;self.denied=set();self.seen_attempt=False;self.cash_miss=None;self.skipped=False
        self.first_reject=None
        super().replay(row,frames,obs,public)
        explain(self,row)
        if self.cash_miss and self.tags[-1] not in ('positive','negative','unknown'):self.blocked.append(self.cash_miss)
        if self.skipped and len(self.tags)<=576:self.policy_blocked+=1
        if self.tags[-1] not in ('positive','negative'):return
        tr=self.pref[-1];t=tr['t']*U
        tr['signals']=self.hist['states'][t]
        tr['drops']=len(self.denied)
        tr['bookstate']=self.hist['pressure'][t]
        tr['post']=debug_next(self,tr)
        if self.v.get('guard'):
            import signals
            k=(len(self.pref)-1)%10
            if sum(x['gain']<0 for x in self.pref[-k-1:-1])==1:
                import bookstate
                assert not bookstate.exclude(self.v['guard'],tr['bookstate'])
        frame=next(x for x in frames if x[0]==t)
        b=frame[1];spot=frame[2][1];spot=spot if tr['side']=='up' else 1-spot
        if 'past' in self.hist:
            import retention
            m=frame[2][0] if tr['side']=='up' else 1-frame[2][0]
            tr['check']=retention.flags(tr['after']-tr['gain'],tr['side'],m,spot,tr['cap'],self.r,self.hist['past'][t])
            assert not self.pass_market
            if self.v.get('screen_name'):assert retention.allow(self.v['screen_name'],tr['check'])
        vol=e.offer(b,tr['side'])[1]
        import mixture
        tr['mix']=mixture.measures(b,frame[2],tr['side'],tr['cap'],self.r,self.p['edge'])
        tr['single']=int(a.proof(tr,self.public_now,self.lag,'unit'))
        if self.v.get('mode')=='unit':assert tr['single']
        tr['pre']=[round(b[3]-b[2],6),round(vol,4),round(spot,6),round(tr['after']-tr['gain'],6)]
        if self.stats_on and len(self.pref)<=10 and tr['release_us']<=self.at+48*3600*U:
            prior=self.pref[:-1];loss=sum(t['gain']<0 for t in prior)
            win=int(tr['gain']>0)
            count(self.stages['settled'],tr['score'],win,tr['gain'])
            if prior and prior[-1]['gain']<0 and loss==1:count(self.stages['next'],tr['score'],win,tr['gain'])
            for key in levels(vol,tr['orig'],b[3]-b[2],tr['score'],spot):
                section='before' if loss==0 else 'after' if loss==1 else 'later'
                count(self.stages[section+'_'+key],tr['score'],win,tr['gain'])
def desc(acc,o):
    z=a.describe(acc,o)
    ten=a.settled(acc,48)[:10];bad=[i+1 for i,t in enumerate(ten) if t['gain']<0]
    first=bad[0] if bad else 0;second=bad[1] if len(bad)>1 else 0
    z.update(l1=first,l2=second,b1=ten[first-1]['after'] if first else None,b2=ten[second-1]['after'] if second else None,
        hit=len(acc.blocked),late=sum(x[0]==len(ten) and not z['pending'] for x in acc.blocked),
        pct=sum(x[0]==len(ten) and x[2] and not z['pending'] for x in acc.blocked),rule=acc.policy_blocked)
    z['why']='ok' if z['ok'] else 'many' if z['n']==10 and second else 'one' if z['n']==10 else 'open' if z['pending'] else 'percent' if z['pct'] else 'cash' if z['late'] else 'other'
    if acc.v.get('debits')=='prefix' and acc.v.get('size_rule')!='average':assert z['why']!='one'
    if acc.v.get('rule')=='all8' and z['n']==10 and z['wins']>=8:assert z['ok']
    if acc.v.get('sizing') and not acc.v.get('size_rule'):
        z['cut']=sum(t['cap']+e.eps<t['accounting'][0] for t in ten)
        z['over']=sum(t['accounting'][1]+t['accounting'][4]>=4500000*j for j,t in enumerate(ten,1))
        z['used']=sum(t['accounting'][1]+a.units(t['debit'])>=4500000*j for j,t in enumerate(ten,1))
    return z
def summary(d,p):
    stats=a.stats(d,p)
    tags=list(d)
    for k,v in p['runs'].items():
        for field,tags0,off in [('all',tags,p['offsets']),('main',tags,[0]),('earlier',tags[:7],p['offsets']),('later',tags[7:],p['offsets'])]:
            x=[d[t][k][str(o)] for t in tags0 for o in off]
            y=[d[t][v['reference']][str(o)] for t in tags0 for o in off]
            bad=[z for z in x if z['l1']]
            q=stats[k][field]
            ups=[row for row in x if row.get('extra',0)]
            q.update(sized=len(ups),shares=sum(z['extra'] for z in ups),sizedok=sum(z['ok'] for z in ups),
                delta=a.money(sum(z['free']-b['free'] for z,b in zip(x,y))),
                increased=sum(z['free']>b['free'] for z,b in zip(x,y)),
                decreased=sum(z['free']<b['free'] for z,b in zip(x,y)))
            q.update(why=dict(Counter(z['why'] for z in x)),first=len(bad),second=sum(bool(z['l2']) for z in bad),
                early=sum(z['l1']==1 for z in bad),resumed=sum(z['n']>z['l1'] for z in bad),
                chance=sum(z['l1']<10 for z in bad),b1low=sum(z['b1']<7.5 for z in bad),b2low=sum(z['l2'] and z['b2']<5 for z in bad),
                first_pass=sum(z['ok'] for z in bad),two_pass=sum(z['ok'] and z['n']-z['wins']==2 for z in bad),
                two_done=sum(z['n']==10 and z['wins']==8 for z in bad),blocked=sum(bool(z['hit']) for z in x),
                stalled1=sum(z['why'] in ('percent','cash') and not z['l2'] for z in x),stalled2=sum(z['why'] in ('percent','cash') and bool(z['l2']) for z in x),
                saved2=sum((not b['ok']) and b['l2']>0 and a0['ok'] for a0,b in zip(x,y)),gaveup2=sum((not b['ok']) and b['l2']>0 and a0['n']<10 for a0,b in zip(x,y)),
                second_fail=sum(z['l2']>0 and not z['ok'] for z in x),median1=median(z['b1'] for z in bad) if bad else None)
    return stats


def audit_room(a,accounts,d,p):
    stats={}
    cuts=[]
    for name in ['clip']+p['room_profiles']:
        total=Counter();unique=defaultdict(set)
        for k in p['sets'][name+'18']:
            ref=p['runs'][k]['reference']
            for off in p['offsets']:
                acc=accounts[k,off]
                l,r=[a.settled(accounts[key,off],48)[:10] for key in (ref,k)]
                x,y=d[ref][str(off)],d[k][str(off)]
                total['n']+=1
                total['old6path']+=int(any(t['q']==6 for t in l))
                total['size6path']+=int(any(t['q']==6 for t in r))
                total['size6']+=sum(t['q']==6 for t in r)
                total['old6']+=sum(t['q']==6 for t in l)
                if name in ('clip','combined'):
                    total.update(acc.retry_stats)
                    for st,code,nloss,win in acc.retry_ids:
                        for grp in ('seen','recovery_'+code,'stage'+str(nloss)):
                            unique[grp+'_unique'].add(st)
                            if not win:unique[grp+'_lost'].add(st)
                else:
                    for col in ('checks','known','local','matched','stops','stopped_known','delay','failures','markets','skip_seconds','seen_fill','seen_win','seen_gain','seen_bad2','seen_all'):
                        total[col]+=acc.retry_stats[col]
                assert sum(bool(t['rejects']) for t in r)==acc.retry_stats['seen_fill']
                if name=='clip':continue
                j=0
                while j<min(len(l),len(r)) and a.trade(l[j])==a.trade(r[j]):j+=1
                diff=len(l)!=len(r) or j<len(r)
                old=j<len(l) and l[j]['rejects']>0
                earlier=sum(q['gain']<0 for q in l[:j])
                if name=='postonly' and diff:assert earlier==1
                total['distinct_path']+=int(diff)
                total['ten_now']+=int(y['n']==10 and x['n']<10)
                total['ten_now_ok']+=int(y['ok'] and x['n']<10)
                total['ten_no']+=int(y['n']<10 and x['n']==10)
                total['old_retry_changed']+=int(old)
                total['after_one']+=int(diff and earlier==1)
                total['after_one_delta']+=(int(y['ok'])-int(x['ok']))*int(earlier==1)
                if x['ok']!=y['ok']:
                    assert diff
                    def point(z):
                        if j==len(z):return None
                        t=z[j]
                        return [t['start']//U,t['t'],t['side'],t['price'],t['gain'],t['after'],t['release_us']//U,t['first_error'],t['rejects']]
                    detail=[point(l),point(r)] if name in ('combined','combinedguard') else []
                    cuts.append([k,off,int(y['ok']),j,len(l),len(r),x['free'],y['free'],int(old),earlier,detail])
        for key,val in unique.items():total[key]=len(val)
        assert total['markets']==total['seen_all']
        if name=='disable':assert not total['seen_fill']
        if total['checks']:
            assert total['matched']<=total['known']<=total['checks']<=total['failures']
            assert total['matched']<=total['local']<=total['checks']
            assert total['stopped_known']<=total['stops']<=total['markets']
            if name=='observed':assert total['stops']==total['local'] and total['matched']==total['stopped_known']
        if name in ('clip','combined'):
            assert total['seen_all']==sum(total['seen_'+k] for k in ('other','unseen','pending','fill'))
            assert total['failures']==sum(total[z] for z in ['outside','outside_thin','buffer','buffer_thin','inside_thin'])
        stats[name]=a.clean(total)
    stats['swaps']=cuts
    return stats


def one_block(tag):
        import waiting,terms
        panels,p=_panel_data
        d={};effects={};byday={};trades={};trace={};reasons={};miss={}
        panel=panels[tag];begin=panel['rows'][0][0]
        assert len(panel['rows'])==864
        accounts={(name,off):Ledger(p,v,begin+off*3600*U) for name,v in p['runs'].items() for off in p['offsets']}
        for (key,o),acc in accounts.items():acc.stats_on=o==0 and key in p['record']
        for i,(st,en,w,r,src) in enumerate(panel['rows']):
            assert st==begin+i*300*U and en==st+300*U
            frames=[(t,b,v,{int(k):a1 for k,a1 in arr.items()}) for t,b,v,arr,_ in src]
            assert all(x[0]<y[0] for x,y in zip(frames,frames[1:]))
            obs=h.annotations(frames,en,p);public={t:pr for t,b,v,arr,pr in src}
            seq=[fr for fr in frames if fr[0]>=en-p['start']*U]
            for (name,off),acc in accounts.items():
                if i<off*12 or off and i>=(off+48)*12:continue
                acc.replay((st,en,w,r),seq,obs,public)
            last=en
        d[tag]={k:{str(o):desc(accounts[k,o],o) for o in p['offsets']} for k in p['runs']}
        effects[tag]=terms.evaluate(a,accounts,d[tag],p)
        byday[tag]=waiting.compare(accounts,d[tag],p,tag)
        trades[tag]={};trace[tag]={};reasons[tag]={};miss[tag]={}
        for k in p['record']:
            z=accounts[k,0]
            trades[tag][k]=[a.trade(t)+t['pre']+[t['orig'],int(t['retry_true']),t['failed_cap'],t.get('evidence_price',t['price'])]+t['accounting']+[t['q'],t['drops'],list(map(int,t['signals'])),t.get('cash_cut'),*t['post'],t['rejects'],t['first_error'],t['prior_error'],t['repeated'],t['since_ack'],t['refresh'],t['inside']] for t in z.pref[:10]]
            trace[tag][k]=[p['codes'].index(mark) for mark in z.tags]
            reasons[tag][k]=dict(Counter(z.tags[:576]))
            miss[tag][k]=z.blocked[:4]
        import mixture
        cause=audit_room(a,accounts,d[tag],p)
        cause['mixture']=mixture.audit(accounts,p,a)
        return d,effects,byday,trades,trace,reasons,{tag:cause}

def evaluate(panels,p):
    assert os.environ['GITHUB_ACTIONS']=='true'
    import waiting
    import terms
    byday={};effects={}
    d={};last=-1;trades={};trace={};reasons={};miss={};tables=defaultdict(lambda:defaultdict(Counter))
    cause={}
    import multiprocessing
    global _panel_data
    _panel_data=(panels,p)
    keys=sorted(panels,key=lambda t:panels[t]['rows'][0][0])
    for j,tag in enumerate(keys):
        begin=panels[tag]['rows'][0][0]
        assert last<=begin and (j>=7)==(begin>=p['validation_at']*U)
        last=panels[tag]['rows'][-1][1]
    with multiprocessing.get_context('fork').Pool(2) as pool:
        for row in pool.imap(one_block,keys,chunksize=1):
            for obj,part in zip((d,effects,byday,trades,trace,reasons,cause),row):obj.update(part)
    del _panel_data
    result={k:{b:metrics(q) for b,q in row.items()} for k,row in tables.items()}
    return dict(cause=cause,effects=effects,byday=byday,blocks=d,summary=summary(d,p),joint=c.joint(d,p['sets']),stages=result,trades=trades,trace=trace,reasons=reasons,miss=miss,matched_prefix=True,guarded=True)

def verify(p):
    import checks
    assert checks.verify_retry() and verify_unlock() and a.verify(p)
    assert allow('same',10,3.75,0,0,0,.01,50,.95,.72,.05)
    assert not allow('same',10,3.76,0,0,0,.01,50,.95,.72,.05)
    assert allow('same',10,4,9,0,0,.01,50,.95,.72,.05)
    assert not allow('after',9,4.1,9,36000000,1,.01,50,.95,.72,.05)
    assert not allow('all8',10,4,0,0,0,.01,50,.95,.72,.05)
    st=10**15
    def fill(acc,st,w,price):
        end=st+300*U;t=end-120*U
        fr=(t,[t,t,price-.01,price,100.,100.],(.995,.90),{1:[t+U,t+U,price-.01,price,100.,100.]})
        acc.replay((st,end,w,end+900*U),[fr],h.annotations([fr],end,p),{t:{'1':[[price,5]]}})
    for outcome in ['up','down']:
        zz=Ledger(p,p['runs']['prefix1'],st);zz.stats_on=True
        fill(zz,st,outcome,.88)
        assert len(zz.pref)==1
        fill(zz,st+300*U,'up',.88)
        assert zz.tags[-1]=='pending'
        fill(zz,st+1500*U,'up',.88)
        assert len(zz.pref)==(1 if outcome=='down' else 2)
        assert bool(zz.blocked)==(outcome=='down')
        if outcome=='down':assert zz.blocked[0][2]==1
        aa=Ledger(p,p['runs']['same1'],st);aa.stats_on=False
        fill(aa,st,outcome,.88)
        assert not aa.pref
    return True
