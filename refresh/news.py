"""Read-only event monitor. Store announcements, never infer trading direction."""
import concurrent.futures as futures
import hashlib, html, json, re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

UTC = timezone.utc
FEEDS = {
    'Bitcoin Core': 'https://bitcoincore.org/en/rss.xml',
    'Bitcoin Optech': 'https://bitcoinops.org/feed.xml',
    'NIST': 'https://www.nist.gov/news-events/news/rss.xml',
    'Google Research': 'https://research.google/blog/rss/',
    'Google': 'https://blog.google/innovation-and-ai/technology/research/rss/',
    'SEC': 'https://www.sec.gov/news/pressreleases.rss',
    'CoinDesk': 'https://www.coindesk.com/arc/outboundfeeds/rss/',
    'Decrypt': 'https://decrypt.co/feed',
    'Cointelegraph': 'https://cointelegraph.com/rss',
    'Bitcoin Magazine': 'https://bitcoinmagazine.com/feed',
}
MEDIA = {'CoinDesk','Decrypt','Cointelegraph','Bitcoin Magazine'}
PRIMARY = {urlsplit(v).hostname for k,v in FEEDS.items() if k not in MEDIA} | {
    'www.coinbase.com','www.binance.com','blog.kraken.com','www.cftc.gov',
    'www.justice.gov','www.federalreserve.gov','www.anthropic.com','www.strategy.com',
    'www.ibm.com','csrc.nist.gov','quantumai.google','bips.dev','www.congress.gov',
    'home.treasury.gov'}
QUANTUM = re.compile(r'quantum|\bpqc\b|\bbip[- ]?36[01]\b|\bml-dsa\b', re.I)
ASSET = re.compile(r'\b(?:bitcoin|btc|crypto(?:currency|currencies)?|stablecoins?|digital assets?|coinbase|binance|tether|zcash|usdt|usdc|microstrategy)\b',re.I)
IMPACT = re.compile(r'hack|breach|insolv|bankrupt|exploit|suspend|outage|seiz|liquidat|approv|enforce|withdraw|indict|charg|lawsuit|depeg|reserves?|fork|upgrade|etf|custody|regulat|legislat|bill|stolen|fraud|sanction|treasury|purchas|acquir',re.I)
REPO = 'https://github.com/anthropics/crypto-notes'
API = 'https://api.github.com/repos/'
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None

def get(url):
    req=Request(url,headers={'User-Agent':'BTC-cycle-watch/1.0 (+https://github.com/UnokiIII/btc-cycle-watch)'})
    with build_opener(NoRedirect).open(req,timeout=9) as resp:
        data=resp.read(4000001)
    if len(data)>4000000 or b'<!ENTITY' in data.upper():
        raise ValueError('unsafe response')
    return data

def moment(value):
    try:
        dt=datetime.fromisoformat(value.replace('Z','+00:00'))
    except ValueError:
        dt=parsedate_to_datetime(value)
    if not dt.tzinfo: raise ValueError('timezone')
    return dt.astimezone(UTC)

def valid(url,hosts):
    u=urlsplit(url)
    return (u.scheme=='https' and u.netloc in hosts and len(u.path)>4
            and not re.search(r'[\s<>"\\]',url) and len(url)<600)

def clean(text):
    return ' '.join(html.unescape(re.sub('<[^>]*>',' ',text)).split())[:175]

def event(name,when,title,url,pq=False,via=None):
    label='量子动态' if pq else ('开发者' if name.startswith('Bitcoin') else '行业公告')
    note='仅记录来源发布的内容，不代表已实施或已发生安全事故。'
    if via: note=f'由 {via} 追溯至官方页面，时间取媒体报道时刻。'+note
    return dict(id='news-'+hashlib.sha256(url.encode()).hexdigest()[:20],category='industry',
                at=when.isoformat(),title=f'【{label}】{name} · {clean(title)}',url=url,note=note)

def entries(blob):
    root=ElementTree.fromstring(blob)
    rows=[x for x in root.iter() if x.tag.split('}')[-1] in ('item','entry')]
    if not rows: raise ValueError('empty feed')
    for item in rows[:100]:
        fields={}
        for x in item:
            fields.setdefault(x.tag.split('}')[-1],(x.get('href') or x.text or '').strip())
        try:
            yield moment(fields.get('pubDate') or fields['published']),clean(fields['title']),fields['link'].split('#')[0].split('?')[0],fields.get('summary') or fields.get('description','')
        except (KeyError,ValueError,TypeError): continue

def primary_links(page):
    for link in re.findall(r"""href=["'](https://[^"'<> ]+)["']""",page,re.I):
        url=html.unescape(link).split('#')[0].split('?')[0]
        if valid(url,PRIMARY) or (valid(url,{'github.com'}) and url.startswith(('https://github.com/bitcoin/bips/','https://github.com/bitcoin/bitcoin/releases/'))):
            yield url

def trace(name,when,title,url):
    page=get(url).decode('utf8','replace')
    article=re.search(r'<article\b.*?</article>',page,re.I|re.S)
    for link in list(dict.fromkeys(primary_links(article[0] if article else page)))[:3]:
        try:
            body=get(link).decode('utf8','replace')
            match=re.search('<title[^>]*>(.*?)</title>',body,re.I|re.S)
            if not match: continue
            headline=clean(match[1])
            # Publish only the linked issuer's own headline, never a press paraphrase.
            pq=bool(QUANTUM.search(headline) and QUANTUM.search(title))
            if pq or (ASSET.search(headline) and IMPACT.search(headline) and
                      set(ASSET.findall(title.lower())) & set(ASSET.findall(headline.lower()))):
                return event(urlsplit(link).hostname,when,headline,link,pq,name)
        except Exception: continue

