"""ZRPL pre-open plan (added 13 Dec 2026).

Runs at about 7:40 am Brisbane on ASX trading days, after Wall Street has closed and before the ASX opens.
For every setup from last evening's scan, every open plan of yours (swing_watch.json) and every robot position:
  * estimates the opening price from what happened overnight (the stock's own US listing where it has one,
    otherwise the commodity or market that drives it), with a likely range,
  * turns that into a buy limit, a "don't chase above" price, and the stop / take-profit prices,
  * flags any ASX announcement released since the close,
and emails it (GitHub issue with an @mention, like the other alerts). Saves data/preopen.json for the site.

An estimate of the open is not a forecast of where the stock goes next. Typical error is about 1-2% for
large caps; check the indicative opening price in Stake just before 10:00 Sydney time.
"""
import csv
import io
import json
import os
from datetime import datetime, timedelta

import swing as SW

# Overnight drivers. Yahoo symbol, Stooq symbol, label.
DRIVERS = {
    'spx': ('^GSPC', '^spx', 'S&P 500'),
    'aud': ('AUDUSD=X', 'audusd', 'AUD/USD'),
    'gold': ('GC=F', 'gc.f', 'Gold'),
    'copper': ('HG=F', 'hg.f', 'Copper'),
    'oil': ('CL=F', 'cl.f', 'Oil (WTI)'),
    'lithium': ('LIT', 'lit.us', 'Lithium ETF (LIT)'),
    'uranium': ('URA', 'ura.us', 'Uranium ETF (URA)'),
    'ironore': ('BHP', 'bhp.us', 'BHP in New York (iron ore proxy)'),
}
# ASX stocks with a US listing: US symbol, Stooq symbol, ASX shares per US share
US_LISTED = {
    'JHX': ('JHX', 'jhx.us', 1), 'BHP': ('BHP', 'bhp.us', 2), 'WDS': ('WDS', 'wds.us', 1),
    'RMD': ('RMD', 'rmd.us', 0.1), 'NEM': ('NEM', 'nem.us', 1), 'RIO': ('RIO', 'rio.us', None),
}
# How strongly an ASX stock usually follows its driver overnight (rough, conservative).
BETA = {'gold': 1.2, 'copper': 0.9, 'oil': 0.6, 'lithium': 0.9, 'uranium': 0.9, 'ironore': 0.9, 'spx': 0.5}


def driver_for(t, meta):
    """Which overnight move explains this stock best."""
    if t in US_LISTED and US_LISTED[t][2]:
        return 'us:' + t
    txt = ' '.join(str(meta.get(k) or '') for k in ('fn', 'name', 'industry')).lower()
    if meta.get('etf'):
        return 'spx'
    for words, d in ((('gold',), 'gold'), (('copper',), 'copper'), (('lithium', 'battery'), 'lithium'),
                     (('uranium',), 'uranium'), (('iron ore',), 'ironore'), (('oil', 'gas', 'lng', 'natgas', 'energy'), 'oil')):
        if any(w in txt for w in words):
            return d
    return 'spx'


def _last_two(U, ysym, ssym):
    """(previous close, latest price, source) for a driver."""
    try:
        j = json.loads(U.yget(f'https://query1.finance.yahoo.com/v8/finance/chart/{ysym}?range=5d&interval=1d'))
        res = j['chart']['result'][0]
        closes = [c for c in res['indicators']['quote'][0]['close'] if c]
        last = res['meta'].get('regularMarketPrice') or closes[-1]
        prev = closes[-2] if closes and abs(closes[-1] - last) < 1e-9 and len(closes) > 1 else closes[-1]
        if last and prev:
            return float(prev), float(last), 'Yahoo'
    except Exception:
        pass
    try:
        if U.STOOQ_KEY:
            txt = U.http(f'https://stooq.com/q/d/l/?s={ssym}&i=d&apikey={U.STOOQ_KEY}', tries=1, timeout=12)
            rows = [r for r in csv.DictReader(io.StringIO(txt)) if r.get('Close')]
            if len(rows) >= 2:
                return float(rows[-2]['Close']), float(rows[-1]['Close']), 'Stooq'
    except Exception:
        pass
    return None


def overnight(U):
    out = {}
    for k, (ys, ss, lab) in DRIVERS.items():
        r = _last_two(U, ys, ss)
        if r:
            out[k] = {'label': lab, 'chg': r[1] / r[0] - 1, 'last': r[1], 'src': r[2]}
    for t, (ys, ss, ratio) in US_LISTED.items():
        if not ratio:
            continue
        r = _last_two(U, ys, ss)
        if r:
            out['us:' + t] = {'label': f'{t} in New York', 'chg': r[1] / r[0] - 1, 'last': r[1], 'src': r[2]}
    return out


