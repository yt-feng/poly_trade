def run(root,config):
    import duckdb
    db=duckdb.connect(':memory:',config={'threads':1,'memory_limit':'1GB'})
    out={}
    for f in sorted((root/'prices'/'btc').glob('*.parquet')):
        data={}
        data['sources']=db.execute('select source,count(*) from read_parquet(?) group by 1',[str(f)]).fetchall()
        data['clock']=db.execute("""select count(*),count(distinct exchangeTimestampMs//1000),
           countif(exchangeTimestampMs%1000=0),countif(receivedTimestampMs>=exchangeTimestampMs),
           median(receivedTimestampMs-exchangeTimestampMs),countif(price>0),count(distinct timestampMs//1000)
           from read_parquet(?) where lower(source) like '%chain%'""",[str(f)]).fetchone()
        out[f.stem]=data
    db.close()
    return out
