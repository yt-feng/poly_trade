"""Compare execution histories under paired reporting clocks on an immutable tape."""
from collections import Counter,defaultdict
import engine as e,arrival as a,recovery as rec,sizing as s,retention,matched
U=e.U
def prepare(z,prior):
    z.stats_on=False;z.attempts={};z.quotes={};prior(z)
    z.key=(z.at,z.v['scale'],z.v.get('charge_pad'),z.v.get('mode'),z.v.get('ack_time'),z.v.get('clip'))
def copy_state(p,funds,timing,prior):
    y=rec.Ledger(p,dict(timing.v),funds.at)
    assert not funds.lock and funds.release==timing.release
    y.pref=list(funds.pref);y.pnl=list(funds.pnl);y.cash=funds.cash;y.release=funds.release
    prepare(y,prior)
    assert abs(y.cash-y.pref[-1]['after'])<e.eps
    assert not y.policy and not y.screen and y.v.get('ack_time')==timing.v.get('ack_time')
    return y
class Forks:
    def __init__(self,p,ac,prior):
        self.p=p;self.prior=prior;self.rows=[];self.live=[]
        self.observe={(j,o):(ac['base',j,o],ac['delay',j,o]) for j in range(18) for o in p['offsets']}
    def active(self,st):
        self.live=[y for y in self.live if len(y.pref)<10 and not y.lock and st<y.at+48*3600*U]
        return self.live
    def advance(self,st):
        for (j,o),(x,y) in list(self.observe.items()):
            if st<x.at:continue
            if st>=x.at+48*3600*U or x.lock or y.lock or len(x.pref)!=len(y.pref):
                del self.observe[j,o];continue
            i=len(x.pref)
            if not i:continue
            u,v=x.pref[-1],y.pref[-1]
            if matched.execution(u)==matched.execution(v):
                if i>=10:del self.observe[j,o]
                continue
            del self.observe[j,o]
            if max(u['release_us'],v['release_us'])>x.at+48*3600*U:continue
            assert u['start']==v['start']==st and u['side']==v['side'] and u['q']==v['q']==5
            assert u['release_us']==v['release_us'] and x.attempts[st][0]==y.attempts[st][0]
            assert [matched.execution(t) for t in x.pref[:-1]]==[matched.execution(t) for t in y.pref[:-1]]
            b=copy_state(self.p,x,y,self.prior);c=copy_state(self.p,y,x,self.prior)
            if i<10:self.live.extend([b,c])
            self.rows.append((j,o,i,[x,b,c,y]))
def line(z):
    w=a.settled(z,48)[:10]
    cash=w[9]['after'] if len(w)==10 else z.totals(48)['free']
    return w,int(len(w)==10 and cash>10),s.units(cash)
def change(w,z,i,extract):
    for j in range(i,min(len(w),len(z))):
        if extract(w[j])!=extract(z[j]):return j+1
    return min(len(w),len(z))+1 if len(w)!=len(z) else 0
