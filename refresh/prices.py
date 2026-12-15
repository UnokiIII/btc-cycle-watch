from bottom_model import *
import json, math
from urllib.request import Request, urlopen
from urllib.parse import urlencode
MARKET_CHANGE = date(2017, 8, 18)
BITSTAMP_OUTAGE = frozenset(date(2015, 1, day) for day in range(5, 10))
MARKET = 'https://data-api.binance.vision/api/v3'
CANDLES = MARKET + '/klines'
QUOTE = MARKET + '/aggTrades?symbol=BTCUSDT&limit=1'
COIN = 'https://community-api.coinmetrics.io/v4/timeseries/asset-metrics'
LOSS = 'https://api.bitcoin-data.com/v1/realized-loss'
CLOCK = lambda: datetime.now(UTC)
CACHE_TTL = {'quote': 5, 'daily': 60, 'valuation': 900, 'loss': 1800, 'cycle_tip': 60}
LABELS = {'quote': 'Binance 现货成交', 'daily': 'Binance 现货日线',
          'valuation': 'Coin Metrics Community', 'loss': 'BGeometrics'}
PAGES = {'quote': QUOTE, 'daily': CANDLES + '?symbol=BTCUSDT&interval=1d&limit=420',
         'valuation': COIN + '?assets=btc&metrics=CapMVRVCur%2CAssetEODCompletionTime&limit_per_asset=14',
         'loss': LOSS}


