"""Swing-trading maths for ZRPL Investing (pure functions, standard library only).

Rows are daily bars: [date, open, high, low, close, volume].
Nothing here places orders. It finds *setups* that match the written swing plan,
sizes them by risk, and says where the stop, target and time limit are.
"""
from math import floor

DEFAULTS = {
    'enabled': True,
    'capital': 20000,        # A$ swing pot (40% of ZRPL capital) for setups A and B
    'riskPct': 2.5,          # % of the swing pot lost if the stop is hit (2.5% of A$20k = A$500)
    'maxOpen': 2,            # open A/B swing trades at once
    'maxPosPct': 40,         # biggest single swing position, % of swing capital
    'minTradeValue': 5000,  # below this CommSec brokerage eats the edge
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
    # Setup C - short-term dip buying (user's rules, 12 Dec 2026): ASX 100 shares or broad ETFs only
    'dipEnabled': True,
    'dipFallPct': 8,         # fell at least this % over the last 5 trading days
    # Rules v3 (13 Dec 2026, after the critique): stop and size follow each stock's normal daily move
    'dipRisk': 800,          # A$ lost if the stop is hit (= the old A$10k x 8%)
    'dipWeakMult': 0.5,      # half the risk when the market (VAS) is below its 200-day average
    'dipAtrMult': 2.75,      # stop = entry - 2.75 x ATR(14) ...
    'dipStopMin': 5,         # ... but at least 5% ...
    'dipStopMax': 12,        # ... and at most 12% below entry
    'dipStopPct': 8,         # used only while a stock has under 15 days of price history
    'dipSizeMin': 5000,      # A$ per trade, smallest
    'dipSize': 20000,        # A$ per trade, largest (rule: A$10-20k; low-movement stocks get the larger size)
    'dipSizeWeak': 10000,    # largest A$ per trade when the market is weak
    'dipTakePct': 5,         # take-profit zone starts here...
    'dipStretchPct': 10,     # ...and everything is sold by here
    'dipDays': 20,           # trading days (about 4 weeks), then exit - rebounds mostly happen within 1-4 weeks
    'dipRulesV': 4,          # 3 = critique rules, 4 = tighter rules (13 Dec 2026)
    'dipTrend': True,        # only buy dips above the 200-day average, unless the whole market fell
    'dipMarketFallPct': 5,   # "whole market fell" = VAS down this % or more in 5 days
    'dipNewLowPct': 1,       # skip stocks within 1% of their 52-week low (falling knives), unless the whole market fell
    'dipOnePerSector': True,
    'universe': 'asx100',    # swing and dip trades: ASX 100 shares (+ Australian-share ETFs for dips)
    'trailAtrMult': 3,       # breakout: after half is sold at 2R, the rest trails 3 x ATR below the highest close
    # Rules v4 (13 Dec 2026, second critique): tighter
    'dipConfirm': True,      # buy only on the first UP close within 3 days after the 8% fall, not while it is still falling
    'dipBounceMaxPct': 4,    # ...and only if that close is no more than 4% above the lowest close (it has not run away)
    'dipExitR': True,        # take half at the larger of +5% and 1R (the stop distance), the rest at the larger of +10% and 2R
    'dipMaxOpenWeak': 2,     # market below its 200-day average: at most 2 dips open
    'breakoutWeak': False,   # market below its 200-day average: no breakouts (they fail more often)
    'heatPct': 4,            # all open trades together may lose at most 4% of ZRPL capital if every stop is hit
    'ddPausePct': 10,        # trading equity 10% below its peak: no new trades for 20 trading days
    'ddPauseDays': 20,
    'newsDays': 7,           # dips: skip if a price-sensitive announcement came out in the last 7 days
    'chaseDipPct': 2,        # next morning: skip a dip that opens more than 2% above the signal close
    'feeFlat': 3,            # Stake AUS: A$3 per trade up to A$30,000 ...
    'feePctOver': 0.01,      # ... 0.01% above A$30,000
    'dipPot': 30000,         # A$ dip pot (60% of ZRPL capital)
    'dipMaxOpen': 3,
    'dipNewsDayPct': 6,      # a single-day drop this big inside the 5 days = check for company news
}


def cfg_swing(cfg):
    s = dict(DEFAULTS)
    saved = (cfg or {}).get('swing') or {}
    s.update(saved)
    if saved.get('dipRulesV', 1) < 3:   # config saved before the v3 rules: move to them
        for k in ('dipDays', 'dipSize', 'dipSizeWeak'):
            s[k] = DEFAULTS[k]
    s['dipRulesV'] = max(int(saved.get('dipRulesV', 1) or 1), DEFAULTS['dipRulesV'])
    return s


def fee(value, s=None):
    """Stake AUS brokerage for one trade."""
    s = s or DEFAULTS
    return s['feeFlat'] if value <= 30000 else value * s['feePctOver'] / 100


def in_universe(meta, s):
    m = meta or {}
    return s.get('universe', 'asx100') != 'asx100' or bool(m.get('idx100'))


