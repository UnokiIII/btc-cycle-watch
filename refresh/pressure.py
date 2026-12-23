"""Optional derivatives context. Never complete missing samples with zeros."""
from datetime import datetime, timezone
from math import isfinite
if __package__:
    from . import flow
else:
    import flow

def aggregate(rows, end):
    samples={int(r['time']):r for r in rows}
    day=[samples[t] for t in range(end-86400,end,3600)]
    def total(k):
        values=[float(r[k]) for r in day]
        if not all(isfinite(v) and v>=0 for v in values):
            raise ValueError(k)
        return sum(values)
    return dict(end=flow.instant(end),contracts=total('long_taker_size')-total('short_taker_size'),
                longUSD=total('long_liq_usd'),shortUSD=total('short_liq_usd'),hours=len(day),url=flow.GATE)

def update(now, data):
    end=int(now.timestamp())//86400*86400
    if data.get('pressure',{}).get('end')!=flow.instant(end):
        rows=flow.fetch(flow.GATE,contract='BTC_USDT',interval='1h',limit=72)
        data['pressure']=aggregate(rows,end)
    url=flow.GATE.replace('contract_stats','funding_rate')
    rates=flow.fetch(url,contract='BTC_USDT',limit=10)
    t,r=max((int(i['t']),float(i['r'])) for i in rates if int(i['t'])<=now.timestamp() and isfinite(float(i['r'])))
    data['rate']=dict(at=flow.instant(t),rate=r,url=url)
