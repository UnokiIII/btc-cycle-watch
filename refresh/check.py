from refresh import read
from datetime import datetime, timezone
board=read('dashboard')
now=datetime.now(timezone.utc)
for k in ('weekly','structure','daily'):
    assert datetime.fromisoformat(board['sources'][k]['observed'])<=now
assert board['local_model'] is None
assert board['daily']['close']==read('candles')[-1][4]
flow=read('round-flow')
assert datetime.fromisoformat(flow['latest_complete_hour'])<=now
for group in ['hourly','daily','rows']:
    for r in flow[group]:
        assert r['start']<r['end']<=flow['latest_complete_hour']
        assert r['cvd'] is None or r['hours_expected']==r['hours_seen']
        for exchange in ('binance','gate','kraken'):
            oi=r[exchange]
            assert oi['change'] is None or (oi['start_at']<=r['start'] and oi['end_at']<=r['end'])
assert read('cycles')['followup']==read('market-round-5')['followup']
print('Validated stage, candle, closed hour, OI boundaries and public disclosures')

for row in flow['macro']:
    if row['label']=='净流动性 13W' and row.get('period'):
        assert float(row['text'].split(' · ')[1].split()[0].replace(',',''))>10000

if __import__('pathlib').Path('btc-snapshot/news.json').exists():
    archive=read('news')
    assert len({r['id'] for r in archive})==len(archive)
    for name in ('cycles','cycle-5','market-round-5'):
        urls={e.get('url') for e in read(name)['events']}
        for row in archive:
            assert row['url'].startswith('https://') and row['url'] in urls
            assert datetime.fromisoformat(row['at'])<=now
