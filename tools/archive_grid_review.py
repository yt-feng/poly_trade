"""Trusted cloud workers only. Intermediate panels are authenticated and encrypted in transit."""
import os,sys,json,hashlib,base64,zlib,traceback,shutil
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import research_vault as vault

def pack(key,info,obj):
    nonce=os.urandom(12)
    return nonce+AESGCM(key).encrypt(nonce,zlib.compress(json.dumps(obj,separators=(',',':'),allow_nan=False).encode(),3),info)

def unpack(key,info,blob):
    return json.loads(zlib.decompress(AESGCM(key).decrypt(blob[:12],blob[12:],info)))

def run(stage):
    assert os.environ['GITHUB_ACTIONS']=='true'
    wire=base64.b64decode(os.environ.pop('PLAN').strip(),validate=True)
    key=wire[:32]
    raw=zlib.decompress(wire[32:])
    cfg=vault.load_json_bytes(raw,195000)
    assert cfg['repository']==os.environ['GITHUB_REPOSITORY'] and cfg['commit']==os.environ['GITHUB_SHA']
    assert cfg['source']['labels']['dataset']=='RabbitGo777/polymarket-updown-10s'
    assert cfg['source']['daily']['dataset']=='Fahri-5/updown-5m-polymarket-raw'
    assert cfg['source']['race']['dataset']=='Tr4m0ryp/polymarket-btc-feedrace'
    root=Path(os.environ['RUNNER_TEMP'])/'public-input'
    import engine,waiting as c
    p=cfg['parameters']['base']
    assert hashlib.sha256(Path(engine.__file__).read_bytes()).hexdigest()==cfg['parameters']['sha']
    digest=hashlib.sha256(raw).hexdigest()
    pre=engine.sanity(p)
    assert c.verify(p)
    if stage=='prepare':
        root.mkdir(mode=0o700)
        return
    rid=os.environ['RECIPIENT']
    recipient=vault.load_json_bytes(vault.read_bounded('research_vault/recipient.json',4096),4096)
    vault.validate_recipient(recipient,rid)
    assert rid==cfg['recipient']
    def bind(tag):return (p['panel_digest']+'/'+tag).encode()
    assert stage=='combine'
    panels={}
    for i,tag in enumerate(p['order']):
        buf=(Path('handoff')/('offline-panel-'+str(i))/'panel.bin').read_bytes()
        assert 0<len(buf)<14000000
        d=unpack(key,bind(tag),buf)
        assert tag==d['tag']
        panels[tag]=d
    result=c.evaluate(panels,p)
    keep=p['sensitivity_profiles']
    profiles={k:{**v,'ack_time':1} for k,v in p['runs'].items() if k in keep}
    s={**p,'runs':profiles,'record':[],'room_profiles':p['sensitivity_rules'],
       'sets':{k:arr for k,arr in p['sets'].items() if all(a in profiles for a in arr)},
       'contrast_keys':p['sensitivity_pairs']}
    stress=c.evaluate(panels,s)
    result['response']={'joint':{k:v for k,v in stress['joint'].items() if k.endswith('18')},
      'pairs':{k:v['total'] for k,v in stress['paired'].items()},
      'totals':{k:{a:v[a] for a in ('total','recent','without')} for k,v in stress['conditions'].items()},
      'audit':stress['audit']}
    del stress
    fields=sorted({k for tag in result['blocks'].values() for profile in tag.values() for row in profile.values() for k in row})
    for tag in result['blocks'].values():
        for profile in tag.values():
            for key,row in profile.items():
                assert False not in [type(n)==str for n in row]
                profile[key]=[row.get(k,'') for k in fields]
                assert {k:n for k,n in zip(fields,profile[key]) if n!=''}==row
    result['columns']=fields
    doc=dict(checks=pre,version=1,source=cfg['source'],run=os.environ['GITHUB_RUN_ID'],commit=cfg['commit'],config=digest,
      result={'observation':result},live_orders_enabled=False,actual_fills=0,verified_canary_fills=0)
    out=Path('sealed-delivery')
    out.mkdir(mode=0o700)
    vault.write_new(out/'part-0000.vault',vault.seal(vault.canonical(doc),recipient,rid))
    vault.write_new(out/'status.json',vault.canonical(dict(version=1,status='complete',stage='sealed_delivery',strategy_evaluated=True,
        live_orders_enabled=False,plaintext_published=False,sealed_parts=1))+b'\n')

if __name__=='__main__':
    os.umask(0o077)
    try:run(sys.argv[1])
    except Exception as exc:
        print('Stopped',type(exc).__name__,[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)],file=sys.stderr)
        raise SystemExit(1) from None
