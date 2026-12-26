"""Run once on a GitHub-hosted worker. Only encrypted output leaves the worker."""
import os,sys,hashlib,subprocess,traceback
from pathlib import Path
import research_vault as vault

URL='https://huggingface.co/datasets/polyorderbooks/polymarket-crypto-btc-5min-250ms-l2/resolve/'
PIN=dict(size=206599404,sha256='c82733d9174b451919e9bd08db508af620123d2de5376f75db815be1f82b1acf',
         revision='da05a396d41d8065dd3712ef9d6c18f1cf03e7dd',file='btc.parquet')

def prepare(path):
    assert not path.exists()
    url=URL+PIN['revision']+'/'+PIN['file']+'?download=true'
    r=subprocess.run(['curl','--proto','=https','--proto-redir','=https','-fsSL','--retry','2',
        '--connect-timeout','20','--max-time','180','--max-filesize',str(PIN['size']),url,'-o',str(path)],
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=570)
    if r.returncode:
        print('File transfer status',r.returncode)
        raise RuntimeError('archive unavailable')
    check(path)

def check(path):
    assert path.stat().st_size==PIN['size']
    with path.open('rb') as f:
        assert hashlib.file_digest(f,'sha256').hexdigest()==PIN['sha256']

def process(path):
    rid=os.environ['RECIPIENT']
    recipient=vault.load_json_bytes(vault.read_bounded('research_vault/recipient.json',4096),4096)
    vault.validate_recipient(recipient,rid)
    raw=os.environ.pop('PLAN').strip().encode()
    cfg=vault.load_json_bytes(raw,40000)
    assert cfg['source']==PIN and cfg['repository']==os.environ['GITHUB_REPOSITORY'] and cfg['commit']==os.environ['GITHUB_SHA']
    check(path)
    import engine
    checks=engine.sanity(cfg["parameters"])
    result=engine.review(path,cfg['parameters'])
    doc=dict(checks=checks,version=1,source=PIN,run=os.environ['GITHUB_RUN_ID'],commit=cfg['commit'],
             config=hashlib.sha256(raw).hexdigest(),result=result,live_orders_enabled=False,
             actual_fills=0,verified_canary_fills=0)
    out=Path('sealed-delivery')
    out.mkdir(mode=0o700)
    vault.write_new(out/'part-0000.vault',vault.seal(vault.canonical(doc),recipient,rid))
    status=dict(version=1,status='complete',stage='sealed_delivery',strategy_evaluated=True,
        live_orders_enabled=False,plaintext_published=False,sealed_parts=1)
    vault.write_new(out/'status.json',vault.canonical(status)+b'\n')

if __name__=='__main__':
    assert os.environ['GITHUB_ACTIONS']=='true'
    os.umask(0o077)
    path=Path(os.environ['RUNNER_TEMP'])/'public-archive.parquet'
    try:
        if sys.argv[1]=='prepare':prepare(path)
        elif sys.argv[1]=='run':process(path)
        else:raise ValueError('stage')
    except Exception as e:
        print('Stopped',type(e).__name__,[t.lineno for t in traceback.extract_tb(e.__traceback__)],file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        if sys.argv[1]=='run':path.unlink(missing_ok=True)
