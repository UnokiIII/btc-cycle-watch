"""Refresh the local BTC flow evidence snapshot from public market endpoints."""
import csv
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO, StringIO
import json
from threading import Lock, Thread
from time import monotonic
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen
from zipfile import ZipFile

UTC = timezone.utc
HOUR = 3600
SPOT = 'https://data-api.binance.vision/api/v3/klines'
GATE = 'https://api.gateio.ws/api/v4/futures/usdt/contract_stats'
KRAKEN = 'https://futures.kraken.com/api/charts/v1/analytics/PF_XBTUSD/open-interest'
ARCHIVE = 'https://data.binance.vision/data/futures/um/daily/metrics/BTCUSDT/'


WINDOWS = (
    ('前期参照', '2026-11-15T00:00', '2026-12-02T00:00'),
    ('连续下跌', '2026-12-02T00:00', '2026-12-06T00:00'),
    ('初步修复', '2026-12-06T00:00', '2026-12-08T00:00'),
    ('修复后盘整', '2026-12-08T00:00', '2026-12-09T00:00'),
    ('上涨 · FOMC 前', '2026-12-09T00:00', '2026-12-09T19:00'),
    ('FOMC 后当日', '2026-12-09T19:00', '2026-12-10T00:00'),
)


def epoch(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp())


def instant(value):
    return datetime.fromtimestamp(value, UTC).isoformat(timespec='minutes')


def fetch(base, **query):
    url = base + '?' + urlencode(query)
    with urlopen(url, timeout=12) as response:
        return json.load(response)


def spot_hours(start, end):
    items = []
    for at in range(start,end,1000*HOUR):
        items.extend(fetch(SPOT, symbol='BTCUSDT', interval='1h', startTime=at*1000,
                           endTime=min(end,at+1000*HOUR)*1000-1, limit=1000))
    return {r[0]//1000: (Decimal(r[1]), Decimal(r[4]), Decimal(r[7]), 2*Decimal(r[10])-Decimal(r[7]))
            for r in items if start*1000 <= r[0] < end*1000 and r[6] == r[0]+HOUR*1000-1}


def gate_hours(start, end):
    rows = {}
    for at in range(start, end+HOUR, 95*HOUR):
        try:
            page = fetch(GATE, contract='BTC_USDT', interval='1h', limit=96, **{'from': at})
        except HTTPError as error:
            if error.code == 400:
                continue
            raise
        rows.update((int(r['time']), Decimal(str(r['open_interest']))) for r in page if start<=int(r['time'])<=end)
    return rows


def kraken_hours(start, end):
    rows = {}
    for at in range(start-HOUR, end, 95*HOUR):
        page = fetch(KRAKEN, since=at, to=min(end, at+95*HOUR)-1, interval=HOUR)['result']
        rows.update((int(ts)+HOUR, Decimal(ohlc[3])) for ts, ohlc in zip(page['timestamp'], page['data'])
                    if start<=int(ts)+HOUR<=end and ohlc[3] is not None)
    return rows


def archive_day(day):
    url = ARCHIVE + f'BTCUSDT-metrics-{day}.zip'
    try:
        with urlopen(url, timeout=8) as response:
            content = BytesIO(response.read())
    except HTTPError as error:
        if error.code == 404:
            return {}
        raise
    with ZipFile(content) as archive:
        table = csv.DictReader(StringIO(archive.read(archive.namelist()[0]).decode('utf-8-sig')))
        return {epoch(row['create_time']): value
                for row in table if row['symbol']=='BTCUSDT' and row['sum_open_interest']
                and (value := Decimal(row['sum_open_interest'])).is_finite() and value > 0}


def binance_archive(windows):
    boundaries = {at for _, start, end in windows for at in (start,end)}
    days = {instant(at)[:10] for bound in boundaries for at in (bound, bound-600)}
    result = {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        for values in pool.map(archive_day, sorted(days)):
            result.update(values)
    return result


def interest(samples, start, end, tolerance):
    keys = sorted(samples)
    def sample(at):
        index = bisect_right(keys,at)-1
        return keys[index] if index>=0 and at-keys[index]<=tolerance else None
    a, b = sample(start), sample(end)
    return dict(start_at=instant(a) if a is not None else None, end_at=instant(b) if b is not None else None,
                start=float(samples[a]) if a is not None else None, end=float(samples[b]) if b is not None else None,
                change=float(samples[b]/samples[a]-1) if a is not None and b is not None and samples[a]>0 else None)


def window_metrics(label, start, end, spot, gate, kraken, binance, step=HOUR):
    hours = list(range(start,end,step))
    complete = all(at in spot for at in hours)
    turnover = sum(spot[at][2] for at in hours) if complete else None
    cvd = sum(spot[at][3] for at in hours) if complete else None
    return dict(label=label,start=instant(start),end=instant(end), interval='日' if step==24*HOUR else '小时',
                hours_expected=len(hours),hours_seen=sum(at in spot for at in hours),
                price_change=float(spot[hours[-1]][1]/spot[start][0]-1) if complete else None,
                cvd=float(cvd) if complete else None,cvd_share=float(cvd/turnover) if turnover else None,
                gate=interest(gate,start,end,0),kraken=interest(kraken,start,end,0),
                binance=interest(binance,start,end,600))


