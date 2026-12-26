"""Sealed timestamp coverage only. No outcomes, forecasts, or simulated trades."""
import datetime,hashlib,subprocess,os,duckdb
def run(root,config,source):
    assert os.environ['GITHUB_ACTIONS']=='true'
    meta=source['spot']
    assert meta['dataset']=='Fahri-5/updown-5m-polymarket-raw'
    requested=config['base']['windows']['availability']
    conn=duckdb.connect(':memory:',config={'threads':1,'memory_limit':'1GB'})
    audit={};report={};best={};prev=None;length=0
    q="""SELECT DISTINCT exchangeTimestampMs//1000 AS sec FROM read_parquet(?)
         WHERE lower(source)='chainlink' and price>0 and receivedTimestampMs>0
             and exchangeTimestampMs%1000=0 and exchangeTimestampMs>=? and exchangeTimestampMs<?
         ORDER BY sec"""
    for f in sorted(meta['files'],key=lambda x:x['path']):
        day=f['path'][4:14]
        assert f['path']=='btc/'+day+'.parquet' and day in requested
        start=(datetime.date.fromisoformat(day)-datetime.date(1970,1,1)).days*86400
        month=day[:7]
        url='https://huggingface.co/datasets/'+meta['dataset']+'/resolve/'+meta['revision']+'/'+f['path']+'?download=true'
        tmp=root/'one-day.parquet'
        subprocess.run(['curl','--proto','=https','--proto-redir','=https','--max-filesize',str(f['size']),
            '--retry','3','--retry-all-errors','--connect-timeout','20','--max-time','360','-fsSL',url,'-o',str(tmp)],
            check=True,timeout=1460,capture_output=True)
        assert tmp.stat().st_size==f['size']
        with tmp.open('rb') as fp:assert hashlib.file_digest(fp,'sha256').hexdigest()==f['sha256']
        sql="""with rows as (
            select lower(trim(coalesce(source,'(none)'))) as provider,
            exchangeTimestampMs as venue, receivedTimestampMs as recv,
            (price>0 and receivedTimestampMs>0) as valid
            from read_parquet(?))
            select provider, count(*), countif(valid), countif(valid and venue%1000=0),
            countif(valid and recv<venue), min(venue),max(venue),min(recv),max(recv),
            count(distinct case when valid then venue//1000 end),
            count(distinct case when valid and venue%1000=0 then venue//1000 end)
            from rows group by provider order by provider"""
        names=['source','rows','good','aligned','early','min_venue','max_venue','min_received','max_received','distinct_seconds','aligned_seconds']
        sources=[dict(zip(names,row)) for row in conn.execute(sql,[str(tmp)]).fetchall()]
        assert len(sources)<200
        audit[day]=sources
        seconds=[v[0] for v in conn.execute(q,[str(tmp),start*1000,(start+86400)*1000]).fetchall()]
        daylong=n=0
        for t in seconds:
            length=(length+1 if t==prev else 1)
            n=(n+1 if t==prev else 1)
            prev=t+1
            daylong=max(daylong,n)
            if length>best.get(month,{}).get('seconds',0):best[month]=dict(seconds=length,end_exclusive=prev,start=prev-length)
        longest=max(y-x-1 for x,y in zip([start-1]+seconds,seconds+[start+86400]))
        report[day]=dict(seconds=len(seconds),missing=86400-len(seconds),max_gap=longest,longest_day_run=daylong)
        tmp.unlink()
    conn.close()
    assert sorted(report)==sorted(requested)
    return dict(availability=dict(checked=True,sources=audit,dates=report,longest=best,strategy_evaluated=False))
