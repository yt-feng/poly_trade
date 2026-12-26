"""Run once on a GitHub-hosted worker. Only encrypted output leaves the worker."""
import os,sys,hashlib,subprocess,traceback
from pathlib import Path
import research_vault as vault

# Source revisions and attribution travel with the sealed results.
def prepare(root):
    root.mkdir(mode=0o700)
    cfg=vault.load_json_bytes(os.environ.pop('PLAN').strip().encode(),40000)
    assert cfg['repository']==os.environ['GITHUB_REPOSITORY'] and cfg['commit']==os.environ['GITHUB_SHA']
    assert cfg['source']['labels']['dataset']=='RabbitGo777/polymarket-updown-10s'
    assert cfg['source']['daily']['dataset']=='Fahri-5/updown-5m-polymarket-raw'

def process(path):
    rid=os.environ['RECIPIENT']
    recipient=vault.load_json_bytes(vault.read_bounded('research_vault/recipient.json',4096),4096)
    vault.validate_recipient(recipient,rid)
    raw=os.environ.pop('PLAN').strip().encode()
    cfg=vault.load_json_bytes(raw,40000)
    assert cfg['repository']==os.environ['GITHUB_REPOSITORY'] and cfg['commit']==os.environ['GITHUB_SHA']
    import engine,checks as study
    checks=engine.sanity(cfg['parameters']['base'])
    params=cfg['parameters']
    tag=params['base']['order'][int(os.environ['PARTITION'])]
    params['base']['windows']={tag:params['base']['windows'][tag]}
    result=study.run(path,params,cfg['source'])
    doc=dict(checks=checks,version=1,source=cfg["source"],run=os.environ['GITHUB_RUN_ID'],commit=cfg['commit'],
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
