"""Matched contract diagnostics, computed after the ledgers have closed."""
from collections import Counter,defaultdict
import engine as e
from sizing import units
U=e.U
K=('clip','pass','low','combo')
class Audit:
    def __init__(self):
        self.counts=defaultdict(Counter);self.markets=defaultdict(Counter)
        self.ids=defaultdict(set);self.evidence=[]
    def record(self,g,j,o,i,x,r,z,v,u):
        for mode in ('time','next'):
            out=u[mode]
            ok=bool(v[0])
            loss=bool(ok and not out[0])
            ample=x['state'][0]*.6>=5
            new=[t for t in r[mode].pref[i:] if t['release_us']<=z.at+48*3600*U]
            for q in K:
                a=u[mode+'_'+q]
                self.counts[mode+'_'+q].update(n=1,restored=int(loss and a[0]),rescued=int(loss and ample and a[0]),
                    broken=int(ok and out[0] and not a[0] and ample),harm=int(ok and out[0] and not a[0]),
                    changed=int(a[:4]!=out[:4]),diff=a[2]-out[2])
            if not ok or not ample or not new:continue
            orig=z.pref[:10]
            assert len(orig)==10 and out[3]==i+len(new)
            starts={t['start'] for t in orig}
            flat=[(a,t) for a,t in enumerate(new) if t['gain']<0]
            extra=[(a,t) for a,t in flat if t['start'] not in starts]
            self.counts[mode].update(n=1,fail=int(loss),badfirst=int(loss and new[0]['gain']<0),ten=int(loss and out[1]),
                other=int(loss and bool(extra)),additions=len(extra) if loss else 0,
                newly=int(loss and bool(flat) and flat[0][1]['start'] not in starts),
                multi=int(loss and len(extra)>=2),second=int(loss and len(flat)>=2),won=int(loss and new[0]['gain']>0))
            if mode!='next' or g!='base':continue
            first=flat[0][0] if flat else -1
            fextra=extra[0][0] if extra else -1
            ev=[]
            for a,t in enumerate(new):
                st=t['start'];k=st//U
                neg=t['gain']<0;outside=st not in starts
                if not outside and not (loss and neg):continue
                w=self.markets[k]
                if loss and neg:
                    w.update(losses=1,initial=int(a==first),same=int(not outside))
                if not outside:continue
                w.update(exp=1,neg=int(neg),loss_exp=int(loss),win_exp=int(t['gain']>0),pnl=units(t['gain']))
                self.ids[k,'exposed'].add((j,o))
                if not (neg and loss):continue
                n=sum(t0['start']<st for t0 in orig)
                prev=orig[n-1] if n else None
                ready=prev['release_us']//U if prev else 0
                status='ended' if n==10 else z.market_end[st]
                if n==10:why='paid' if prev['release_us']<t['t']*U else 'tenth'
                elif prev and prev['release_us']>=t['t']*U:why='wait'
                elif prev and prev['gain']<0 and t['t']*U<prev['release_us']+900*U:why='cool'
                else:why=status
                assert why not in ('negative','positive','unknown','unresolved')
                w.update(extra=1,firstextra=int(a==fextra),also_first=int(a==first),first_leg=int(a==0),
                    last=int(i+a==9),amount=-units(t['gain']))
                w['why_'+why]+=1
                self.ids[k,'paths'].add((j,o))
                self.ids[k,'starts'].add(o)
                ev.append([k,i+a+1,t['t'],t['release_us']//U,units(t['gain']),units(t['after']),n,ready,why,status,
                    int(a==first),int(a==fextra),int(t['side']=='up')])
            if loss:
                firstkey=flat[0][1]['start']//U if flat else 0
                self.evidence.append([j,o,i+1,firstkey,out[2],out[3],ev,
                    [[u[mode+'_'+q][3],u[mode+'_'+q][2]] for q in K]])
    def result(self):
        rows={}
        for k,w in self.markets.items():
            if w['losses']:
                w.update(paths=len(self.ids[k,'paths']),starts=len(self.ids[k,'starts']),exposed=len(self.ids[k,'exposed']))
                rows[k]=dict(w)
        c=self.counts['next']
        if self.evidence:
            assert len(self.evidence)==c['fail']
            assert sum(t.get('firstextra',0) for t in rows.values())==c['other']
        return dict(counts=dict(self.counts),markets=rows,examples=self.evidence)
def totals(rows,keys):
    x=[w for t in keys for w in rows[t]['base']['audit']['markets'].values()]
    a=[w for w in x if w.get('extra')]
    s=Counter()
    for w in a:s.update(w)
    top=sorted((w['extra'] for w in a),reverse=True)
    z=dict(s)
    z.update(contracts=len(a),loss_contracts=len(x),first_contracts=sum(w['initial']>0 for w in x),
        first_extra_contracts=sum(w.get('firstextra',0)>0 for w in a),top1=sum(top[:1]),top5=sum(top[:5]),top10=sum(top[:10]),
        unique_events=sum(len(rows[t]['base']['audit']['examples']) for t in keys))
    z['equal']={k:round(sum(w.get(k,0)/w['extra'] for w in a)/len(a),8) for k in s if k.startswith('why_')} if a else {}
    return z

