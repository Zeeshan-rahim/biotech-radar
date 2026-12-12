"""Swing-trading maths for ZRPL Investing (pure functions, standard library only).

Rows are daily bars: [date, open, high, low, close, volume].
Nothing here places orders. It finds *setups* that match the written swing plan,
sizes them by risk, and says where the stop, target and time limit are.
"""
from math import floor

DEFAULTS = {
    'enabled': True,
    'capital': 50000,        # A$ set aside for swing trades (separate from the 10-stock plan)
    'riskPct': 2.0,          # % of the swing pot lost if the stop is hit (2% of A$50k = 0.2% of A$500k)
    'maxOpen': 3,            # open swing trades at once
    'maxPosPct': 40,         # biggest single swing position, % of swing capital
    'minTradeValue': 10000,  # below this CommSec brokerage eats the edge
    'atrMult': 2.0,          # stop distance in ATRs
    'rr': 2.0,               # target = entry + rr x risk
    'timeStopDays': 15,      # trading days; exit if neither stop nor target
    'minTurnover': 5000000,  # A$/day average (20 days)
    'minPrice': 1.0,
    'volMult': 1.5,          # breakout volume vs 20-day average
    'rsiLow': 40,            # pullback: RSI(14) dipped below this and turned up
    'breakoutDays': 55,
    'marketFilter': True,    # only full size when the market (benchmark) is above its 200-day average
    'maxSetupsEmail': 6,
}


def cfg_swing(cfg):
    s = dict(DEFAULTS)
    s.update((cfg or {}).get('swing') or {})
    return s


def tick(p):
    return 0.001 if p < 0.10 else (0.005 if p < 2 else 0.01)


def rnd(p, up=True):
    t = tick(p)
    n = p / t
    n = int(n) + (1 if up and n != int(n) else 0)
    return round(n * t, 3)


def sma(xs, n):
    if len(xs) < n:
        return None
    return sum(xs[-n:]) / n


def rsi_series(closes, n=14):
    """Wilder RSI; returns a list aligned to closes (None until enough data)."""
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr(rows, n=14):
    if len(rows) <= n:
        return None
    trs = []
    for i in range(1, len(rows)):
        h, l, pc = rows[i][2], rows[i][3], rows[i - 1][4]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def indicators(rows):
    """Everything the scan and the Swing tab need, from ~1 year of daily bars."""
    rows = [r for r in rows if r and r[4]]
    if len(rows) < 30:
        return None
    c = [r[4] for r in rows]
    v = [r[5] or 0 for r in rows]
    rs = rsi_series(c)
    last = rows[-1]
    prior = c[-56:-1] if len(c) > 56 else c[:-1]
    ind = {
        'd': last[0], 'c': round(c[-1], 4), 'h': last[2], 'l': last[3],
        'chg': round(c[-1] / c[-2] - 1, 4) if len(c) > 1 and c[-2] else None,
        'sma20': sma(c, 20), 'sma50': sma(c, 50), 'sma200': sma(c, 200),
        'rsi': rs[-1], 'rsiPrev': rs[-2] if len(rs) > 1 else None,
        'atr': atr(rows),
        'hiN': max(prior) if prior else None,
        'vol': v[-1], 'vol20': (sum(v[-21:-1]) / 20) if len(v) > 21 else None,
        'turn20': sum(cc * vv for cc, vv in zip(c[-20:], v[-20:])) / min(20, len(c)),
        'hi52': max(c[-252:]), 'lo52': min(c[-252:]),
    }
    if ind['sma50'] and ind['sma200']:
        ind['trend'] = 'up' if c[-1] > ind['sma200'] and ind['sma50'] > ind['sma200'] else (
            'down' if c[-1] < ind['sma200'] and ind['sma50'] < ind['sma200'] else 'mixed')
    else:
        ind['trend'] = 'n/a'
    for k in ('sma20', 'sma50', 'sma200', 'rsi', 'rsiPrev', 'atr', 'hiN', 'turn20', 'vol20'):
        if ind.get(k) is not None:
            ind[k] = round(ind[k], 4)
    return ind


def levels(entry, a, s):
    """Stop, target and risk per share for a long entry."""
    stop = rnd(entry - s['atrMult'] * a, up=False)
    risk = entry - stop
    if risk <= 0:
        return None
    target = rnd(entry + s['rr'] * risk, up=True)
    return stop, target, round(risk, 4)


def size(entry, risk, s, market_up=True):
    """Shares to buy so a stopped-out trade loses riskPct of swing capital (half when the market filter is off)."""
    budget = s['capital'] * s['riskPct'] / 100 * (1 if market_up or not s['marketFilter'] else 0.5)
    sh = floor(budget / risk) if risk > 0 else 0
    cap = floor(s['capital'] * s['maxPosPct'] / 100 / entry)
    sh = max(0, min(sh, cap))
    return sh, round(sh * entry, 2), round(sh * risk, 2)


def setups(ind, s, market_up=True):
    """Return the setups today's bar triggers. A: pullback in an uptrend. B: breakout on volume."""
    if not ind or ind.get('atr') in (None, 0):
        return []
    c = ind['c']
    if c < s['minPrice'] or (ind.get('turn20') or 0) < s['minTurnover']:
        return []
    out = []
    if (ind['trend'] == 'up' and ind.get('rsiPrev') is not None and ind['rsi'] is not None
            and ind['rsiPrev'] < s['rsiLow'] and ind['rsi'] > ind['rsiPrev'] and (ind.get('chg') or 0) > 0):
        out.append(('pullback', 'Pullback in an uptrend: price above its 200-day average, RSI dipped under '
                    f"{s['rsiLow']:g} and turned up today"))
    if (ind.get('hiN') and c > ind['hiN'] and ind.get('vol20') and ind['vol'] >= s['volMult'] * ind['vol20']
            and ind.get('sma50') and c > ind['sma50']):
        out.append(('breakout', f"Breakout: closed above its {s['breakoutDays']}-day high on "
                    f"{ind['vol'] / ind['vol20']:.1f}x normal volume"))
    res = []
    for kind, why in out:
        lv = levels(c, ind['atr'], s)
        if not lv:
            continue
        stop, target, risk = lv
        sh, val, at_risk = size(c, risk, s, market_up)
        res.append({'type': kind, 'why': why, 'entry': c, 'limit': rnd(c + 0.25 * ind['atr']), 'stop': stop,
                    'target': target, 'riskPerShare': risk, 'shares': sh, 'value': val, 'atRisk': at_risk,
                    'tooSmall': val < s['minTradeValue'], 'rsi': ind['rsi'], 'atr': ind['atr'],
                    'turn20': ind['turn20'], 'trend': ind['trend'], 'marketUp': market_up})
    return res
