"""Pure, point-in-time evidence for the BTC bottom watch."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from statistics import fmean, median

UTC = timezone.utc
DAY = timedelta(days=1)
ANCHOR = date(2015, 8, 3)


def stamp(day):
    return datetime.combine(day, datetime.min.time(), UTC).isoformat()


def daily_selloffs(bars, cutoff, market_change, excluded):
    """Find complete consecutive same-market days with a close-to-close fall of 10% or more."""
    rows = []
    for day in sorted(bars, reverse=True):
        previous_day = day - DAY
        previous = bars.get(previous_day)
        if (day >= cutoff or day == market_change or day in excluded or previous_day in excluded
                or previous is None):
            continue
        bar = bars[day]
        if bar.close <= previous.close * .9:
            rows.append(dict(day=str(day), at=stamp(bar.end), close=bar.close, previous=previous.close,
                             change=bar.close / previous.close - 1,
                             venue='Bitstamp' if day < market_change else 'Binance',
                             unit='USD' if day < market_change else 'USDT'))
    return rows


@dataclass(frozen=True)
class Bar:
    start: date
    end: date
    close: float
    high: float
    low: float
    volume: float = 0.


def aggregate(daily, size, cutoff):
    """A bucket exists only when each constituent spot day has closed."""
    groups = {}
    for day, item in sorted(daily.items()):
        if day >= cutoff:
            break
        start = day - ((day - ANCHOR).days % size) * DAY
        groups.setdefault(start, []).append(item)
    result = []
    for start, group in groups.items():
        end = start + size * DAY
        if end <= cutoff and len(group) == size:
            result.append(Bar(start, end, group[-1].close, max(x.high for x in group),
                              min(x.low for x in group), sum(x.volume for x in group)))
    return result


def weekly_valuation(weeks):
    closes, ratios, history = [], [], []
    band = '合理'
    for bar in weeks:
        if history and bar.start != history[-1]['end']:
            closes, ratios, history, band = [], [], [], '合理'
        closes.append(bar.close)
        mean = fmean(closes[-200:]) if len(closes) >= 200 else None
        ratio = bar.close / mean if mean else None
        if ratio is not None:
            ratios.append(ratio)
        rank = sum(x <= ratio for x in ratios[-208:]) / 208 if len(ratios) >= 208 else None
        if rank is not None:
            if rank <= .20 or (band == '偏低' and rank < .30):
                band = '偏低'
            elif rank >= .85 or (band == '偏高' and rank > .75):
                band = '偏高'
            else:
                band = '合理'
        history.append(dict(end=bar.end, close=bar.close, ma=mean, ratio=ratio, rank=rank,
                            band=band if rank is not None else None))
    if not history:
        return None
    return dict(history[-1], recent_low=any(row['band'] == '偏低' for row in history[-8:]))


def pivots(bars, key):
    """Strict swing extremes confirmed by the next two closed three-day bars."""
    sign = 1 if key == 'high' else -1
    values = [sign * getattr(bar, key) for bar in bars]
    return [i for i in range(2, len(bars) - 2)
            if values[i] > max(values[i-2:i] + values[i+1:i+3])]


def comparable_pair(bars, lows):
    for later in reversed(lows):
        if len(bars) - later > 21:
            break
        for earlier in reversed([i for i in lows if 2 <= later - i <= 21]):
            a, b = bars[earlier], bars[later]
            cap = max(x.high for x in bars[earlier+1:later])
            if .95 <= b.low / a.low <= 1.08 and cap >= max(a.low, b.low) * 1.03:
                return earlier, later, cap
    return None


def completed_loss(bar, losses):
    if not bar:
        return None
    days = [bar.start + i * DAY for i in range((bar.end - bar.start).days)]
    values = [losses.get(day) for day in days]
    return sum(values) if all(v is not None for v in values) else None


def structure(bars, losses):
    if len(bars) < 23:
        return None
    bars = bars[-62:]
    current = bars[-1]
    if any(a.end != b.start for a, b in zip(bars, bars[1:])):
        return None
    lows = pivots(bars, 'low')
    pair = comparable_pair(bars, lows)
    invalidated = None
    reset = 0
    while pair:
        first, second, _ = pair
        previous_floor = min(bars[first].low, bars[second].low)
        failure = next((i for i in range(second+1, len(bars)) if bars[i].close < previous_floor), None)
        if failure is None:
            break
        invalidated = dict(price=previous_floor, at=stamp(bars[failure].end))
        reset = failure
        pair = comparable_pair(bars, [i for i in lows if i >= reset])
    a = b = breakout = higher = None
    if pair:
        first, second, ceiling = pair
        a, b = bars[first], bars[second]
        floor = min(a.low, b.low)
        after = range(second + 3, len(bars))
        breakout = next((i for i in after if bars[i].close > ceiling), None)
        if breakout is not None:
            higher = next((i for i in lows if i > breakout and bars[i].low > b.low
                           and bars[i].low <= ceiling * 1.04 and bars[i].close >= ceiling), None)
        broken = any(bar.close < floor for bar in bars[second+1:])
    else:
        first_recent = max(reset, len(bars) - 10)
        known_lows = [i for i in lows if i >= first_recent]
        if known_lows:
            floor_index = known_lows[-1]
            floor = bars[floor_index].low
            failure = next((i for i in range(floor_index+1, len(bars)) if bars[i].close < floor), None)
            if failure is not None:
                invalidated = dict(price=floor, at=stamp(bars[failure].end))
                floor_index = min(range(failure, len(bars)), key=lambda i: bars[i].low)
                floor = bars[floor_index].low
            broken = False
        else:
            floor_index = min(range(first_recent, len(bars)), key=lambda i: bars[i].low)
            floor = bars[floor_index].low
            broken = False
        ceiling = bars[floor_index].high
        breakout = next((i for i in range(floor_index + 1, len(bars)) if bars[i].close > ceiling), None)
    loss1, loss2 = completed_loss(a, losses), completed_loss(b, losses)
    easing = loss2 <= .8 * loss1 if loss2 is not None and loss1 else None
    defended = bool(higher is not None and all(x.close >= ceiling for x in bars[breakout:]))
    return dict(as_of=stamp(current.end), close=current.close, floor=floor, ceiling=ceiling,
                provisional=not bool(pair), invalidated=invalidated,
                pair=bool(pair), low_first=describe_pivot(a, pair[0], bars) if a else None,
                low_second=describe_pivot(b, pair[1], bars) if b else None,
                loss_first=loss1, loss_second=loss2, loss_easing=easing,
                broke_low=broken, breakout=stamp(bars[breakout].end) if breakout is not None else None,
                retest=describe_pivot(bars[higher], higher, bars) if higher is not None else None,
                defended=defended and not broken)


def describe_pivot(bar, index, bars):
    return dict(price=bar.low, start=stamp(bar.start), end=stamp(bar.end),
                confirmed_at=stamp(bars[index+2].end))


def daily_watch(history):
    recent = sorted(history, key=lambda row: row.start)[-32:]
    if len(recent) < 32 or any(a.end != b.start for a, b in zip(recent, recent[1:])):
        return None
    current, prior = recent[-1], recent[-2]
    median_volume = median(x.volume for x in recent[-31:-1])
    volume = current.volume / median_volume if median_volume > 0 else None
    change = current.close / prior.close - 1
    floor = min(x.low for x in recent[-21:-1])
    alerts = []
    if change <= -.06:
        alerts.append('单日收跌至少 6%')
    if change >= .06:
        alerts.append('单日收涨至少 6%')
    if volume is not None and volume >= 1.8:
        alerts.append('成交量达到过去 30 日中位数 1.8 倍')
    if current.low < floor:
        alerts.append('盘中刷新前 20 日低点' if current.close >= floor else '收盘跌破前 20 日低点')
    return dict(as_of=stamp(current.end), close=current.close, change=change,
                volume_ratio=volume, prior_low=floor, alerts=alerts)


def assessment(weekly, setup, daily, stale):
    if not weekly or weekly.get('rank') is None or not setup:
        return 'unavailable', '等待有效数据', '周线估值或三日线缺口阻止状态判定。'
    if stale:
        return 'stale', '数据延迟，暂缓判断', '仍显示最后一组已确认价位，待缺失的周期收盘补齐。'
    if not weekly['recent_low']:
        return 'watch', '观察期', '最近八根完整周线没有低估值档，继续观察周线估值。'
    if setup['broke_low']:
        return 'candidate', '底部候选 · 结构承压', '完整三日线收破观察低点，当前需要重新观察低点企稳。'
    if setup['defended']:
        return 'confirmed', '价格结构已确认', '三日线收复反弹高点，随后回踩守住并确认更高低点。'
    if setup['breakout'] and setup['close'] > setup['ceiling']:
        return 'building', '筑底中 · 已收复待回踩', '完整三日线已收复反弹高点，等待后续三日线回踩确认。'
    if setup['pair'] and setup['loss_easing'] is True:
        return 'building', '筑底中 · 抛压衰减', '两次已确认低点接近，第二次三日链上实现亏损较第一次减少至少 20%。'
    if setup['pair']:
        return 'candidate', '底部候选 · 正在测试', '两次三日线低点已确认，抛压衰减或反转结构仍待核实。'
    if setup['invalidated']:
        return 'candidate', '底部候选 · 等待新结构', '前一组三日线低点已失守，当前价位以最近的完整三日线重新观察。'
    return 'candidate', '底部候选区', '周线已进入或近期曾进入低估值档，三日线仍在等待可确认的二次探底。'