def estimate(t, close, atr, meta, ov):
    """Estimated opening price and a likely range. Returns dict."""
    d = driver_for(t, meta)
    src = ov.get(d) or (ov.get('spx') if d != 'spx' else None)
    used = d if ov.get(d) else ('spx' if src else None)
    move = 0.0
    why = 'no overnight data — estimate = last close'
    if src:
        if used.startswith('us:'):
            move = src['chg']
            aud = ov.get('aud')
            if aud:
                move = (1 + move) / (1 + aud['chg']) - 1   # a stronger AUD lowers the A$ value of a US price
            why = f"{src['label']} {move_txt(src['chg'])}" + (f", AUD {move_txt(aud['chg'])}" if aud else '')
        else:
            move = BETA.get(used, 0.5) * src['chg']
            why = f"{src['label']} {move_txt(src['chg'])} × {BETA.get(used, 0.5)}"
    move = max(-0.12, min(0.12, move))
    est = close * (1 + move)
    band = max(0.005, (0.45 * atr / close) if atr and close else 0.015)
    if not src:
        band = max(band, 0.015)
    return {'est': SW.rnd(est), 'lo': SW.rnd(est * (1 - band)), 'hi': SW.rnd(est * (1 + band)), 'move': move,
            'driver': used, 'basis': why}


def move_txt(x):
    return f"{'+' if x >= 0 else '−'}{abs(x) * 100:.1f}%"


