"""Run once on a GitHub-hosted worker. Only encrypted output leaves the worker."""
import os,sys,hashlib,subprocess,traceback
from pathlib import Path
import research_vault as vault

# Historical dataset by PMData, CC BY 4.0, https://pmdata.dev
PIN={'dataset': 'mileswangs/polymarket-btc-updown-5m-orderbook-tick-data', 'revision': 'acb8cecf4234677823ddd8ee1275de1db48aa995', 'files': [{'path': 'markets.parquet', 'size': 121296, 'sha256': 'e34be93ea420100cb350918863524127c5e16ab37578655e04c929a4a2e431d1'}, {'path': 'l2/date=2026-08-14/part-0.parquet', 'size': 351917144, 'sha256': 'cb957b7c171f85ffbedcb07a5dd450be50796a43ace4bd3256bb9a17c7ebb57f'}, {'path': 'chainlink_streams/date=2026-08-14/BTCUSD.parquet', 'size': 4432725, 'sha256': '3ae92fe13f95d6541d5a32f3a429ad5076e4d80f606b7914bbc3cb90b9d3ec46'}, {'path': 'chainlink_streams_twap60s/date=2026-08-14/BTCUSD.parquet', 'size': 3199219, 'sha256': 'a6aa0094b04e13c4301b4686795c7fc14c3dd3e83263d20844b98a0efb87e761'}, {'path': 'l2/date=2026-08-15/part-0.parquet', 'size': 262305263, 'sha256': '8d2b4caf38edead148c7c3c2e2ba2834bbfed962ea37215ae6e6d48062a23861'}, {'path': 'chainlink_streams/date=2026-08-15/BTCUSD.parquet', 'size': 4386172, 'sha256': '6d48d27f987686ff892ab9999e1e88a26f99bd2664bf13208897b774126d6341'}, {'path': 'chainlink_streams_twap60s/date=2026-08-15/BTCUSD.parquet', 'size': 3167080, 'sha256': '33184f8c0082028e40b8ca42457072d12b95086c175e4c5b2a0ca945d1f5b95e'}, {'path': 'l2/date=2026-08-16/part-0.parquet', 'size': 289783319, 'sha256': 'cb5027f401cdb08867386c7aa6a54f943ed916a77b910123dbb1db8fc92cfdfc'}, {'path': 'chainlink_streams/date=2026-08-16/BTCUSD.parquet', 'size': 4394959, 'sha256': '3c947aa9ab5ffd968fc92f732558b64186dda2343d96a2a313d366dc37ce2172'}, {'path': 'chainlink_streams_twap60s/date=2026-08-16/BTCUSD.parquet', 'size': 3232749, 'sha256': '7dded6465f8375070ebf5503ed5ad888d0850a1b6ab4f3ed950c177717ff791a'}, {'path': 'l2/date=2026-08-17/part-0.parquet', 'size': 365358252, 'sha256': '2b51f5d3d4ac6cbf0f626c5c266ed9c605a0dd20961ba952e037dadbec87229e'}, {'path': 'chainlink_streams/date=2026-08-17/BTCUSD.parquet', 'size': 4358204, 'sha256': 'fbcc3acf91b19e7d099981f0926e7931d2957d00b65f0b2b51cf5ba66bbe2e25'}, {'path': 'chainlink_streams_twap60s/date=2026-08-17/BTCUSD.parquet', 'size': 3183770, 'sha256': 'bd5e336b8a33a74cc5e3df25b3494ca36dc1c1abb161631579092de4bacabe34'}, {'path': 'l2/date=2026-08-18/part-0.parquet', 'size': 347595492, 'sha256': '39f60c8c0c2df9197d9064605e900debc8d656ea0f8d2ee3086be3c43be66987'}, {'path': 'chainlink_streams/date=2026-08-18/BTCUSD.parquet', 'size': 4376674, 'sha256': 'aa52cfeae1627ef52372432c7d96027b26e8f79e1c482e9bc3c4f88046ebd2cb'}, {'path': 'chainlink_streams_twap60s/date=2026-08-18/BTCUSD.parquet', 'size': 3171054, 'sha256': '76414aea79e9ecc339ffd6f24599fefd93d0e17895d7c67c9c69440f5338c920'}, {'path': 'l2/date=2026-08-19/part-0.parquet', 'size': 368146245, 'sha256': 'a3da9b9594117c996181c5e3703b02b4fcb3db2cde154c3e355bb5f14aeec79e'}, {'path': 'chainlink_streams/date=2026-08-19/BTCUSD.parquet', 'size': 4373212, 'sha256': '176d3edcc4fc41a8def51ba996c1facfe3e928540747e76670e9a9912b39271d'}, {'path': 'chainlink_streams_twap60s/date=2026-08-19/BTCUSD.parquet', 'size': 3128193, 'sha256': 'cbcbd2126f76eb816b473249e06d8cdb32b59722b0dd0231d158b6313ee95060'}, {'path': 'l2/date=2026-08-20/part-0.parquet', 'size': 480091091, 'sha256': '0733f0b2d5e3cae2df74e64dda06b4c709c5be061a16dbc617c40e4b9b0196c5'}, {'path': 'chainlink_streams/date=2026-08-20/BTCUSD.parquet', 'size': 4392599, 'sha256': '1a10b27dae1cc7e24aaef7290784548d6729d936952ac878b8606ec81bd34539'}, {'path': 'chainlink_streams_twap60s/date=2026-08-20/BTCUSD.parquet', 'size': 3194169, 'sha256': '6d94e65cbadc4115cd560ed7a717206c21b15110c4da7f81b94f46cddead018b'}, {'path': 'l2/date=2026-08-21/part-0.parquet', 'size': 532112351, 'sha256': '4b8100508cb3ce07543170c0945e9679b725684c07b45108159791407006b359'}, {'path': 'chainlink_streams/date=2026-08-21/BTCUSD.parquet', 'size': 4492255, 'sha256': 'e2868621aa1b5f83dc94788bdd2a85ce3d10a86af0851a09d3674944bc5c160c'}, {'path': 'chainlink_streams_twap60s/date=2026-08-21/BTCUSD.parquet', 'size': 3230648, 'sha256': 'f69be8ec7b2e4cc0f92595e791d4be5865dbfffc74a8703034856658b4e381ce'}, {'path': 'trades/date=2026-08-14/part-0.parquet', 'size': 4810653, 'sha256': 'e0dd72fa8b147a1643fec2a68ebfb2e4df9e52fb4238f53715f00081f77e5511'}, {'path': 'trades/date=2026-08-15/part-0.parquet', 'size': 4155340, 'sha256': '9799e312aaa203abc000cbebe0020eafeefe09595241dc313b9511a279bf6af9'}, {'path': 'trades/date=2026-08-16/part-0.parquet', 'size': 4300402, 'sha256': '59650b9622f7762a7aac0d4b8ccece30d7d4636ed63da5d58217f3927e649093'}, {'path': 'trades/date=2026-08-17/part-0.parquet', 'size': 5135040, 'sha256': 'c49534cb036e3ec249b4bafc2a0ae90ec6e2b9e6bbc71468c48f3bfe87d1d8a0'}, {'path': 'trades/date=2026-08-18/part-0.parquet', 'size': 5332709, 'sha256': 'fda4423f06cdca8c600c1f8ebea4a3a8e8aa9c6dc1ab09d1976bdc55d36d7119'}, {'path': 'trades/date=2026-08-19/part-0.parquet', 'size': 6026816, 'sha256': '66efcbe9378301cfed374c2fa2a21ee4cb3836b6cc3e67970bec76f3f0687243'}, {'path': 'trades/date=2026-08-20/part-0.parquet', 'size': 6817251, 'sha256': '7776fe884d984d9e259fe0e805c5d4ba96f0a79941b2230d6e099238d7adc19f'}, {'path': 'trades/date=2026-08-21/part-0.parquet', 'size': 7341662, 'sha256': 'a684d2846a42f12286a45466e5bf7770b4651c456d89e5630871cf7cc171ce9c'}]}
URL='https://huggingface.co/datasets/'+PIN['dataset']+'/resolve/'+PIN['revision']+'/'

def prepare(root):
    root.mkdir(mode=0o700)
    for i,item in enumerate(PIN['files']):
        target=root/item['path']
        target.parent.mkdir(exist_ok=True,parents=True)
        url=URL+item['path']+'?download=true'
        result=subprocess.run(['curl','--proto','=https','--proto-redir','=https','-fsSL','--retry','2',
           '--connect-timeout','20','--max-time','200','--max-filesize',str(item['size']),url,'-o',str(target)],
           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=640)
        if result.returncode:
            print('Transfer failure',i,result.returncode)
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
    assert cfg['source']==PIN and cfg['repository']==os.environ['GITHUB_REPOSITORY'] and cfg['commit']==os.environ['GITHUB_SHA']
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
