"""Offline paired entry interruptions and resumption. No exchange interface."""
from collections import Counter,defaultdict
import replacement,engine as e,arrival as a,retention, influence as d
U=e.U
H=d.H
STEP=300*U
units=a.units
modes=('one','time','time_book','time_spot','time_both','next','next_book','next_spot','next_both')
class Study:
    def __init__(self,p,ac,vv,prior,begin):
        self.p=p;self.vv=vv;self.prior=prior;self.focus={k:z for k,z in ac.items() if k[0] in p['omit']}
        self.active=[];self.events=defaultdict(list);self.watch=[]
        assert tuple(p['outages'])==modes
    def pre(self,st):
        self.before={k:(z.cash,z.release,len(z.pref)) for k,z in self.focus.items() if z.at<=st<z.at+H and len(z.pref)<10 and not z.lock}
    def start(self,x,st):
        g,j,o=x['key']
        y=d.clone(self.p,self.vv[g,j],self.focus[g,j,o],x['state'],self.prior)
        assert not y.v.get('room') and not y.v.get('repeat')
        y.restart=st;y.first_n=x['state'][2];y.money_obs=0;y.block_obs=0;y.quote_obs=0
        self.active.append(y)
        return y
    def burst(self,x,kind,end):
        r=x['arms']
        for suf in ('','_book','_spot','_both'):
            label=kind+suf
            if suf and x['state'][0]*.60<5:
                r[label]=r[kind];continue
            y=r[label]=self.start(x,end)
            if suf:y.v['filter_event']=suf[1:]
    def after(self,st):
        self.active=[y for y in self.active if st<y.at+H and len(y.pref)<10 and not y.lock]
        for k,state in self.before.items():
            z=self.focus[k];n=state[2]
            if len(z.pref)==n and not z.lock:continue
            assert len(z.pref)==n+1 and not z.lock and z.pref[n]['start']==st
            x=dict(key=k,state=state,st=st,arms={})
            self.events[k].append(x)
            x['arms']['one']=self.start(x,st+STEP)
            self.burst(x,'time',st+2*STEP)
            self.watch.append(x)
        return [y for y in self.active if y.restart<=st]
    def post(self,st):
        left=[]
        for x in self.watch:
            z=x['arms']['one'];n=x['state'][2]
            if len(z.pref)==n:
                assert not z.lock
                if st<z.at+H:left.append(x)
                continue
            assert z.pref[n]['start']==st and st>x['st']
            x['second']=st
            if st==x['st']+STEP:
                for suffix in ('','_book','_spot','_both'):x['arms']['next'+suffix]=x['arms']['time'+suffix]
            else:self.burst(x,'next',st+STEP)
        self.watch=left
def end(z):
    q=d.finish(z)
    return (*q,z.pref[9]['release_us']-z.at if q[1] else H)
def describe(x,y,org,v,u):
    n=x['state'][2];st=x['st'];limit=y.at+H
    assert not y.lock and len(y.pref)<=10
    first=y.pref[n] if len(y.pref)>n else None
    if first:
        assert first['start']>=y.restart and first['start']>st
        assert first['q']>=5 and first['debit']<=x['state'][0]*.60+e.eps
        assert first['t']*U>x['state'][1]
    actual=bool(first and first['fill_us']<=limit)
    paid=bool(actual and first['release_us']<=limit)
    prev=org.pref[n];wait=(first['fill_us']-prev['fill_us']) if actual else None
    if actual:assert wait>0
    delta=u[4]-v[4];both=v[1]*u[1]
    return dict(n=1,was=v[0],ok=u[0],ten=u[1],cash=u[2],trades=u[3],original=v[1],oldcash=v[2],new=int(u[0]>v[0]),lost=int(u[0]<v[0]),
        missing=int(v[0] and not u[1]),flat=int(v[0] and u[1] and not u[0]),replace=int(actual),paid=int(paid),
        waiting=int(actual and not paid),none=int(not actual),cashmiss=int(y.money_obs>0),hard=int(y.block_obs>0),
        unavailable=int(not actual and y.money_obs>0),noquote=int(not actual and not y.quote_obs),closed=int(y.restart>=limit),
        both=both,later=int(both and delta>0),faster=int(both and delta<0),
        delta_s=round(delta/U,3),paired_s=round(delta/U,3) if both else 0,wait_s=round(wait/U,3) if actual else 0,
        elapsed_s=round((min(limit,first['fill_us'])-prev['fill_us'] if first else limit-prev['fill_us'])/U,3),
        halfhour=int(actual and wait<=1800*U),hour=int(actual and wait<=3600*U),win=int(paid and first['gain']>0),
        eligible=int('second' in x),adj=int(x.get('second')==st+STEP),six=int(paid and first['q']==6),
        under=int(x['state'][0]*.6<5),short=int(not u[1] and y.money_obs>0))
