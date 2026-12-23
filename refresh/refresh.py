"""Hourly public refresh. Only dated, validated observations replace existing data."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, date, timezone, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
import csv, json, math, time
import flow, prices, sec

ROOT = Path('btc-snapshot')
DAY = timedelta(days=1)
UTC = timezone.utc
FRED = 'https://fred.stlouisfed.org/graph/fredgraph.csv?id='
warnings = set()


def read(name):
    return (json.loads((ROOT/(name+'.json')).read_text()))


def write(name, obj):
    text = json.dumps(obj, allow_nan=False, ensure_ascii=False, separators=(',', ':'))
    if any(x in text for x in ('/Users/', 'file://', 'localhost', '127.0.0.1', 'Traceback')):
        raise ValueError('unsafe output')
    (ROOT/(name+'.json')).write_text(text+'\n')


def attempt(key, fn, fallback=None):
    for i in range(2):
        try:
            return fn()
        except Exception as exc:
            if i == 0:
                time.sleep(1)
            else:
                warnings.add(key)
                print('::warning::', key, type(exc).__name__, getattr(exc,'code',''))
    return fallback


def parallel(jobs):
    with ThreadPoolExecutor(5) as pool:
        tasks={k:pool.submit(attempt,k,v) for k,v in jobs.items()}
        return {k:t.result() for k,t in tasks.items()}


def market(now):
    old=read('dashboard')
    data=parallel({k:lambda k=k:prices.fetch_data(k) for k in ['daily','loss','valuation']})
    items={k:dict(value=v,received=now.isoformat()) for k,v in data.items() if v}
    rows=data['daily'] or []
    if len(rows)!=420 or any(r['day']!=str(now.date()-(420-i)*DAY) for i,r in enumerate(rows)):
        raise ValueError('incomplete daily')
    archive={r[0]:r for r in read('candles')}
    for r in rows:
        t=int(datetime.fromisoformat(r['day']).replace(tzinfo=UTC).timestamp())*1000
        archive[t]=[t,r['open'],r['high'],r['low'],r['close'],r['volume'],'USDT']
    history={}
    for t,op,hi,lo,cl,vol,unit in sorted(archive.values()):
        d=datetime.fromtimestamp(t/1000,UTC).date()
        if d < now.date():
            history[d]=prices.Bar(d,d+DAY,cl,hi,lo,vol)
    board=prices.Board(history,items,{}).dashboard()
    if not board['daily'] or board['state'] in ('stale','unavailable') or board['daily']['as_of']<old['daily']['as_of']:
        raise ValueError('incomplete stage')
    for k,field in [('loss','loss'),('valuation','mvrv')]:
        if not board[field] or (old[field] and board[field]['day']<old[field]['day']):
            board[field]=old[field]
            board['sources'][k]=dict(old['sources'][k],stale=True,error='沿用上次观测')
    evidence=prices.evidence(history,now.date())
    write('dashboard',board)
    write('candles',sorted(archive.values()))
    return evidence


def fred(key,now):
    with urlopen(FRED+key,timeout=15) as response:
        data=csv.reader(response.read().decode('utf-8-sig').splitlines())
        if next(data)[1]!=key:
            raise ValueError('series')
        values={date.fromisoformat(d):float(v) for d,v in data if v not in ('','.')}
    return {d:v for d,v in values.items() if d<now.date() and math.isfinite(v)}


def fed_statement(now):
    from email.utils import parsedate_to_datetime
    import xml.etree.ElementTree as ET
    with urlopen(Request('https://www.federalreserve.gov/feeds/press_monetary.xml',headers={'User-Agent':'BTC Cycle public dashboard UnokiIII@users.noreply.github.com'}),timeout=12) as stream:
        for item in ET.fromstring(stream.read()).iter('item'):
            link=item.findtext('link','')
            if 'issues FOMC statement' not in item.findtext('title','') or not link.startswith('https://www.federalreserve.gov/'):
                continue
            at=parsedate_to_datetime(item.findtext('pubDate'))
            if at<=now:
                return dict(label='FOMC 决议',at=at.isoformat(),text=str(at.date())+' · 美联储已发布政策声明，目标上限另见利率观测。',url=link)
    raise ValueError('missing FOMC statement')


def macro(now,old):
    ids='CPIAUCSL CPILFESL PAYEMS PCEPI DGS2 DGS10 DFEDTARU WALCL WTREGEN RRPONTSYD'.split()
    series=parallel({k:lambda k=k:fred(k,now) for k in ids})
    out={r['label']:r for r in old}
    stmt=attempt('FOMC',lambda:fed_statement(now))
    if stmt and stmt['at'][:10]>out.get('FOMC 决议',{}).get('at','')[:10]:
        out['FOMC 决议']=stmt
    if series['DGS2'] and series['DGS10']:
        out.pop('美债收益率',None)
    def put(label,day,text,*keys):
        if label in out and out[label].get('period','')>str(day):
            return
        out[label]=dict(label=label,period=str(day),at=now.isoformat(),text=f'{day} · {text}',
                        **{k:FRED+v for k,v in zip(['url','detail','third'],keys)})
    for k,label in [('CPIAUCSL','美国 CPI'),('CPILFESL','核心 CPI'),('PCEPI','美国 PCE'),('PAYEMS','美国非农')]:
        s=series[k]
        if not s: continue
        d=max(s)
        prev=(d-DAY).replace(day=1)
        if prev not in s: continue
        text=f'就业人数环比变化 {(s[d]-s[prev])*1000:+,.0f} 人' if k=='PAYEMS' else f'季调环比 {s[d]/s[prev]-1:+.2%}'
        put(label,d,text+'（观测月，FRED 当前版本）',k)
    for k,label in [('DFEDTARU','联邦基金目标上限'),('DGS2','美债 2 年'),('DGS10','美债 10 年')]:
        if series[k]:
            d=max(series[k])
            put(label,d,f'{series[k][d]:.2f}%',k)
    keys=('WALCL','WTREGEN','RRPONTSYD')
    a,b,c=(series[k] for k in keys)
    if a and b and c:
        def net(d):
            t=max((x for x in c if d-4*DAY<=x<=d),default=None)
            return a[d]-b[d]-1000*c[t] if t and d in a and d in b else None
        for d in sorted(a.keys() & b.keys(),reverse=True):
            if d>now.date()-7*DAY: continue
            v,u=net(d),net(d-91*DAY)
            if v and u:
                put('净流动性 13W',d,f'{v/100:,.1f} 亿美元 · 13 周 {v/u-1:+.2%}（滞后 7 天，FRED 当前版本，仅供观察）',*keys)
                break
    return sorted(out.values(),key=lambda r:r.get('period',r['at'][:10]),reverse=True)


def flows(now,old):
    hour=flow.HOUR
    end=int(now.timestamp())//hour*hour
    day=hour*24
    start=max(flow.epoch('2026-12-10T00:00'),end//day*day-4*day)
    windows=[(flow.instant(t)[:10],t,min(t+day,end)) for t in range(start,end,day)]
    jobs={'spot':lambda:flow.spot_hours(start,end),'kraken':lambda:flow.kraken_hours(start,end),
          'gate':lambda:flow.gate_hours(start,end),'binance':lambda:flow.binance_archive(windows)}
    data=parallel(jobs)
    old['problems']={k:'刷新失败' for k,v in data.items() if not v}
    if not data['spot'] or end-hour not in data['spot'] or flow.instant(end)<old['latest_complete_hour']:
        warnings.add('flow-lag')
        return
    def rebuild(group,intervals):
        prior={r['start']:r for r in old[group]}
        for label,a,b in intervals:
            row=flow.window_metrics(label,a,b,**{k:v or {} for k,v in data.items()})
            prev=prior.get(row['start'])
            if row['cvd'] is None:
                warnings.add('spot-gap')
                continue
            if prev and prev['end']==row['end']:
                for k in ('gate','kraken','binance'):
                    if row[k]['change'] is None and prev[k]['change'] is not None:
                        row[k]=dict(prev[k],retained_at=prev[k].get('retained_at',old['as_of']))
            prior[row['start']]=row
        return sorted(prior.values(),key=lambda r:r['start'])
    daily=rebuild('daily',windows)
    if daily[-1]['end']!=flow.instant(end): raise ValueError('incomplete current day')
    for key in ('gate','kraken'):
        if daily[-1][key]['change'] is None: warnings.add(key+'-lag')
    old['daily']=daily
    old['rows']=rebuild('rows',[('后续观察 · '+d,a,b) for d,a,b in windows])
    old['hourly']=rebuild('hourly',[(flow.instant(t)[:16],t,t+hour) for t in range(start,end,hour)])[-2160:]
    old.update(as_of=now.isoformat(),latest_complete_hour=flow.instant(end))


def institutions(now):
    cycles=read('cycles')
    strategy=cycles['followup']['strategy']
    verified=read('verified-strategy')
    if verified['check']['at']>=strategy['check']['at']:
        strategy.update(verified)
    filings=attempt('SEC',lambda:sec.filings(now))
    if filings:
        known={x['accession'] for x in strategy['filings']} | set(verified.get('excluded',[]))
        strategy['pending']=[f for key,f in filings.items() if key not in known]
        strategy['scanned']=now.isoformat()
    strategy['index_failed']=not bool(filings)
    tmtg=attempt('TMTG',lambda:sec.filings(now,'1849635'))
    if tmtg is not None:
        strategy['related']=sorted(tmtg.values(),key=lambda f:f['accepted'],reverse=True)[:5]
        strategy['related_scan']=now.isoformat()
    return strategy


def main():
    now=datetime.now(UTC)
    followup=read('cycles')['followup']
    current=attempt('stage',lambda:market(now))
    if current: followup['prices']=current
    followup['strategy']=attempt('disclosures',lambda:institutions(now),followup['strategy'])
    for name in ('cycles','market-round-5','cycle-5'):
        doc=read(name)
        doc['followup']=followup
        urls={e['url'] for e in doc['events'] if 'url' in e}
        for f in followup['strategy']['filings']:
            if f['url'] in urls: continue
            note=' · '.join(f"{label} {f[k]:,} BTC" for k,label in [('buys','买入'),('sells','卖出'),('holdings','持仓')] if f[k] is not None)
            doc['events'].append(dict(id='strategy-'+f['accession'],at=f['accepted'],kind='industry',
                title='Strategy 披露 · '+(note or '融资'),note=f['funding'],url=f['url'],rounds=[5],week=None,outcomes={},close=None,unit='USDT'))
        write(name,doc)
    if __package__:
        from . import pressure
    else:
        import pressure
    info=read('round-flow')
    attempt('gate-pressure',lambda:pressure.update(now,info))
    info['macro']=attempt('macro',lambda:macro(now,info['macro']),info['macro'])
    attempt('funding',lambda:flows(now,info))
    info['sync']=dict(at=now.isoformat(),warnings=sorted(warnings))
    write('round-flow',info)
    print(now,'closed hour',info['latest_complete_hour'],'stage',read('dashboard')['daily']['as_of'],'issues',sorted(warnings))

if __name__=='__main__':
    main()
