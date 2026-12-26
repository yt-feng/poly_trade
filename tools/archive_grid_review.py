"""Read-only, time-bounded corroboration of predeclared public feed events."""
import os,sys,json,hashlib,base64,zlib,traceback,urllib.parse,urllib.request,time,re
from collections import Counter
from decimal import Decimal as D
from pathlib import Path
import race,research_vault as vault
import orjson
U=1000000

def digest(x):
    return hashlib.sha256(x).hexdigest()

def trades(config):
    out=[];cursor=None;state='incomplete'
    for i in range(18):
        query=dict(condition=config['condition'],side='BUY',taker_only='true',limit=500)
        if cursor:query['cursor']=cursor
        try:
            url='https://data-api.polymarket.com/v2/trades?'+urllib.parse.urlencode(query)
            req=urllib.request.Request(url,headers={'User-Agent':'PublicArchiveVerification/1.0'})
            with urllib.request.urlopen(req,timeout=15) as res:
                doc=orjson.loads(res.read(2500000))
            for x in doc['data']:
                if x['side']!='BUY' or x.get('outcome_index')!=config['index']:continue
                if x.get('condition_id',config['condition']).lower()!=config['condition']:continue
                tx=x['transaction_hash']
                if not re.fullmatch('0x[a-fA-F0-9]{64}',tx):continue
                out.append([int(x['timestamp']),D(str(x['price'])),D(str(x['size'])),tx])
            nc=doc['pagination']['next_cursor']
            if not nc:state='exhausted';break
            if nc==cursor:break
            cursor=nc;time.sleep(.25)
        except Exception as exc:
            state=str(type(exc).__name__)+str(getattr(exc,'code',''));break
    return out,state

def extract(path,params):
    events=[[] for x in params]
    counts=[Counter() for x in params]
    last=0
    with race.gzip.open(path,'rb') as file:
        for line in file:
            if b'"price_changes"' not in line and b'"bids"' not in line and b'"last_trade_price"' not in line:continue
            row=line.split(b'\t',2)
            if len(row)!=3:continue
            raw=(int(row[1])+999)//1000
            r=max(raw,last);last=r
            if b'"last_trade_price"' not in line:continue
            try:msgs=race._items(orjson.loads(row[2]))
            except orjson.JSONDecodeError:continue
            for m in msgs:
                if not isinstance(m,dict) or m.get('event_type')!='last_trade_price':continue
                for cfg,stats,seen in zip(params,counts,events):
                    if m.get('market','').lower()!=cfg['condition'] or str(m.get('asset_id'))!=cfg['token'] or m.get('side')!='BUY':continue
                    stats['buys']+=1
                    x=race._us(m.get('timestamp'))
                    tx=next((m.get(k) for k in ('transaction_hash','transactionHash','txHash','tx_hash') if re.fullmatch('0x[a-fA-F0-9]{64}',str(m.get(k,'')))),None)
                    stats['with_hash']+=bool(tx)
                    if not cfg['start']<=x<=r<=cfg['start']+U:continue
                    stats['time']+=1
                    px=D(str(m.get('price')));q=D(str(m.get('size')))
                    if not (0<px<=D(str(cfg['max'])) and q>0):continue
                    seen.append([x,r,raw,px,q,tx])
    results=[]
    for cfg,stats,evs in zip(params,counts,events):
        api,status=trades(cfg)
        details=[]
        for x,r,raw,px,q,tx in evs:
            exact=[i for i in api if tx and i[3]==tx]
            eq=[i for i in api if abs(i[1]-px)<D('.000001') and abs(i[2]-q)<D('.000001')]
            match=[i for i in eq if tx and tx==i[3]]
            close=[i for i in eq if 0<=i[0]*U-x<=cfg['max_wait']*U]
            candidates=exact or close
            details.append(dict(event=x,received=r,observed=raw,price=str(px),size=str(q),tx=tx,exact=len(exact),
                same_amount=len(eq),same_hash_amount=len(match),nearby=len(close),
                candidates=[[t,str(p),str(s),h] for t,p,s,h in candidates[:6]]))
        results.append(dict(stats=stats,eligible=len(evs),quantity=str(sum(t[4] for t in evs)),largest=str(max([0]+[x[4] for x in evs])),
            public_count=len(api),state=status,detail=details[:120],truncated=len(evs)>120))
    return results

def run():
    assert os.environ['GITHUB_ACTIONS']=='true'
    wire=base64.b64decode(os.environ.pop('PLAN').strip(),validate=True)
    raw=zlib.decompress(wire[32:])
    cfg=vault.load_json_bytes(raw,195000)
    assert cfg['repository']==os.environ['GITHUB_REPOSITORY'] and cfg['commit']==os.environ['GITHUB_SHA']
    rid=os.environ['RECIPIENT']
    recipient=vault.load_json_bytes(vault.read_bounded('research_vault/recipient.json',4096),4096)
    vault.validate_recipient(recipient,rid)
    assert rid==cfg['recipient']
    root=Path(os.environ['RUNNER_TEMP'])/'verification'
    root.mkdir(mode=0o700)
    meta=cfg['source']
    assert len(meta['files'])==1
    file=race._get(root,meta,meta['files'][0])
    rows=extract(file,cfg['parameters']['base'])
    assert len(rows)==len(cfg['parameters']['base'])
    doc=dict(version=1,source=meta,run=os.environ['GITHUB_RUN_ID'],commit=cfg['commit'],config=digest(raw),
        result={'slice':dict(entries=rows,verified=True)},live_orders_enabled=False,actual_fills=0,verified_canary_fills=0)
    dest=Path('sealed-delivery')
    dest.mkdir(mode=0o700)
    vault.write_new(dest/'part-0000.vault',vault.seal(vault.canonical(doc),recipient,rid))
    vault.write_new(dest/'status.json',vault.canonical(dict(version=1,status='complete',stage='sealed_delivery',strategy_evaluated=False,live_orders_enabled=False,plaintext_published=False,sealed_parts=1))+b'\n')

if __name__=='__main__':
    os.umask(0o077)
    try:run()
    except Exception as exc:
        print('Stopped',type(exc).__name__,[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)],file=sys.stderr)
        raise SystemExit(1) from None
