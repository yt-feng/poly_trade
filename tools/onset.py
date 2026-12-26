"""Locate prior signals using only observable snapshots for the decision. Classification is retrospective."""
import calibration as c,engine as e
from collections import defaultdict,Counter
U=e.U
def describe(panels,p):
    scope=defaultdict(lambda:defaultdict(Counter));cover={};cases=[]
    for tag,item in panels.items():
        cov=Counter(item['coverage']);cover[tag]=cov
        for st,en,w,r,src in item['rows']:
            frames={int((en-t)//U):(t,b,v,{int(k):z for k,z in arr.items()}) for t,b,v,arr,_ in src}
            assert len(frames)==len(src) and all(p['last']<=x<=p['first'] for x in frames)
            era='later' if st>=p['validation_at']*U else 'earlier'
            for h in p['starts']:
                cov['seen'+str(h)]+=int(h in frames)
                cov['some'+str(h)]+=int(any(sec<=h for sec in frames))
            at=p['cut'];f=frames.get(at)
            if not f or not w or not r or c.first([f],p) is None:continue
            side,s,cap,vol,mid=c.quote(f,p)
            if cap<p['rich']:continue
            seq=range(p['start'],at,-1)
            seen=[h for h in seq if h in frames]
            same=[h for h in seen if c.first([frames[h]],p) and c.quote(frames[h],p)[0]==side]
            rich=[h for h in same if c.quote(frames[h],p)[2]>=p['rich']]
            diff=[h for h in seen if c.first([frames[h]],p) and c.quote(frames[h],p)[0]!=side]
            kind='prior' if same else 'first' if len(seen)==len(seq) else 'unknown'
            kindrich='prior_high' if rich else 'first_high' if len(seen)==len(seq) else 'unknown_high'
            flags=['total',kind,kindrich]
            if same and same[0]==p['start']:flags.append('at_start')
            if diff:flags.append('opposite')
            if at+1 in same:flags.append('one_back')
            if not seen:flags.append('no_previous')
            why,px=c.attempt(f,1,p)
            win=int(side==w)
            early=frames[same[0]] if same else None
            q=c.attempt(early,1,p)[1] if early else None
            for k in ['all',era,tag]:
                for flag in flags:
                    a=scope[k][flag];a['n']+=1;a['earlier_fills']+=int(q is not None)
                    a['seen']+=len(seen);a['judged_wins']+=win
                    if px is not None:
                        a['fill']+=1;a['won']+=win;a['net']+=5*win-e.cost(px,5,p['fee'])
                        if q is not None:
                            a['both']+=1;a['cost_delta']+=e.cost(q,5,p['fee'])-e.cost(px,5,p['fee'])
                            a['cheaper']+=int(q<px)
            cases.append([tag,st//U,side,len(seen),same[0] if same else None,rich[0] if rich else None,kind,kindrich,q,px,why,win,cap])
    return dict(matched_prefix=True,groups=scope,coverage=cover,cases=sorted(cases,key=lambda x:x[1]))

