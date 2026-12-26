"""Cloud-only synthetic tests using a made-up book."""
from datetime import datetime,timedelta,timezone
from bounded_snapshot_review import entry,select,closing,evaluate
t=datetime(2020,1,1,tzinfo=timezone.utc)
p=dict(side_rank=1,price_range=[0,1],change_range=[-1,1],imbalance_min=1,entry_wait=2,exit_wait=3,
       tolerance=1,limit_add=.03,fee=.01,slip=.01,release_delay=5,cash=20.,budget_fraction=.5,
       min_units=2,min_amount=2,depth_factor=.5,n=4)
f=dict(buy_up_price_2m=.6,buy_down_price_2m=.4,mid_up_prob_change_2m=.02,sell_up_size_2m=50,buy_up_size_2m=70)
s=select(f,p)
assert s==select(dict(f,future_bid_price='bad',target_status='unknown'),p)
c=t+timedelta(seconds=10)
d=dict(entry_quote_status='selected',entry_full_book_valid='True',entry_quote_ts=(t+timedelta(seconds=2)).isoformat(),
       entry_buy_up_cents=60,entry_sell_up_size=100,exit_quote_status='selected',exit_full_book_valid='True',
       exit_quote_ts=(t+timedelta(seconds=5)).isoformat(),exit_sell_up_cents=74,exit_buy_up_size=100)
e=entry(d,*s[:2],t,c,20.,p)
bad=dict(d,exit_buy_up_size=0)
assert e==entry(bad,*s[:2],t,c,20.,p) and e[3]==16
assert closing(bad,'up',e,c,p)=='thin_exit'
assert closing(d,'up',e,c,p)[1] > e[2]
assert entry(d,*s[:2],t,c,1.,p)=='budget'
assert entry(dict(d,entry_sell_up_size=1),*s[:2],t,c,20.,p)=='entry_depth'
assert entry(dict(d,entry_buy_up_cents=68),*s[:2],t,c,20.,p)=='limit'
for b in (bad,dict(d,exit_quote_status='unknown')):
    r=evaluate([(t,c,s,b),(t+timedelta(seconds=20),c,s,d)],p,'target')
    assert r['unresolved']==1 and r['ledger']['blocked_by_lock']==1 and r['ending_liquid']<20
r=evaluate([(t,c,s,d),(t+timedelta(seconds=15),c,s,d)],p,'target')
assert r['completed']==1 and r['ledger']['pending']==1
