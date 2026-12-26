"""Offline fill sensitivity. Recorded prints classify the hypothetical execution only after arrival."""
import horizon as h,engine as e
from statistics import mean,median
from collections import Counter
import os
U=e.U

def supported(t,public,lag):
    return sum(q for px,q in public[t['t']*U].get(str(lag),[]) if px<=t['cap']+e.eps)>=t['q']-e.eps

class Account(h.Account):
    def replay(self,row,frames,obs,public):
        self.public_at_arrival=public
        super().replay(row,frames,obs,public)
        if self.tags[-1] in ('positive','negative') and self.v.get('witness_gate'):
            assert self.pref[-1]['support']

    def market(self,row,frames):
        before=self.cash,self.release
        result=super().market(row,frames)
        if self.v.get('witness_gate') and result in ('positive','negative'):
            tr=self.pref[-1]
            if not supported(tr,self.public_at_arrival,self.lag):
                # Do not allow a same-contract retry after a print check, even if it could be feasible later.
                self.cash,self.release=before
                self.pref.pop();self.pnl.pop()
                return 'unconfirmed'
        return result

def summarize(pair,off):
    live,halt=pair
    z=h.pairout(pair,off,False,live.p)
    limit=48 if off else 72
    done=[t for t in live.pref if t['hours']<=limit]
    def parts(seq):
        out={}
        for name,sel in [('all',seq),('backed',[t for t in seq if t['support']]),('other',[t for t in seq if not t['support']])]:
            out[name]=dict(n=len(sel),wins=sum(t['gain']>0 for t in sel),net=round(sum(t['gain'] for t in sel),6))
        return out
    z['unconfirmed']=halt.tags[:576].count('unconfirmed')
    z['first']=parts(done[:10] if not off else [])
    if not off:
        z['more']=parts(done[10:])
        z['ten48']=parts([t for t in done[:10] if t['hours']<=48])
        z['windows']=[dict(net=round(sum(t['gain'] for t in done[i:i+10]),6),last=done[i+9]['hours']) for i in range(0,len(done)-9,10)]
    return z

def summaries(d,ps):
    out={}
    for name in ps:
        def aggregate(tags,starts):
            r=[d[t][name][str(o)] for t in tags for o in starts]
            ten=[z for z in r if z['stop48']['n']==10]
            v=[z['stop48']['free'] for z in r]
            def calc(fn,vals):return round(fn(vals),5) if vals else None
            x=dict(n=len(r),ten=len(ten),profit=sum(z['target'] for z in r),robust=sum(z['robust'] for z in r),
                median_hours=calc(median,[z['first_hours'] for z in ten]),mean_free=calc(mean,v),median_free=calc(median,v),
                settled=calc(mean,[z['stop48']['balance'] for z in r]),pending=sum(z['stop48']['pending'] for z in r),
                ten_mean=calc(mean,[z['first_cash'] for z in ten]),min_free=min(v),max_free=max(v),
                filtered=sum(z['unconfirmed'] for z in r),unknown=sum(z['unknown'] for z in r))
            if len(starts)==1:
                x.update(all5=sum(all(o['target'] for o in d[t][name].values()) for t in tags),
                  still_good=sum(z['target'] and z['horizon']['free']>10 for z in r),
                  horizon_mean=calc(mean,[z['horizon']['free'] for z in r]),horizon_median=calc(median,[z['horizon']['free'] for z in r]),
                  h72_profit=sum(z['horizon']['free']>10 for z in r),h72_pending=sum(z['horizon']['pending'] for z in r),
                  batches=sum(len(z['windows']) for z in r),profitable_batches=sum(t['net']>0 for z in r for t in z['windows']),
                  repeat=sum(max(0,len(z['windows'])-1) for z in r),repeat_net_pos=sum(t['net']>0 for z in r for t in z['windows'][1:]),
                  repeat_paths=sum(len(z['windows'])>=2 for z in r))
                for k in ['ten48','first','more']:
                    x[k]={a:{field:round(sum(z[k][a][field] for z in r),5) for field in ['n','wins','net']} for a in ('all','other','backed')}
            return x
        tags=list(d)
        out[name]=dict(main=aggregate(tags,[0]),all=aggregate(tags,[0,6,12,18,24]),later=aggregate(tags[7:],[0,6,12,18,24]),earlier=aggregate(tags[:7],[0,6,12,18,24]))
    return out

def evaluate(panels,p):
    assert os.environ['GITHUB_ACTIONS']=='true'
    d={};last=-1
    for tag in sorted(panels,key=lambda t:panels[t]['rows'][0][0]):
        panel=panels[tag];begin=panel['rows'][0][0]
        assert last<=begin and len(panel['rows'])==864
        assert (len(d)>=7)==(begin>=p['validation_at']*U)
        accounts={(name,off):tuple(Account(p,v,begin+off*3600*U,stop) for stop in (False,True))
                  for name,v in p['profiles'].items() for off in p['offsets']}
        for i,(st,en,w,r,src) in enumerate(panel['rows']):
            assert st==begin+i*300*U and en==st+300*U
            frames=[(t,b,v,{int(k):a for k,a in arr.items()}) for t,b,v,arr,_ in src]
            assert all(x[0]<y[0] for x,y in zip(frames,frames[1:]))
            obs=h.annotations(frames,en,p)
            public={t:pr for t,b,v,arr,pr in src}
            windows={(k,p['last']):[fr for fr in frames if fr[0]>=en-k*U] for k in p['starts']}
            windows[p['primary'],p['cut']+1]=[z for z in windows[p['primary'],p['last']] if z[0]<en-p['cut']*U]
            for (name,off),pair in accounts.items():
                if i<off*12 or off and i>=(off+48)*12:continue
                v=p['profiles'][name];seq=windows[v['start'],v.get('end',p['last'])]
                for acc in pair:acc.replay((st,en,w,r),seq,obs,public)
            last=en
        d[tag]={k:{str(o):summarize(accounts[k,o],o) for o in p['offsets']} for k in p['profiles']}
    return dict(blocks=d,summary=summaries(d,p['profiles']),matched_prefix=True,guarded=True)

def verify(p):
    assert h.verify(p)
    s=10**15;end=s+300*U;t=end-90*U
    def run(key,side,q,price):
        def frame(t):return (t,[t,t,.94,.95,100.,100.],(.99,.90),{1:[t+U,t+U,.93,.94,100.,100.]})
        seq=[frame(t),frame(t+4*U)]
        public={t:{'1':[[price,q]]},t+4*U:{'1':[[.94,80]]}}
        a=Account(p,p['profiles'][key],s)
        a.replay((s,end,side,end+900*U),seq,h.annotations(seq,end,p),public)
        return a
    for side in ['up','down']:
        a=run('t90_print',side,4,.96)
        assert not a.pref and not a.pnl and a.cash==p['cash'] and a.release==0 and a.tags==['unconfirmed']
        assert len(run('t90_print',side,5,.96).pref)==1
        assert not run('t90_print',side,20,.97).pref
        assert len(run('t90',side,4,.96).pref)==1
        assert run('t90_limit',side,5,.96).pref[0]['price']==.96
    return True
