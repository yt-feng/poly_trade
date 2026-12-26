from bounded_snapshot_review import *
p=dict(tol=2,depth=0.1,slip=0.01)
d={'entry_quote_status':'selected','entry_full_book_valid':'True','entry_quote_ts':'2020-01-01T00:00:00Z'}
for s in S:
    for action,px,qty in [('buy',30,80),('sell',29,12)]:
        d[f'entry_{action}_{s}_cents']=px
        d[f'entry_{action}_{s}_size']=qty
t=ts(d['entry_quote_ts'])
assert snapshot(d,'entry',t,t+1,p)[1]['up']==((.30,80),(.29,12))
assert snapshot(d,'entry',t+1,t+2,p) is None
assert snapshot(d,'entry',t,t,p) is None
assert abs(cost(.4,.1)-.424)<EPS and abs(net(.4,.1)-.376)<EPS
assert finish(record(t),3)['n']==0
