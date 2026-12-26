"""Paired attribution at the first changed execution. Diagnostics only."""
from collections import Counter,defaultdict
import arrival as a, sizing as s
U=a.U
def execution(z):
    return tuple(z[k] for k in ('start','t','side','price','cap','q','fill_us','release_us','gain','after'))

def examine(ac,table,p):
    sums=defaultdict(Counter);examples=[];markets=defaultdict(set)
    for pair in p['contrasts']:
        l,r=pair.split('-')
        for j in range(18):
            for o in p['offsets']:
                k=str(j)+'_'+str(o)
                X,Y=ac[l,j,o],ac[r,j,o]
                x,y=table[l][k],table[r][k]
                w,z=a.settled(X,48)[:10],a.settled(Y,48)[:10]
                i=next((i for i,(t,v) in enumerate(zip(w,z)) if execution(t)!=execution(v)),min(len(w),len(z)))
                c=sums[pair];c['accounts']+=1
                c['lost']+=int(x['ok'] and not y['ok']);c['add']+=int(y['ok'] and not x['ok'])
                if i==max(len(w),len(z)):
                    c['unchanged']+=1
                    assert x['ok']==y['ok']
                    continue
                c['changed']+=1
                st=min(u[i]['start'] for u in (w,z) if i<len(u))
                A,B=[u[i] if i<len(u) and u[i]['start']==st else None for u in (w,z)]
                aa,bb=(u.attempts.get(st) for u in (X,Y))
                if not aa or not bb or aa[0]!=bb[0]:
                    c['unmatched']+=1;continue
                c['matched']+=1
                markets[pair].add(st)
                t,side,cap,recv,kind=aa[0]
                assert recv>t and kind in ('price','depth')
                cat='both' if A and B else 'immediate' if A else 'later'
                c[cat]+=1;c[kind]+=1
                c[cat+'_lost']+=int(x['ok'] and not y['ok']);c[cat+'_new']+=int(y['ok'] and not x['ok'])
                c[cat+'_diff']+=s.units(y['f']-x['f'])
                if A:
                    assert A['t']*U>recv
                    c[cat+'_win']+=int(A['gain']>0);c[cat+'_net']+=s.units(A['gain'])
                    if A['t']*U<=recv+U*p['groups'][r]['ack_time']:
                        c[cat+'_closed']+=1
                        c[cat+'_closedwin']+=int(A['gain']>0)
                        markets[pair+'_closed'].add(st)
                if B:
                    assert B['t']*U>recv+U*p['groups'][r]['ack_time']
                    c[cat+'_delayed_win']+=int(B['gain']>0);c[cat+'_delayed_net']+=s.units(B['gain'])
                if A and B:c['different_direction']+=int(A['side']!=B['side'])
                if pair in p['trace_pairs']:
                    def desc(t):return [t['t'],t['side'],t['gain']] if t else [None]*3
                    examples.append([pair,j,o,i+1,st//U,t//U,side,cap,recv,kind,aa[1],bb[1],*desc(A),*desc(B),int(x['ok']),int(y['ok']),x['f'],y['f']])
    for pair,c in sums.items():c.update(mkts=len(markets[pair]),closedmkts=len(markets[pair+'_closed']))
    import retention
    protect=defaultdict(Counter)
    for pair in p['control_pairs']:
        l,r=pair.split('-')
        for j in range(18):
            for o in p['offsets']:
                X,Y=ac[l,j,o],ac[r,j,o]
                i=str(j)+'_'+str(o)
                x,y=table[l][i],table[r][i]
                if r!='early':assert list(map(retention.sig,X.pref[:10]))==list(map(retention.sig,Y.pref[:10]))
                q=protect[pair];q['n']+=1
                if y['ok']:q.update(retention.account(y,Y))
                q['add']+=int(y['ok'] and not x['ok']);q['lost']+=int(x['ok'] and not y['ok'])
                q['add2']+=int(y['both'] and not x['both']);q['lost2']+=int(x['both'] and not y['both'])
    return dict(sums=sums,examples=examples,protect=protect)
def aggregate(rows,p):
    allpairs=defaultdict(Counter)
    for block in rows.values():
        for name,r in block['sums'].items():allpairs[name].update(r)
    protect=defaultdict(Counter)
    for block in rows.values():
        for name,r in block['protect'].items():protect[name].update(r)
    return dict(rows=rows,total=dict(allpairs),protect=protect)