def describe(row):
    j,o,i,Z=row
    items=[line(z) for z in Z];w,b,c,y=[v[0] for v in items]
    u,v=w[i-1],y[i-1]
    delta=s.units(v['gain']-u['gain'])
    assert s.units(v['after']-u['after'])==delta==s.units(u['debit']-v['debit'])
    assert u['accounting'][1]==v['accounting'][1]
    assert all(t[0][i-1]['release_us']==u['release_us'] for t in items)
    slot=lambda x:x['start']
    first=change(w,y,i,slot)
    prices=change(w,y,i,lambda x:(x['start'],x['side'],x['price'],x['q']))
    classified='equal' if not delta else 'cheaper' if delta>0 else 'costlier'
    full=[z[1] for z in items];fee=[z[2] for z in items]
    pick=[z.quotes.get(i) if i<10 else None for z in Z]
    assert pick[0]==pick[1] and pick[2]==pick[3]
    if not delta:
        for left,right in [(0,2),(1,3)]:
            assert items[left][1:]==items[right][1:]
            assert list(map(matched.execution,items[left][0][i:]))==list(map(matched.execution,items[right][0][i:]))
    for t in pick:
        if t:assert t[0]*U>u['release_us']
    out=Counter(n=1,eq=int(not delta),ahead=int(delta>0),behind=int(delta<0),net=delta,
      diverge=int(bool(first)),split=int(bool(first) and first<=min(len(w),len(y))),
      trunc=int(bool(first) and first>min(len(w),len(y))),diffpaid=int(bool(prices)),
      samequote=int(bool(pick[0]) and pick[0]==pick[3]),newquote=int(bool(pick[0] and pick[3]) and pick[0]!=pick[3]),
      nopick=int(not pick[0] or not pick[3]),later=int(i<10),last=int(i==10),
      positive=int(full[3]>full[0]),negative=int(full[3]<full[0]))
    for label,vals in [('pass',full),('money',fee)]:
        for k,n in zip(['ff','fs','sf','ss'],vals):out[label+'_'+k]+=n
        for k,l,r in [('first0',0,2),('first1',1,3),('next0',0,1),('next1',2,3)]:
            out[label+'_'+k]+=vals[r]-vals[l]
            out[label+'_'+k+'_up']+=int(vals[r]>vals[l]);out[label+'_'+k+'_down']+=int(vals[r]<vals[l])
        out[label+'_interaction']+=vals[3]-vals[1]-vals[2]+vals[0]
    for name,left,right in [('first0',w,c),('first1',b,y),('next0',w,b),('next1',c,y)]:
        out[name+'_shift']+=int(bool(change(left,right,i,slot)))
    def pack(t):
        return [t['start']//U,t['t'],int(t['side']=='up'),s.units(t['cap']),s.units(t['price']),s.units(t['gain']),s.units(t['after']),t['accounting'][1],t['rejects']]
    log=[j,o,i,u['start']//U,u['release_us'],delta,first,prices,pick[0],pick[3],full,fee,
         [list(map(pack,t[i-1:])) for t in [w,y]],[[t['start']//U for t in z[i:]] for z in [b,c]]]
    labels=['all',classified,'shift' if first else 'noshift','end' if i==10 else 'open',
            'newquote' if out['newquote'] else 'samequote' if out['samequote'] else 'nopick']
    return out,labels,log

def examine(ac,table,p,forks):
    flow=defaultdict(Counter);cases=[];distinct=defaultdict(set)
    for row in forks.rows:
        q,keys,data=describe(row)
        for key in keys:
            flow[key].update(q);distinct[key].add(data[3])
        cases.append(data)
    for key,times in distinct.items():flow[key]['mkts']=len(times)
    controls=defaultdict(Counter);accounts=defaultdict(Counter)
    for g in p['groups']:
        for j in range(18):
            for o in p['offsets']:
                i=str(j)+'_'+str(o);q=table[g][i];z=ac[g,j,o]
                if q['ok']:accounts[g].update(retention.account(q,z))
    for pair,lm in p['prefix'].items():
        l,r=pair.split('-')
        for j in range(18):
            for o in p['offsets']:
                ix=str(j)+'_'+str(o)
                x,y=table[l][ix],table[r][ix]
                u,v=ac[l,j,o],ac[r,j,o]
                assert list(map(retention.sig,u.pref[:lm]))==list(map(retention.sig,v.pref[:lm]))
                q=controls[pair];q['n']+=1
                q['new2']+=int(y['both'] and not x['both']);q['lost2']+=int(x['both'] and not y['both'])
                q['high']+=int(x['cash']<=10<y['cash']);q['low']+=int(y['cash']<=10<x['cash'])
    return dict(flow=flow,cases=cases,controls=controls,accounts=accounts)
def aggregate(rows,p):
    out=dict(rows=rows)
    for name in ['flow','controls','accounts']:
        h=defaultdict(Counter)
        for v in rows.values():
            for k,c in v[name].items():h[k].update(c)
        out[name]=dict(h)
    q=out['flow']['all']
    assert q['n']==p['expected_n'] and q['positive']==p['expected_up'] and q['negative']==p['expected_down']
    assert q['money_ss']-q['money_ff']==p['expected_money'] and q['net']==p['expected_initial']
    return out