def iso_seconds(seconds):
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def http_json(url, body=None, timeout=10):
    headers = {'Accept': 'application/json'}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    request = Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def positive(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError('Invalid numeric value')
    return value


def fetch_data(name):
    now = CLOCK()
    if name == 'quote':
        item, = http_json(QUOTE)
        instant = float(item['T']) / 1000
        if not 0 < instant <= now.timestamp() + 10:
            raise ValueError('Unexpected quote time')
        return dict(price=positive(item['p']), time=iso_seconds(instant))
    if name == 'daily':
        # Explicitly fetch only closed bars, using the UTC day boundary.
        url = CANDLES + '?' + urlencode(dict(symbol='BTCUSDT', interval='1d', limit=420,
            endTime=int(datetime.combine(now.date(), datetime.min.time(), UTC).timestamp() * 1000) - 1))
        rows = []
        for candle in http_json(url):
            opened, closed = int(candle[0]), int(candle[6])
            day = datetime.fromtimestamp(opened / 1000, UTC).date()
            if closed != opened + 86_399_999 or opened % 86_400_000 or closed >= now.timestamp() * 1000:
                continue
            op, high, low, close = map(positive, (candle[1], candle[2], candle[3], candle[4]))
            volume = float(candle[5])
            if not low <= min(op, close) <= max(op, close) <= high or not math.isfinite(volume) or volume < 0:
                raise ValueError('Invalid OHLCV')
            rows.append(dict(day=str(day), open=op, close=close, high=high, low=low, volume=volume))
        if len(rows) < 120 or len({row['day'] for row in rows}) != len(rows):
            raise ValueError('Insufficient or duplicate closed daily bars')
        return rows
    if name == 'valuation':
        url = COIN + '?' + urlencode(dict(assets='btc', metrics='CapMVRVCur,AssetEODCompletionTime',
                                            start_time=now.date() - 20 * DAY, page_size=40))
        rows = []
        for item in http_json(url)['data']:
            if not item.get('CapMVRVCur') or not item.get('AssetEODCompletionTime'):
                continue
            day = date.fromisoformat(item['time'][:10])
            end = datetime.combine(day + DAY, datetime.min.time(), UTC).timestamp()
            completed = int(item['AssetEODCompletionTime'])
            if end <= completed <= now.timestamp():
                rows.append(dict(day=str(day), value=positive(item['CapMVRVCur']), completed=iso_seconds(completed)))
        if not rows:
            raise ValueError('MVRV has no completed observations')
        return sorted(rows, key=lambda row: row['day'])
    rows = []
    for item in http_json(LOSS):
        day = date.fromisoformat(item['d'])
        loss = float(item['realizedLoss'])
        if day < now.date() and math.isfinite(loss):
            rows.append(dict(day=str(day), value=abs(loss)))
    if not rows:
        raise ValueError('No realized loss observations')
    return sorted(rows, key=lambda row: row['day'])[-365:]



class Board:
    def __init__(self, history, items, errors):
        self.history, self.items, self.errors = history, items, errors

    def read(self):
        return self.items, self.errors, set()

    def cycle_selloffs(self, prices, cutoff):
        return daily_selloffs(prices, cutoff, MARKET_CHANGE, BITSTAMP_OUTAGE)

    def dashboard(self):
        items, errors, inflight = self.read()
        now = CLOCK()
        last_complete = now.date()

        def source(name, last, stale):
            item = items.get(name, {})
            return dict(name=LABELS[name], url=PAGES[name], observed=last, fetched=item.get('received'),
                        stale=stale, error=errors.get(name), loading=name in inflight)

        daily_rows = {}
        for row in items.get('daily', {}).get('value', []):
            day = date.fromisoformat(row['day'])
            if day < last_complete:
                daily_rows[day] = Bar(day, day + DAY, row['close'], row['high'], row['low'], row['volume'])
        recent = [daily_rows[key] for key in sorted(daily_rows)]
        daily_asof = recent[-1].end if recent else None
        daily_stale = daily_asof != last_complete

        combined = dict(self.history)
        combined.update(daily_rows)
        selloff_bars = dict(combined)
        for day_text, close in items.get('selloff_closes', {}).items():
            day = date.fromisoformat(day_text)
            if day < last_complete and day not in daily_rows:
                selloff_bars[day] = Bar(day, day+DAY, close, close, close)
        weeks = aggregate(combined, 7, last_complete)
        week = weekly_valuation(weeks)
        expected_week = last_complete - ((last_complete - ANCHOR).days % 7) * DAY
        # The stored close history can populate the weekly card while the live feed reconnects.
        week_asof = week['end'] if week else None
        if week:
            week['end'] = stamp(week['end'])
        daily_analysis = daily_watch(recent)

        valuations = items.get('valuation', {}).get('value', [])
        mvrv = valuations[-1] if valuations else None
        mvrv_stale = not mvrv or (last_complete - date.fromisoformat(mvrv['day'])).days > 3
        loss_rows = items.get('loss', {}).get('value', [])
        latest_loss = loss_rows[-1] if loss_rows else None
        loss_stale = not latest_loss or (last_complete - date.fromisoformat(latest_loss['day'])).days > 3
        loss_by_day = {date.fromisoformat(row['day']): row['value'] for row in loss_rows}

        bars = aggregate(daily_rows, 3, last_complete)
        setup = structure(bars, loss_by_day)
        expected_three = last_complete - ((last_complete - ANCHOR).days % 3) * DAY
        structure_stale = not bars or bars[-1].end != expected_three
        if setup:
            setup['next_close'] = stamp(expected_three + 3 * DAY)
        state, title, summary = assessment(week, setup, daily_analysis, week_asof != expected_week or structure_stale)
        observations = dict(
            daily=source('daily', stamp(daily_asof) if daily_asof else None, daily_stale),
            valuation=source('valuation', mvrv['completed'] if mvrv else None, mvrv_stale),
            loss=source('loss', latest_loss['day'] if latest_loss else None, loss_stale),
        )
        observations['weekly'] = dict(observations['daily'], observed=week['end'] if week else None,
                                      stale=week_asof != expected_week)
        observations['structure'] = dict(observations['daily'], observed=setup['as_of'] if setup else None,
                                         stale=structure_stale)
        return dict(state=state, title=title, summary=summary, computed=now.isoformat(),
                    weekly=week, mvrv=mvrv, structure=setup, daily=daily_analysis, loss=latest_loss,
                    selloffs=dict(start=str(min(selloff_bars)) if selloff_bars else None,
                                  end=str(max((d for d in selloff_bars if d < last_complete), default=last_complete-DAY)),
                                  rows=self.cycle_selloffs(selloff_bars, last_complete)),
                    chart=[dict(time=stamp(row.end), close=row.close, high=row.high, low=row.low,
                                volume=row.volume) for row in recent[-180:]],
                    sources=observations, local_model=None)

START = date(2026, 12, 8)
TEST = 45867.57
RECOVER = 48766.96
WEAK = 42938.99
FLOOR = 40832.87


def evidence(daily, cutoff):
    daily = {day: bar for day, bar in daily.items() if day < cutoff}
    tested = recovered = weakened = invalidated = None
    cursor = START
    while cursor < cutoff and cursor in daily:
        bar = daily[cursor]
        if bar.close < WEAK:
            weakened = bar
            tested = recovered = None
        elif tested and bar.close > RECOVER:
            recovered = recovered or bar
        elif bar.low <= TEST <= bar.close:
            tested = tested or bar
        cursor += DAY
    latest = daily.get(cursor - DAY)

    # This uses the same fixed Monday anchor as the dashboard's three-day bars.
    boundary = cutoff - ((cutoff - ANCHOR).days % 3) * DAY
    bars = aggregate(daily, 3, cutoff)
    latest_three = next((bar for bar in bars if bar.end == boundary), None)
    expected = START + ((ANCHOR - START).days % 3) * DAY
    if expected == START:
        expected += 3 * DAY
    for bar in bars:
        if bar.end == expected:
            if bar.close < FLOOR:
                invalidated = invalidated or bar
            expected += 3 * DAY
    if invalidated:
        stage = '这次低点已失效'
    elif cursor < cutoff or expected <= boundary:
        stage = '行情有缺口 · 暂缓更新'
    elif recovered:
        stage = '早期承接证据增强'
    elif tested:
        stage = '已守住首次回落观察位 · 待日收收复'
    elif weakened:
        stage = '第一波反弹转弱'
    else:
        stage = '已出现反弹 · 早期承接待验证'

    def close(bar):
        return dict(at=stamp(bar.end), close=bar.close) if bar else None

    return dict(stage=stage, latest_daily=close(latest), latest_three=close(latest_three),
                next_daily=stamp(cutoff + DAY), next_three=stamp(boundary + 3 * DAY),
                levels=[
                    dict(key='test', label='回落守稳', interval='日线', price=TEST, hit=close(tested)),
                    dict(key='recover', label='随后收复', interval='日线', price=RECOVER, hit=close(recovered)),
                    dict(key='weak', label='反弹转弱', interval='日线', price=WEAK, hit=close(weakened)),
                    dict(key='floor', label='观察低点失效', interval='三日线', price=FLOOR, hit=close(invalidated)),
                ])


