"""Schema-only validation of CC BY 4.0 public feed files."""
import gzip,subprocess,hashlib,json
from collections import Counter
def fmt(v,k='',n=0):
    if n>4:return 'nested'
    if isinstance(v,list):return ['array',fmt(v[0],'',n+1) if v else None]
    if isinstance(v,dict):return {x:fmt(y,x,n+1) for x,y in v.items()}
    return type(v).__name__+('/'+str(len(str(v))) if k in ('timestamp','timestamp_ms','ts') else '')
def run(root,cfg,source):
    out={}
    for k,m in source.items():
        a=m['files'][0]
        f=root/(k+'.gz')
        u='https://huggingface.co/datasets/'+m['dataset']+'/resolve/'+m['revision']+'/'+a['path']+'?download=true'
        z=subprocess.run(['curl','-fsSL','--proto','=https','--proto-redir','=https','--retry','2','--max-time','350','--max-filesize',str(a['size']),u,'-o',str(f)],capture_output=True)
        assert not z.returncode and f.stat().st_size==a['size']
        with f.open('rb') as h:assert hashlib.file_digest(h,'sha256').hexdigest()==a['sha256']
        if a['path'].endswith('.parquet'):
            import duckdb
            db=duckdb.connect(':memory:')
            out[k]=db.execute('describe select * from read_parquet(?)',[str(f)]).fetchall()
            continue
        details={};count=Counter()
        with gzip.open(f) as h:
            for i,line in enumerate(h):
                raw=line.split(b'\t',2)
                if len(raw)!=3:count['short']+=1;continue
                try:v=json.loads(raw[-1])
                except ValueError:count['text']+=1;continue
                obj=v[0] if type(v)==list and len(v) else v
                if not isinstance(obj,dict):continue
                tag=':'.join(str(obj.get(q,''))[:42] for q in ('event_type','topic','type'))
                count[tag]+=1
                if tag not in details and len(details)<14:details[tag]=[len(raw[0]),len(raw[1]),fmt(v)]
                if i>20000:break
        out[k]=dict(count=count,schema=details)
    return {'format':dict(formats=out)}
