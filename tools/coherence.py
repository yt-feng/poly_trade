"""Summarize the same origins across preassigned clocks. No outcome-based clock selection."""
import arrival as a
from statistics import mean,median

def joint(rows,sets):
    r={}
    for family,ks in sets.items():
        def agg(tags,os):
            blocks=[[rows[tag][key][str(off)] for key in ks] for tag in tags for off in os]
            worst=[min(t['free'] for t in b) for b in blocks]
            return dict(n=len(blocks),passed=sum(all(t['ok'] for t in b) for b in blocks),
                        ten=sum(all(t['n']==10 for t in b) for b in blocks),
                        robust=sum(all(t['robust'] for t in b) for b in blocks),
                        no_pass=sum(all(not t['ok'] for t in b) for b in blocks),
                        mean_min=round(mean(worst),6),median_min=round(median(worst),6),
                        all5=sum(all(rows[tag][key][str(o)]['ok'] for key in ks for o in [0,6,12,18,24]) for tag in tags))
        tags=list(rows);off=[0,6,12,18,24]
        r[family]=dict(all=agg(tags,off),main=agg(tags,[0]),later=agg(tags[7:],off),earlier=agg(tags[:7],off))
    return r
def evaluate(panels,p):
    g=a.evaluate(panels,p)
    del g['cases']
    g['joint']=joint(g['blocks'],p['sets'])
    return g
def verify(p):return a.verify(p)