def dip_stop_pct(ind, s):
    """Stop distance as a fraction: 2.75 x ATR, kept between 5% and 12%; fixed 8% while history is short."""
    if ind.get('atr') and ind.get('c') and (ind.get('bars') or 99) >= 15:
        return min(s['dipStopMax'], max(s['dipStopMin'], s['dipAtrMult'] * ind['atr'] / ind['c'] * 100)) / 100
    return s['dipStopPct'] / 100


def dip_check(ind, s, meta=None):
    """Why a stock that fell 8%+ is or is not a dip buy. Returns (ok, reason)."""
    meta = meta or {}
    mkt5 = meta.get('mkt5')
    market_fell = mkt5 is not None and mkt5 <= -s['dipMarketFallPct'] / 100
    if s.get('dipTrend', True) and ind.get('sma200') and ind['c'] < ind['sma200'] and not market_fell:
        return False, 'below its 200-day average (a downtrend) and the market did not fall'
    low = min(ind['c'], ind.get('low4') or ind['c'])
    if (ind.get('bars') or 0) >= 120 and ind.get('lo52') and low <= ind['lo52'] * (1 + s['dipNewLowPct'] / 100) and not market_fell:
        return False, 'at a new 52-week low (falling knife)'
    return True, ('whole market fell' if market_fell else ('trend unknown (short history)' if not ind.get('sma200') else 'in an uptrend'))


US_WORDS = ('international', 'global', 's&p 500', 'nasdaq', 'u.s.', ' us ', 'world', 'msci')


def us_fund(meta):
    """Funds holding US shares are never a dip buy (rule 13 Dec 2026)."""
    m = meta or {}
    if m.get('usExposure'):
        return True
    return bool(m.get('etf')) and any(w in ' ' + (m.get('name') or '').lower() + ' ' for w in US_WORDS)


def tick(p):
    return 0.001 if p < 0.10 else (0.005 if p < 2 else 0.01)