def feed(name,now,known):
    url=FEEDS[name]
    rows=[]
    pending=[]
    data=list(entries(get(url)))
    if not data: raise ValueError('no dated entries')
    for when,title,link,summary in sorted(data,key=lambda x:not bool(QUANTUM.search(x[1]))):
        if not now-timedelta(days=7)<=when<=now or not title or link in known: continue
        if not valid(link,{urlsplit(url).hostname}): continue
        pq=bool(QUANTUM.search(title))
        if name in MEDIA:
            if pq or (ASSET.search(title) and IMPACT.search(title)):
                pending.append((name,when,title,link))
        elif name=='Bitcoin Core' or (name=='Bitcoin Optech' and '/en/newsletters/' in link):
            rows.append(event(name,when,title,link,pq or bool(QUANTUM.search(clean(summary)))))
        elif pq or (name=='SEC' and ASSET.search(title)):
            rows.append(event(name,when,title,link,pq))
    return rows,pending

def github(name,now,known):
    repo,tag={'Anthropic':('anthropics/crypto-notes','研究笔记更新'), 'BIPs':('bitcoin/bips','比特币改进提案更新')}[name]
    commits=json.loads(get(API+repo+'/commits?per_page=50'))
    if not isinstance(commits,list) or not commits: raise ValueError('commits')
    rows=[]
    for c in commits:
        info=c['commit']
        when=moment(info['committer']['date'])
        sha=c['sha']
        if not re.fullmatch('[a-f0-9]{40}',sha) or not now-timedelta(days=7)<=when<=now: continue
        if sha=='a9d52cd52f439085d5bcb306a8c318cd258878e9': continue
        title=info['message'].splitlines()[0]
        pq=bool(QUANTUM.search(title))
        if name=='BIPs' and not pq and not re.search(r'(?i)(new bip|assign|activate|final status)',title): continue
        url='https://github.com/'+repo+'/commit/'+sha
        if url not in known:
            number=re.search(r'(?i)\bbip[- ]?(\d{1,4})\b',title)
            if number and name=='BIPs': tag='BIP '+number[1]+' 提案仓库更新'
            rows.append(event('Bitcoin BIPs' if name=='BIPs' else name,when,tag+' · '+sha[:8],url,pq))
    return rows,[]

def scan(previous,now):
    known={x['url'] for x in previous}
    found=[]; leads=[]; errors=[]
    with futures.ThreadPoolExecutor(8) as pool:
        jobs={pool.submit(feed if n in FEEDS else github,n,now,known):n for n in [*FEEDS,'Anthropic','BIPs']}
        for job,name in jobs.items():
            try:
                rows,items=job.result()
                found.extend(rows); leads.extend(items)
                print(name,'verified',len(rows),'leads',len(items))
            except Exception as exc:
                errors.append(name)
                print('::warning::Feed unavailable',name,type(exc).__name__)
        jobs={pool.submit(trace,*item):item for item in leads[:64]}
        pending=[item[3] for item in leads[64:]]
        for job,item in jobs.items():
            try: row=job.result()
            except Exception: row=None
            if row: found.append(row)
            else: pending.append(item[3])
    if len(errors)==len(FEEDS)+2: raise RuntimeError('All sources unavailable')
    by_url={x['url']:x for x in previous}
    for x in sorted(found,key=lambda r:r['at']):
        by_url.setdefault(x['url'],x)
    return sorted(by_url.values(),key=lambda x:x['at']),dict(at=now.isoformat(),errors=errors,pending=pending)

def merge(doc,rows,candles,now):
    existing={e.get('url') for e in doc['events']}
    closes={datetime.fromtimestamp(c[0]/1000,UTC).date():c[4] for c in candles if c[0]/1000+86400<=now.timestamp()}
    for r in rows:
        if r['url'] in existing or moment(r['at'])>now: continue
        doc['events'].append(dict(id='import-'+r['id'],kind='industry',at=r['at'],title=r['title'],
          url=r['url'],note=r['note'],rounds=[5],week=None,close=None,unit='USDT',outcomes={}))
        existing.add(r['url'])
    for e in doc['events']:
        if not e['id'].startswith(('import-news-','import-anthropic-notes-')):continue
        day=moment(e['at']).date()
        if day in closes:
            e['close']=closes[day]
            e['outcomes']={str(n):100*(closes[day+timedelta(days=n)]/closes[day]-1) if day+timedelta(days=n) in closes else None for n in [1,3,7,30]}
    return doc

def save(path,data):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(',',':'))+'\n')
    tmp.replace(path)

if __name__=='__main__':
    now=datetime.now(UTC)
    root=Path('btc-snapshot')
    path=root/'news.json'
    rows,status=scan(json.loads(path.read_text()),now)
    print('Verified archive',len(rows),'unconfirmed',len(status['pending']))
    save(Path('news-review.json'),status)
    save(path,rows)
    candles=json.loads((root/'candles.json').read_text())
    for name in ('cycles','cycle-5','market-round-5'):
        file=root/(name+'.json')
        save(file,merge(json.loads(file.read_text()),rows,candles,now))
