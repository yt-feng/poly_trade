"""Run once on a GitHub-hosted worker. Only encrypted output leaves the worker."""
import os,sys,hashlib,subprocess,traceback
from pathlib import Path
import research_vault as vault

# CC BY 4.0 historical inputs from PMData, OutcomeTick and Millibook.
def prepare(root):
    root.mkdir(mode=0o700)
    cfg=vault.load_json_bytes(os.environ.pop('PLAN').strip().encode(),40000)
    assert cfg['repository']==os.environ['GITHUB_REPOSITORY'] and cfg['commit']==os.environ['GITHUB_SHA']
    for name,entry in cfg['source'].items():
        for m in (entry if isinstance(entry,list) else [entry]):
            assert m['dataset'] in ('Fahri-5/updown-5m-polymarket-raw','mileswangs/polymarket-btc-updown-5m-orderbook-tick-data','millibook/polymarket-btc-5m-l2-3d','Ligengxin96/polymarket-predict-fun-tick-data')
            url='https://huggingface.co/datasets/'+m['dataset']+'/resolve/'+m['revision']+'/'
            for i,item in enumerate(m['files']):
                target=root/name/item['path']
                assert target.resolve().is_relative_to(root.resolve()) and not target.exists()
                target.parent.mkdir(parents=True,exist_ok=True)
                result=subprocess.run(['curl','--proto','=https','--proto-redir','=https','-fsSL','--retry','2','--retry-all-errors',
                   '--connect-timeout','22','--max-time','450','--max-filesize',str(item['size']),url+item['path']+'?download=true','-o',str(target)],
                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=1400)
                if result.returncode:
                    print('Transfer status',i,result.returncode)
                    raise RuntimeError('unavailable')
                assert target.stat().st_size==item['size']
                with target.open('rb') as f:
                    assert hashlib.file_digest(f,'sha256').hexdigest()==item['sha256']

def process(path):
    rid=os.environ['RECIPIENT']
    recipient=vault.load_json_bytes(vault.read_bounded('research_vault/recipient.json',4096),4096)
    vault.validate_recipient(recipient,rid)
    raw=os.environ.pop('PLAN').strip().encode()
    cfg=vault.load_json_bytes(raw,40000)
    assert cfg['repository']==os.environ['GITHUB_REPOSITORY'] and cfg['commit']==os.environ['GITHUB_SHA']
    import engine,checks as study
    checks=engine.sanity(cfg['parameters']['base'])
    result=study.run(path,cfg['parameters'])
    doc=dict(checks=checks,version=1,source=cfg["source"],run=os.environ['GITHUB_RUN_ID'],commit=cfg['commit'],
             config=hashlib.sha256(raw).hexdigest(),result=result,live_orders_enabled=False,
             actual_fills=0,verified_canary_fills=0)
    out=Path('sealed-delivery')
    out.mkdir(mode=0o700)
    vault.write_new(out/'part-0000.vault',vault.seal(vault.canonical(doc),recipient,rid))
    status=dict(version=1,status='complete',stage='sealed_delivery',strategy_evaluated=False,
        live_orders_enabled=False,plaintext_published=False,sealed_parts=1)
    vault.write_new(out/'status.json',vault.canonical(status)+b'\n')

if __name__=='__main__':
    assert os.environ['GITHUB_ACTIONS']=='true'
    os.umask(0o077)
    path=Path(os.environ['RUNNER_TEMP'])/'public-input'
    try:
        if sys.argv[1]=='prepare':prepare(path)
        elif sys.argv[1]=='run':process(path)
        else:raise ValueError('stage')
    except Exception as e:
        print('Stopped',type(e).__name__,[t.lineno for t in traceback.extract_tb(e.__traceback__)],file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        if sys.argv[1]=='run':
            import shutil
            shutil.rmtree(path,ignore_errors=True)