def plan_buy(su, e, s):
    """Buy guidance for a setup given the estimated open."""
    c = su['entry']
    if su['type'] == 'dip':
        limit = min(c, e['est'] * 1.005)                     # never above last night's close
        chase = c * (1 + s.get('chaseDipPct', 2) / 100)      # opening 2%+ above the close = the bounce already happened
        stop = limit * (su['stop'] / c if su.get('stop') else 1 - s['dipStopPct'] / 100)   # same % as the setup (2.75 x daily move)
        tp = limit * (1 + (su.get('tp1Pct') or s['dipTakePct']) / 100)
        tp2 = limit * (1 + (su.get('tp2Pct') or s['dipStretchPct']) / 100)
    else:
        limit = min(su.get('limit') or c, max(e['est'], c))  # pullback/breakout: up to the planned limit
        chase = su.get('limit') or c
        stop, tp, tp2 = su['stop'], su['target'], None
    lim = SW.rnd(limit, False)
    note = ''
    if e['lo'] > chase:
        note = 'Expected to open above the don’t-chase price: probably no trade today.'
    elif e['est'] < stop:
        note = 'Expected to open below the stop: skip.'
    elif e['est'] < c * 0.98:
        note = 'Expected to open lower: check for news before buying.'
    return {'limit': lim, 'chase': SW.rnd(chase, False), 'stop': SW.rnd(stop, False), 'tp': SW.rnd(tp), 'tp2': SW.rnd(tp2) if tp2 else None,
            'shares': int((su.get('shares') or 0) * c // lim) if lim else 0, 'note': note}


def plan_hold(p, e):
    """Sell guidance for an open position."""
    stop, tg = p.get('stop'), p.get('target')
    if stop and e['est'] <= stop:
        return f"Likely to open at or below your stop {money(stop)}: the stop order should sell at the open (gap risk)."
    if tg and e['est'] >= tg:
        return f"Likely to open at or above your take-profit {money(tg)}: sell limit at {money(tg)} at the open."
    if stop and e['lo'] <= stop:
        return f"Range touches your stop {money(stop)} — keep the stop order in."
    if tg and e['hi'] >= tg:
        return f"Range reaches your take-profit {money(tg)} — have a sell limit at {money(tg)} ready."
    return 'Hold — no order change.'


def money(x):
    return '–' if x is None else (f'A${x:,.3f}' if x < 2 else f'A${x:,.2f}')


def run(U, today, now):
    sw = U.load('swing.json', {}) or {}
    watch = (U.load('swing_watch.json', {}) or {}).get('trades') or []
    robot = U.load('swing_robot.json', {}) or {}
    uni = {x['t']: x for x in ((U.load('universe.json', {}) or {}).get('stocks') or [])}
    cfg = U.load('config.json', {}) or {}
    s = SW.cfg_swing(cfg)
    quotes = sw.get('quotes') or {}
    scan_day = sw.get('scanDay')
    fresh = bool(scan_day) and (today - datetime.fromisoformat(scan_day).date()).days <= 4
    setups = [x for x in (sw.get('setups') or []) if fresh]
    held = {}
    for w in watch:
        held[w['t']] = {'t': w['t'], 'stop': w.get('stop'), 'target': w.get('target'), 'who': 'you', 'kind': w.get('kind')}
    for p in robot.get('open') or []:
        held.setdefault(p['t'], {'t': p['t'], 'stop': p.get('stop'), 'target': p.get('target'), 'who': 'robot', 'kind': p.get('type')})
    if not setups and not held:
        U.save('preopen.json', {'date': today.isoformat(), 'at': now.isoformat(timespec='minutes'), 'items': [], 'overnight': {},
                                'note': 'No setups and no open positions — nothing to plan.'})
        return [], None
    ov = overnight(U)
    since = None
    if scan_day:
        since = datetime.fromisoformat(scan_day + 'T16:10:00+11:00')
    items = []
    tickers = [x['t'] for x in setups] + [t for t in held if t not in {x['t'] for x in setups}]
    for t in tickers:
        q = quotes.get(t) or {}
        su = next((x for x in setups if x['t'] == t), None)
        close = (su or {}).get('entry') or q.get('c')
        if not close:
            continue
        e = estimate(t, close, q.get('atr'), uni.get(t, {}), ov)
        news = []
        try:
            for a in U.fetch_announcements(t)[:10]:
                at = datetime.fromisoformat(a['at'])
                if since and at > since:
                    news.append({'headline': a['headline'], 'sensitive': a['sensitive'], 'at': a['at']})
        except Exception:
            pass
        it = {'t': t, 'name': uni.get(t, {}).get('name', ''), 'close': close, **e, 'news': news}
        if su:
            it.update({'kind': 'buy', 'type': su['type'], 'why': su.get('why', ''), 'plan': plan_buy(su, e, s)})
            if any(n['sensitive'] for n in news):
                it['plan']['note'] = 'Price-sensitive announcement since the close — read it before buying. ' + it['plan']['note']
        if t in held:
            it.update({'hold': held[t], 'holdNote': plan_hold(held[t], e)})
            it.setdefault('kind', 'hold')
        items.append(it)
    out = {'date': today.isoformat(), 'at': now.isoformat(timespec='minutes'), 'scanDay': scan_day,
           'overnight': {k: {'label': v['label'], 'chg': round(v['chg'], 5), 'src': v['src']} for k, v in ov.items() if not k.startswith('us:')},
           'items': items}
    U.save('preopen.json', out)
    return items, out


def email_body(out, page):
    ov = out['overnight']
    L = [f"Estimated from overnight moves at {out['at'][11:16]} (Sydney). An estimate of the **open**, not a forecast of the trade — "
         'check the indicative opening price in Stake (or the ASX website) just before 10:00 Sydney time.', '']
    if ov:
        L.append('**Overnight:** ' + ' · '.join(f"{v['label']} {move_txt(v['chg'])}" for v in ov.values()))
    else:
        L.append('**Overnight data unavailable** (price sources blocked) — estimates equal last close.')
    buys = [i for i in out['items'] if i.get('plan')]
    holds = [i for i in out['items'] if i.get('hold')]
    if buys:
        L += ['', '### Buy plan (limit orders only)', '',
              '| Stock | Setup | Close | Est. open (range) | Buy limit | Don’t chase above | Stop | Take profit | Note |',
              '|---|---|---|---|---|---|---|---|---|']
        for i in buys:
            p = i['plan']
            tp = money(p['tp']) + (f" → {money(p['tp2'])}" if p.get('tp2') else '')
            news = (' ⚠️ ' + '; '.join(n['headline'][:60] for n in i['news'][:2])) if i['news'] else ''
            L.append(f"| **{i['t']}** | {i['type']} | {money(i['close'])} | {money(i['est'])} ({money(i['lo'])}–{money(i['hi'])}) — {i['basis']} | "
                     f"**{money(p['limit'])}** | {money(p['chase'])} | {money(p['stop'])} | {tp} | {p['note']}{news} |")
    if holds:
        L += ['', '### Open positions — sell check', '', '| Stock | Whose | Est. open (range) | Stop | Take profit | What to do |', '|---|---|---|---|---|---|']
        for i in holds:
            h = i['hold']
            news = (' ⚠️ ' + '; '.join(n['headline'][:60] for n in i['news'][:2])) if i['news'] else ''
            L.append(f"| **{i['t']}** | {h['who']} | {money(i['est'])} ({money(i['lo'])}–{money(i['hi'])}) — {i['basis']} | {money(h.get('stop'))} | "
                     f"{money(h.get('target'))} | {i['holdNote']}{news} |")
    L += ['', 'Rules: buy only with a limit order at or below the buy limit; if the indicative open is above “don’t chase”, skip. '
          'Put the stop in as a Stake stop order the same day. Robot positions are listed so you can compare — they need no action.',
          '', f'Open the site: {page}']
    return '\n'.join(L)
