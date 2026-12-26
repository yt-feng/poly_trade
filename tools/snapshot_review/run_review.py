"""Restore a code-bound input, evaluate privately and emit only one sealed envelope."""
import base64, hashlib, os, shutil, sys
from pathlib import Path
import research_vault as vault
from verify_saved_research_input import evaluate
from bounded_snapshot_review import review

def run():
    private=Path(os.environ['RUNNER_TEMP'])/'offline-review'
    private.mkdir(mode=0o700)
    stage='configuration'
    try:
        expected=os.environ['RECIPIENT']
        recipient=vault.load_json_bytes(vault.read_bounded('research_vault/recipient.json',4096),4096)
        vault.validate_recipient(recipient,expected)
        raw=os.environ.pop('PLAN').strip().encode()
        cfg=vault.load_json_bytes(raw,40000)
        assert cfg['recipient']==expected and cfg['repository']==os.environ['GITHUB_REPOSITORY']
        cap=vault.load_json_bytes(base64.b64decode(os.environ.pop('SCOPE'),validate=True),32768)
        stage='saved input verification'
        audit=evaluate(cfg['source'],cap,private/'cache',repository=cfg['repository'],code_commit=os.environ['GITHUB_SHA'])
        del cap
        os.environ.pop('GH_TOKEN',None)
        stage='table review'
        result=review(private/'cache',cfg['parameters'])
        stage='sealing'
        doc=dict(version=1,run=os.environ['GITHUB_RUN_ID'],commit=os.environ['GITHUB_SHA'],
                 config=hashlib.sha256(raw).hexdigest(),tables=audit['tables'],result=result)
        out=Path('sealed-delivery')
        out.mkdir(mode=0o700)
        vault.write_new(out/'part-0000.vault',vault.seal(vault.canonical(doc),recipient,expected))
        status=dict(version=1,status='complete',stage='sealed_delivery',strategy_evaluated=True,
                    live_orders_enabled=False,plaintext_published=False,sealed_parts=1)
        vault.write_new(out/'status.json',vault.canonical(status)+b'\n')
    except Exception as e:
        import traceback
        print('Stopped during',stage,type(e).__name__,[t.lineno for t in traceback.extract_tb(e.__traceback__)],file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        shutil.rmtree(private)

if __name__=='__main__':
    run()
