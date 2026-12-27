"""Decision-time gates and offline branch attribution. No order interface."""
from collections import Counter,defaultdict
import engine as e
U=e.U
H=48*3600*U
GROUPS=('book','spot','both')
def units(x):return int(round(x*1000000))
def flags(book,proxy,cap,rate):
    q=int(book[4]==6 and book[2]<book[3] and book[5]<-e.eps)
    b=int(proxy<=e.cost(cap,5,rate)/5+e.eps)
    return q,b
def decline(mode,flags):
    return bool({'book':flags[0],'spot':flags[1],'both':all(flags)}[mode])
def mark(t):return flags(t['bookstate'],t['mix']['proxy'],t['cap'],t['rate'])
def sanity():
    assert flags([.5,.01,2,4,5,None],.5,.9,.05)==(0,1)
    assert flags([.5,.01,4,2,6,-1.],.95,.9,.05)==(0,0)
    assert flags([.5,.01,2,4,6,-1.],.95,.9,.05)==(1,0)
    assert flags([.5,.01,2,4,6,-1.],.9,.9,.05)==(1,1)
    assert all(decline(g,(1,1)) for g in GROUPS)
    assert not decline('both',(0,1)) and not decline('both',(1,0))
    return True
def leg(t):
    return [t['start']//U,t['t'],t['fill_us']//U,t['release_us']//U,int(t['side']=='up'),units(t['cap']),units(t['debit']),units(t['gain']),units(t['after'])]
def gated(seq,n,k):
    for i,t in enumerate(seq[:10]):
        if (i==0 or seq[i-1]['after']*.6>=5) and t['start']>=0:
            if abs((10 if i==0 else seq[i-1]['after'])*.6-5)>1e-5:assert not decline(k,mark(t))
class Audit:
    def __init__(self):
        self.report=defaultdict(Counter);self.cases=[];self.markets=defaultdict(set);self.ids=defaultdict(set)
    def record(self,g,j,o,i,x,r,z,v,u):
        if x['state'][0]*.6<5:return
        cutoff=z.at+H;origin=z.pref[:10];refok=v[0]
        old={t['start']:t for t in origin[i:]}
        for mode in ('time','next'):
            y=r[mode];out=u[mode]
            new=list(y.pref[i:]);settled=[t for t in new if t['release_us']<=cutoff]
            fail=bool(refok and not out[0])
            key=mode+'_all'
            self.report[key].update(n=1,ok=out[0],ref=refok,failed=int(fail),empty=int(not settled))
            if not settled:continue
            for a,b in zip(origin[:i],y.pref[:i]):assert a['start']==b['start'] and a['after']==b['after']
            first=settled[0];st=first['start'];prev=origin[i]
            assert st>prev['start'] and first['t']*U>x['state'][1]
            q,b=mark(first);covered=int(first['bookstate'][4]==6)
            losses=[(k,t) for k,t in enumerate(settled) if t['gain']<0]
            already=sum(t['gain']<0 for t in origin[:i])
            cnt=Counter(n=1,won=int(first['gain']>0),ref=refok,failed=int(fail),ok=out[0],ten=out[1],missing=1-out[1],
                previous=already,oldwin=int(prev['gain']>0),covered=covered,book=q,spot=b,joint=q*b,
                buy=units(first['debit']),pnl=units(first['gain']),wait=(first['fill_us']-prev['fill_us'])//U,
                delay=(first['release_us']-prev['release_us'])//U,after=out[2],before=v[2],paid=out[3],
                same=int(st in old),newcontract=int(st not in old),retry=int(first['rejects']>0),
                extra=int(any(t['start'] not in old for k,t in losses)),first=int(bool(losses) and losses[0][0]==0),
                later=int(bool(losses) and losses[0][0]>0),never=int(not losses),
                firstnew=int(bool(losses) and losses[0][1]['start'] not in old),
                priorbad=int(already>0),two=int(len(losses)+already>=2),ontime=out[1],
                hold=int(any(t['release_us']>cutoff for t in new)),last=int(i==9),
                charge_delta=units(first['debit']-prev['debit']),time_delta=round((out[4]-v[4])/U,3))
            if losses:
                k,t=losses[0]
                cnt['loss_seconds']=(t['release_us']-first['release_us'])//U
                cnt['loss_rank']=k+1
            category='first' if cnt['first'] else 'later' if cnt['later'] else 'never'
            names=['paid','covered' if covered else 'gap','book'+str(q)+'spot'+str(b)]
            if refok:names+=['passing']
            if fail:names+=['failed',category,'early' if i<5 else 'late','done' if out[1] else 'short']
            for label in names:
                k=mode+'_'+label
                self.report[k].update(cnt);self.markets[k].add(st);self.ids[k].add((j,o))
                if losses:self.markets[k+'_loss'].add(losses[0][1]['start'])
            options=[]
            for gate in GROUPS:
                m=mode+'_'+gate;alt=r[m];w=u[m]
                repl=alt.pref[i] if len(alt.pref)>i else None
                if repl:assert not decline(gate,mark(repl))
                changed=bool(repl is None or repl['start']!=st)
                blocked=decline(gate,(q,b))
                same=bool(repl and repl['start']==st)
                delta=w[0]-out[0]
                self.report[mode+'_change_'+gate].update(n=1,rejected=int(blocked),late=int(same and repl['t']>first['t']),
                    changed=int(changed),entered=int(repl is not None),rescued=int(fail and w[0]),saved=int(fail and blocked and w[0]),
                    broken=int(refok and out[0] and not w[0]),net=delta,blocking_loss=int(blocked and first['gain']<0),
                    blocked_ok=int(blocked and out[0]),direct=int(fail and (not blocked) and w[0]),
                    no_first=int(repl is None),new_firstwin=int(repl is not None and repl['gain']>0),
                    diff=units(repl['debit']-first['debit']) if repl else 0)
                if g=='base' and mode=='next' and fail:
                    options.append([w[0],w[3],w[2],repl['start']//U if repl else None,repl['t'] if repl else None,units(repl['debit']) if repl else None,round(w[4]/U,3)])
            if g=='base' and mode=='next' and fail:
                assert refok and 'second' in x and len(origin)==10 and out[3]==i+len(settled)
                self.cases.append([j,o,i+1,units(x['state'][0]),x['second']//U,already,covered,q,b,first['bookstate'][2:4],first['bookstate'][5],
                    first['mix']['proxy'],v[2],out[2],out[3],round(v[4]/U,3),[leg(t) for t in origin[i:]],[leg(t) for t in new],options])
    def result(self):
        for k,items in self.ids.items():
            self.report[k].update(paths=len(items),markets=len(self.markets[k]),loss_markets=len(self.markets[k+'_loss']))
        return dict(counts=dict(self.report),cases=self.cases)