def fmt(x,y,u):
    n=x['state'][2];f=y.pref[n] if len(y.pref)>n else None
    return [f['start']//U if f else None, f['fill_us']//U if f else None,f['release_us']//U if f else None,
      units(f['debit']) if f else None, u[0],u[3],u[2],round(u[4]/U,2),y.money_obs,y.block_obs]
def pair(y,z,u,w,n):
    def trade(q):
        return retention.sig(q.pref[n]) if len(q.pref)>n else None
    return dict(n=1,altered=int(trade(y)!=trade(z)),both=u[1]*w[1],dten=w[1]-u[1],new=int(w[0]>u[0]),lost=int(w[0]<u[0]),net=w[0]-u[0],cash=w[2]-u[2],seconds=round((w[4]-u[4])/U,3))

def examine(ac,table,p,s,rows):
    results={}
    for g in p['omit']:
        audit=replacement.Audit()
        scores={m:Counter() for m in modes};paths={m:[] for m in modes};moves=defaultdict(Counter)
        each={m:{} for m in modes};traces=[];clocks={};details={};buckets=defaultdict(Counter)
        for o in p['offsets']:
            for j in range(18):
                id=g,j,o;z=ac[id];v=end(z);ix=str(j)+'_'+str(o)
                assert table[g][ix]['ok']==v[0] and units(table[g][ix]['f'])==v[2]
                trials=s.events[id]
                assert len(trials)==min(10,len([f for f in z.pref if f['start']<z.at+H]))
                status={m:[v[0],0,0] for m in modes}
                for i,x in enumerate(trials):
                    assert i==x['state'][2] and x['st']==z.pref[i]['start']
                    r=x['arms']
                    if 'second' not in x:
                        assert len(r['one'].pref)==i
                        for m in modes[5:]:r[m]=r['one']
                    u={m:end(y) for m,y in r.items()}
                    assert set(u)==set(modes)
                    audit.record(g,j,o,i,x,r,z,v,u)
                    for m in modes:
                        y=r[m];a1=u[m]
                        if m.startswith('next') and 'second' in x:assert y.restart>x['second']
                        if m.startswith('time'):assert y.restart==x['st']+2*STEP
                        a2=describe(x,y,z,v,a1)
                        scores[m].update(a2)
                        if m in ('time','next'):
                            for key in ('early' if i<5 else 'late','over' if a2['under'] else 'liquid','eligible' if a2['eligible'] else 'absent'):
                                buckets[m+'_'+key].update(a2)
                        status[m][0]&=a1[0];status[m][1]+=a2['lost'];status[m][2]+=a2['new']
                    if 'second' in x:scores['next']['second_gap_s']+=(x['second']-x['st'])//U
                    for m in [*modes[2:5],*modes[6:]]:
                        l=m.split('_')[0];change=pair(r[l],r[m],u[l],u[m],i)
                        moves[m].update(change)
                        if change['altered']:
                            key=x['st']//U
                            d1=details.setdefault(m,{}).setdefault(key,[0,0,0])
                            d1[0]+=1;d1[1]+=change['new'];d1[2]+=change['lost']
                for m in modes:
                    passed,lost,added=status[m];each[m][j,o]=passed
                    paths[m].append([j,o,len(trials),passed,lost,added])
                    scores[m].update(accounts=1,stable=passed,damage=int(lost>0),salvage=int(added>0),ref=v[0],original10=v[1],lostcases=lost,addedcases=added)
                    for label in (['main'] if o==0 else [])+[['raw','pad','limit'][j//6],'clock'+str(1+j%6)]:
                        cur=clocks.setdefault(m,{}).setdefault(label,[0,0,0,0])
                        cur[0]+=1;cur[1]+=v[0];cur[2]+=passed;cur[3]+=lost
        for m,w in scores.items():
            w['full']=sum(all(each[m][j,o] for j in range(18)) for o in p['offsets'])
            w['mainfull']=int(all(each[m][j,0] for j in range(18)))
            assert w['damage']+w['stable']==w['ref'] and w['new']==w['addedcases'] and w['lost']==w['lostcases']
            assert w['lost']==w['missing']+w['flat'] and w['n']==w['none']+w['paid']+w['waiting']
        for m,b in moves.items():
            l=m.split('_')[0];c=Counter()
            for k,pas in each[l].items():c.update(gain=int(each[m][k]>pas),drop=int(each[m][k]<pas))
            b.update(c)
            assert b['net']==scores[m]['ok']-scores[l]['ok'] and b['gain']-b['drop']==scores[m]['stable']-scores[l]['stable']
        results[g]=dict(scores=scores,moves=dict(moves),paths=paths,audit=audit.result(),clocks=clocks,buckets=dict(buckets),details=details)
    return results
def aggregate(rows,p):
    out=dict(rows=rows)
    for label,keys in [('all',list(rows)),('exclude',[k for k in rows if k!='dec10']),('recent',list(rows)[-3:])]:
        summary={}
        for g in p['omit']:
            record={}
            for kind in ('scores','moves','buckets'):
                q=defaultdict(Counter)
                for t in keys:
                    for m,w in rows[t][g][kind].items():q[m].update(w)
                record[kind]=dict(q)
            for m,w in record['moves'].items():
                vv=[rows[t][g]['moves'][m] for t in keys]
                for field in ('net','dten','cash'):
                    w[field+'_low']=min(w[field]-u[field] for u in vv)
                    w[field+'_high']=max(w[field]-u[field] for u in vv)
                w['contracts']=sum(len(rows[t][g]['details'].get(m,{})) for t in keys)
                w['better']=sum(u['gain']>u['drop'] for u in vv)
                w['worse']=sum(u['gain']<u['drop'] for u in vv)
            record['clocks']={m:{k:[sum(rows[t][g]['clocks'][m][k][i] for t in keys) for i in range(4)] for k in rows[keys[0]][g]['clocks'][m]} for m in modes}
            if label=='all':
                u=record['scores']['one']
                for k,x in p['anchors'][g].items():assert u[k]==x
            totals=defaultdict(Counter)
            for t in keys:
                for k,w in rows[t][g]['audit']['counts'].items():totals[k].update(w)
            if label=='all':
                for mode,checks in p['control_totals'][g].items():
                    for key,value in checks.items():assert record['scores'][mode][key]==value
                if g=='base':
                    a=totals['next_failed'];b=totals['next_all']
                    assert b['n']==7288 and a['n']==635 and a['ten']==360 and a['missing']==275
                    assert sum(len(rows[t][g]['audit']['cases']) for t in keys)==635
            record['audit']=dict(totals)
            summary[g]=record
        out[label]=summary
    for tab in rows.values():
        for arm in tab.values():
            arm.pop('details');arm.pop('buckets')
            for m in list(arm['paths']):
                if m not in ('one','time','next'):del arm['paths'][m]
    return out