def rnd(p, up=True):
    t = tick(p)
    n = round(p / t, 6)          # 19.9 / 0.01 = 1989.9999... without this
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
    if len(rows) < 7:   # 6 closes give the 5-day change the dip rule needs; longer measures stay empty until there is enough history
        return None
    c = [r[4] for r in rows]
    v = [r[5] or 0 for r in rows]
    rs = rsi_series(c)
    last = rows[-1]
    prior = c[-56:-1] if len(c) > 56 else None   # no breakout signal from a short history
    ind = {
        'd': last[0], 'c': round(c[-1], 4), 'h': last[2], 'l': last[3],
        'chg': round(c[-1] / c[-2] - 1, 4) if len(c) > 1 and c[-2] else None,
        'sma20': sma(c, 20), 'sma50': sma(c, 50), 'sma200': sma(c, 200),
        'rsi': rs[-1], 'rsiPrev': rs[-2] if len(rs) > 1 else None,
        'atr': atr(rows),
        'hiN': max(prior) if prior else None, 'bars': len(c), 'o': rows[-1][1] if rows[-1][1] != rows[-1][4] else None,
        'vol': v[-1], 'vol20': (sum(v[-21:-1]) / 20) if len(v) > 21 else None,
        'turn20': sum(cc * vv for cc, vv in zip(c[-20:], v[-20:])) / min(20, len(c)),
        'hi52': max(c[-252:]), 'lo52': min(c[-252:]),
        'chg5': round(c[-1] / c[-6] - 1, 4) if len(c) > 6 and c[-6] else None,
        'worstDay5': round(min(c[i] / c[i - 1] - 1 for i in range(len(c) - 5, len(c))), 4) if len(c) > 6 else None,
        # dip confirmation (rules v4): biggest 5-day fall seen on any of the last 4 closes, and the lowest close since
        'chg5Min4': round(min(c[i] / c[i - 5] - 1 for i in range(len(c) - 4, len(c)) if c[i - 5]), 4) if len(c) > 9 else None,
        'low4': round(min(c[-4:]), 4),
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


def dip_setup(ind, s, market_up=True, meta=None):
    """Setup C: dip buy (rules v3). ASX 100 shares or Australian-share ETFs that fell >= dipFallPct in 5 days,
    above their 200-day average and not at a 52-week low (unless the whole market fell). Stop = 2.75 x ATR (5-12%),
    size so a stop-out loses about dipRisk, take profit +5-10%, out after dipDays. Never add to a falling position."""
    meta = meta or {}
    if not s.get('dipEnabled', True) or not (meta.get('idx100') or meta.get('etf')) or us_fund(meta):
        return None
    if not ind or ind.get('chg5') is None:
        return None
    fell = min(ind['chg5'], ind.get('chg5Min4') if ind.get('chg5Min4') is not None else ind['chg5'])
    if fell > -s['dipFallPct'] / 100:
        return None
    if s.get('dipConfirm', True):
        if ind['chg5'] <= -s['dipFallPct'] / 100 and (ind.get('chg') or 0) <= 0:
            return None                                  # still falling: armed, wait for an up close
        if (ind.get('chg') or 0) <= 0:
            return None
        if ind['c'] > (ind.get('low4') or ind['c']) * (1 + s['dipBounceMaxPct'] / 100):
            return None                                  # bounced too far already
    if not meta.get('etf') and (ind.get('turn20') or 0) < s['minTurnover']:
        return None
    ok, reason = dip_check(ind, s, meta)
    if not ok:
        return None
    c = rnd(ind['c'], up=False)
    sp = dip_stop_pct(ind, s)
    stop = rnd(c * (1 - sp), up=False)
    tp1, tp2 = s['dipTakePct'] / 100, s['dipStretchPct'] / 100
    if s.get('dipExitR', True):
        tp1, tp2 = max(tp1, sp), max(tp2, 2 * sp)
    target = rnd(c * (1 + tp1))
    stretch = rnd(c * (1 + tp2))
    risk = s['dipRisk'] * (1 if market_up else s['dipWeakMult'])
    value = min(s['dipSize'] if market_up else s['dipSizeWeak'], max(s['dipSizeMin'], risk / max(c - stop, 1e-9) * c))
    sh = floor(value / c)
    news = (ind.get('worstDay5') or 0) <= -s['dipNewsDayPct'] / 100
    return {'type': 'dip', 'why': f"Dip: fell {abs(fell) * 100:.1f}% in 5 trading days, turned up today, {reason}; stop {sp * 100:.1f}% (2.75x its daily move)"
            + (' (one day fell ' + f"{abs(ind['worstDay5']) * 100:.1f}% - check for company news first)" if news else ''),
            'stopPct': round(sp * 100, 2), 'tp1Pct': round(tp1 * 100, 2), 'tp2Pct': round(tp2 * 100, 2), 'fell': fell, 'sector': meta.get('sector'),
            'entry': c, 'limit': c, 'stop': stop, 'target': target, 'stretch': stretch, 'riskPerShare': round(c - stop, 4),
            'shares': sh, 'value': round(sh * c, 2), 'atRisk': round(sh * (c - stop), 2), 'tooSmall': False,
            'rsi': ind.get('rsi'), 'atr': ind.get('atr'), 'turn20': ind.get('turn20'), 'trend': ind.get('trend'),
            'marketUp': market_up, 'chg5': fell, 'newsCheck': news, 'days': s['dipDays']}


def dip_armed(ind, s, meta=None):
    """True when a stock qualifies on the fall but has not turned up yet (watch list for the site)."""
    if not ind or ind.get('chg5') is None or not (meta or {}).get('idx100') and not (meta or {}).get('etf'):
        return False
    return ind['chg5'] <= -s['dipFallPct'] / 100 and (ind.get('chg') or 0) <= 0


def setups(ind, s, market_up=True, meta=None):
    """Return the setups today's bar triggers. A: pullback in an uptrend. B: breakout on volume. C: short-term dip (ASX 100 / ETFs)."""
    if not ind:
        return []
    res = []
    d = dip_setup(ind, s, market_up, meta)
    if d:
        res.append(d)
    if ind.get('atr') in (None, 0):
        return res
    c = ind['c']
    if c < s['minPrice'] or (ind.get('turn20') or 0) < s['minTurnover'] or (meta or {}).get('etf') or not in_universe(meta, s):
        return res
    out = []
    if (ind['trend'] == 'up' and ind.get('rsiPrev') is not None and ind['rsi'] is not None
            and ind['rsiPrev'] < s['rsiLow'] and ind['rsi'] > ind['rsiPrev'] and (ind.get('chg') or 0) > 0):
        out.append(('pullback', 'Pullback in an uptrend: price above its 200-day average, RSI dipped under '
                    f"{s['rsiLow']:g} and turned up today"))
    if ((market_up or s.get('breakoutWeak', False)) and ind.get('hiN') and c > ind['hiN'] and ind.get('vol20') and ind['vol'] >= s['volMult'] * ind['vol20']
            and ind.get('sma50') and c > ind['sma50']):
        out.append(('breakout', f"Breakout: closed above its {s['breakoutDays']}-day high on "
                    f"{ind['vol'] / ind['vol20']:.1f}x normal volume"))
    for kind, why in out:
        lv = levels(c, ind['atr'], s)
        if not lv:
            continue
        stop, target, risk = lv
        sh, val, at_risk = size(c, risk, s, market_up)
        res.append({'type': kind, 'why': why, 'entry': c, 'limit': rnd(c + 0.25 * ind['atr']), 'stop': stop,
                    'target': target, 'riskPerShare': risk, 'shares': sh, 'value': val, 'atRisk': at_risk,
                    'tooSmall': val < s['minTradeValue'], 'rsi': ind['rsi'], 'atr': ind['atr'],
                    'turn20': ind['turn20'], 'trend': ind['trend'], 'marketUp': market_up, 'sector': (meta or {}).get('sector'),
                    'trail': kind == 'breakout'})
    return res
