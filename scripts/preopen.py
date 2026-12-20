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
from datetime import datetime, timedelta, timezone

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


def _yahoo_two(j):
    """(previous session close, latest price, time of latest price) from a Yahoo chart reply.
    Matches bars by DATE, not by price: Yahoo's bar closes carry rounding noise
    (6052.8500977 vs 6052.85), so an exact price match never works and gave +0.0% for everything."""
    res = j['chart']['result'][0]
    meta = res['meta']
    off = meta.get('gmtoffset') or 0
    bars = [(ts, c) for ts, c in zip(res.get('timestamp') or [], res['indicators']['quote'][0].get('close') or []) if c]
    last = meta.get('regularMarketPrice') or (bars[-1][1] if bars else None)
    lt = meta.get('regularMarketTime') or (bars[-1][0] if bars else None)
    if not last or not bars or not lt:
        return None
    day = lambda ts: datetime.fromtimestamp(ts + off, timezone.utc).date()
    ld = day(lt)
    earlier = [c for ts, c in bars if day(ts) < ld]          # sessions before the latest price's session
    prev = earlier[-1] if earlier else meta.get('chartPreviousClose')
    if not prev:
        return None
    return float(prev), float(last), lt


def _last_two(U, ysym, ssym):
    """(previous close, latest price, source, time) for a driver."""
    try:
        r = _yahoo_two(json.loads(U.yget(f'https://query1.finance.yahoo.com/v8/finance/chart/{ysym}?range=5d&interval=1d')))
        if r:
            return r[0], r[1], 'Yahoo', r[2]
    except Exception:
        pass
    try:
        if U.STOOQ_KEY:
            txt = U.http(f'https://stooq.com/q/d/l/?s={ssym}&i=d&apikey={U.STOOQ_KEY}', tries=1, timeout=12)
            rows = [r for r in csv.DictReader(io.StringIO(txt)) if r.get('Close')]
            if len(rows) >= 2:
                return float(rows[-2]['Close']), float(rows[-1]['Close']), 'Stooq', None
    except Exception:
        pass
    return None


def overnight(U):
    out = {}
    for k, (ys, ss, lab) in DRIVERS.items():
        r = _last_two(U, ys, ss)
        if r:
            out[k] = {'label': lab, 'chg': r[1] / r[0] - 1, 'last': r[1], 'src': r[2], 'at': r[3]}
    for t, (ys, ss, ratio) in US_LISTED.items():
        if not ratio:
            continue
        r = _last_two(U, ys, ss)
        if r:
            out['us:' + t] = {'label': f'{t} in New York', 'chg': r[1] / r[0] - 1, 'last': r[1], 'src': r[2], 'at': r[3]}
    # Safety check: real markets never ALL close exactly flat. If they do, the numbers are wrong —
    # drop them so the email says so and the estimates fall back to last close (never fake precision).
    if len(out) >= 4 and all(abs(v['chg']) < 0.0005 for v in out.values()):
        print('overnight: every driver flat — treating as bad data')
        return {}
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
        if s.get('dipExitR', True):                          # rules v4: the larger of +5% and 1R, then +10% and 2R
            r1 = limit - stop
            tp, tp2 = max(tp, limit + r1), max(tp2, limit + 2 * r1)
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


def sell_px(close, est):
    """A sell limit a little under the likely open, so it fills at the open."""
    return SW.rnd(min(close, est) * 0.99, False)


def my_orders(watch, quotes, setups, ests, news, today, s):
    """Exact Stake steps for YOUR plans and holdings (from swing_watch.json, saved by the app in the evening)."""
    orders = []
    for w in watch:
        t = w['t']
        q = quotes.get(t) or {}
        e = ests.get(t)
        close = q.get('c')
        sens = [n for n in news.get(t, []) if n['sensitive']]
        st = w.get('status') or 'plan'
        if st == 'plan':
            su = next((x for x in setups if x['t'] == t), None)
            lim = w.get('limit') or (su or {}).get('entry') or close
            if not lim:
                continue
            if w.get('type') == 'dip' or w.get('kind') == 'dip':
                lim = min(lim, close or lim)
            lim = SW.rnd(lim, False)
            qty = (su or {}).get('shares')
            o = {'t': t, 'act': 'buy', 'limit': lim, 'qty': qty, 'stop': w.get('stop'), 'target': w.get('target')}
            if w.get('planned') and (today - datetime.fromisoformat(w['planned']).date()).days > 4:
                o.update(act='expired', note='Plan is more than 2 sessions old — it has expired. Cancel any open buy order; re-plan tonight if it still qualifies.')
            elif sens:
                o.update(act='skip', note=f"Price-sensitive announcement since the close: “{sens[0]['headline'][:80]}”. Do NOT buy today; read it tonight.")
            elif e and w.get('stop') and e['est'] <= w['stop']:
                o.update(act='skip', note='Likely to open below the stop — skip it today.')
            elif e and e['lo'] > lim:
                o['note'] = f"Likely to open above your limit ({money(e['est'])}): the order probably won’t fill — that is the don’t-chase rule working. It expires tonight."
            orders.append(o)
        else:   # held
            stop, tg, tg2, ent = w.get('stop'), w.get('target'), w.get('stretch'), w.get('entry')
            est = e['est'] if e else close
            o = {'t': t, 'act': 'hold', 'stop': stop, 'target': tg}
            if not close:
                o['note'] = (f"Not in the evening scan — keep your Stake stop order at A${stop:g} in place." if stop else 'No price last night — nothing to change.')
            elif stop and close <= stop:
                o.update(act='sell-all', limit=sell_px(close, est), note=f"Closed A${close:g}, at or below your stop A${stop:g}. If your Stake stop order has not sold it: cancel it, then Limit SELL ALL at {money(sell_px(close, est))}, Good for day.")
            elif w.get('timeStop') and today.isoformat() >= w['timeStop']:
                o.update(act='sell-all', limit=sell_px(close, est), note=f"Time limit reached ({w['timeStop']}). Cancel the stop order, then Limit SELL ALL at {money(sell_px(close, est))}, Good for day.")
            elif tg2 and close >= tg2:
                o.update(act='sell-all', limit=sell_px(close, est), note=f"Reached the final take-profit A${tg2:g}. Cancel the stop order, then Limit SELL ALL (the rest) at {money(sell_px(close, est))}, Good for day.")
            elif tg and close >= tg and not w.get('half'):
                o.update(act='sell-half', limit=sell_px(close, est),
                         note=f"Reached the take-profit A${tg:g}. In Stake: 1) cancel the stop order; 2) Limit SELL HALF at {money(sell_px(close, est))}, Good for day; "
                              f"3) Stop order SELL the other half at your entry {money(ent) if ent else '(your buy price)'}, GTC 30 days."
                              + (' Then follow the RAISE STOP emails for the rest.' if w.get('kind') == 'breakout' else ''))
            elif e and stop and e['lo'] <= stop:
                o['note'] = f"Might open near your stop A${stop:g} — your stop order handles it. Nothing to do."
            else:
                o['note'] = f"Nothing to do — keep the stop order at A${stop:g}." if stop else 'Nothing to do.'
            orders.append(o)
    return orders


SETUP_ORDER = {'dip': 0, 'pullback': 1, 'breakout': 2}


def rule_buys(setups, items, watch, wfile, sw, uni, s):
    """Setups that pass every rule become YOUR buy orders (20 Dec 2026: no evening planning needed).
    Same limits as the plan form: one new trade a morning, max open per pot, one dip per sector,
    the 4% total-risk budget left after your open trades (riskLeft from the app), pauses."""
    it = {i['t']: i for i in items}
    held = [w for w in watch if (w.get('status') or 'plan') == 'held']
    planned = {w['t'] for w in watch if (w.get('status') or 'plan') == 'plan'}
    weak = (sw.get('market') or {}).get('up') is False
    n_dip = sum(1 for w in held if w.get('kind') == 'dip')
    n_sw = len(held) - n_dip
    max_dip = int(s.get('dipMaxOpenWeak', 2) if weak else s.get('dipMaxOpen', 3))
    max_sw = int(s.get('maxOpen', 2))
    sec = lambda t: (uni.get(t) or {}).get('sector')
    dip_secs = {sec(w['t']) for w in held if w.get('kind') == 'dip'} - {None}
    risk_left = wfile.get('riskLeft')
    pause = wfile.get('pause')
    buys, skipped = [], []
    cands = sorted([x for x in setups if x['t'] not in planned and x['t'] not in {w['t'] for w in held}],
                   key=lambda x: SETUP_ORDER.get(x['type'], 9))
    for su in cands:
        t, kind = su['t'], su['type']
        i = it.get(t) or {}
        pl = i.get('plan') or {}
        why = None
        if pause:
            why = f'pause in force ({pause})'
        elif kind == 'breakout' and not s.get('emailBreakouts', False):
            why = 'breakouts are off for your real trades (v5, 20 Dec 2026: no edge in the backtest); the robot still paper-trades them'
        elif any(n['sensitive'] for n in i.get('news') or []):
            why = 'price-sensitive announcement since the close'
        elif not pl.get('limit') or not pl.get('stop') or pl['limit'] <= pl['stop']:
            why = 'no usable price'
        elif 'skip' in (pl.get('note') or '') or 'no trade today' in (pl.get('note') or ''):
            why = pl['note'].rstrip('.').lower()
        elif kind == 'dip' and n_dip >= max_dip:
            why = f'already {n_dip} dip{"s" if n_dip != 1 else ""} open (max {max_dip}{" in a weak market" if weak else ""})'
        elif kind != 'dip' and n_sw >= max_sw:
            why = f'already {n_sw} swing trade{"s" if n_sw != 1 else ""} open (max {max_sw})'
        elif kind == 'dip' and s.get('dipOnePerSector', True) and sec(t) in dip_secs:
            why = 'you already hold a dip in this sector'
        elif buys:
            why = 'one new trade a morning — this one is next in line'
        if not why:
            rps = pl['limit'] - pl['stop']
            full = int(pl.get('shares') or 0)
            qty = min(full, int(risk_left // rps)) if risk_left is not None else full
            min_val = s.get('dipSizeMin', 5000) if kind == 'dip' else s.get('minTradeValue', 5000)
            if qty <= 0 or (qty < full and qty * pl['limit'] < min_val * 0.95):
                why = (f'not enough risk budget left (A${risk_left:,.0f} of the 4% limit free; this trade needs about A${min_val / pl["limit"] * rps:,.0f})'
                       if risk_left is not None else 'trade would be under the minimum size')
            else:
                buys.append({'t': t, 'act': 'buy', 'rule': True, 'type': kind, 'limit': pl['limit'], 'chase': pl.get('chase'), 'qty': qty,
                             'stop': pl['stop'], 'target': pl.get('tp'), 'target2': pl.get('tp2'), 'risk': round(qty * rps),
                             'why': su.get('why', ''), 'note': pl.get('note') or '', 'riskKnown': risk_left is not None,
                             'timeDays': s.get('dipDays', 20) if kind == 'dip' else s.get('timeStopDays', 15)})
                if kind == 'dip':
                    n_dip += 1
                    dip_secs.add(sec(t))
                else:
                    n_sw += 1
                continue
        skipped.append({'t': t, 'type': kind, 'why': why})
    return buys, skipped


def run(U, today, now):
    sw = U.load('swing.json', {}) or {}
    wfile = U.load('swing_watch.json', {}) or {}
    watch = wfile.get('trades') or []
    robot = U.load('swing_robot.json', {}) or {}
    uni = {x['t']: x for x in ((U.load('universe.json', {}) or {}).get('stocks') or [])}
    cfg = U.load('config.json', {}) or {}
    s = SW.cfg_swing(cfg)
    quotes = sw.get('quotes') or {}
    scan_day = sw.get('scanDay')
    fresh = bool(scan_day) and (today - datetime.fromisoformat(scan_day).date()).days <= 4
    setups = [x for x in (sw.get('setups') or []) if fresh]
    mine = {w['t'] for w in watch}
    held = {}
    for w in watch:
        held[w['t']] = {'t': w['t'], 'stop': w.get('stop'), 'target': w.get('target'), 'who': 'you', 'kind': w.get('kind'), 'status': w.get('status') or 'plan'}
    for p in robot.get('open') or []:
        held.setdefault(p['t'], {'t': p['t'], 'stop': p.get('stop'), 'target': p.get('target'), 'who': 'robot', 'kind': p.get('type'), 'status': 'held'})
    if not setups and not held:
        out = {'date': today.isoformat(), 'at': now.isoformat(timespec='minutes'), 'scanDay': scan_day, 'items': [], 'orders': [], 'overnight': {},
               'ideas': [], 'note': 'No setups and no saved plans or holdings — nothing to do.',
               'scanEmpty': not (sw.get('quotes') or {})}
        U.save('preopen.json', out)
        return [], out
    ov = overnight(U)
    since = datetime.fromisoformat(scan_day + 'T16:10:00+11:00') if scan_day else None
    items, ests, news_by = [], {}, {}
    tickers = [x['t'] for x in setups] + [t for t in held if t not in {x['t'] for x in setups}]
    for t in tickers:
        q = quotes.get(t) or {}
        su = next((x for x in setups if x['t'] == t), None)
        close = q.get('c') or (su or {}).get('entry')
        if not close:
            continue
        e = estimate(t, close, q.get('atr'), uni.get(t, {}), ov)
        ests[t] = e
        news = []
        try:
            for a in U.fetch_announcements(t)[:10]:
                at = datetime.fromisoformat(a['at'])
                if since and at > since:
                    news.append({'headline': a['headline'], 'sensitive': a['sensitive'], 'at': a['at']})
        except Exception:
            pass
        news_by[t] = news
        it = {'t': t, 'name': uni.get(t, {}).get('name', ''), 'close': close, **e, 'news': news, 'mine': t in mine}
        if su:
            it.update({'kind': 'buy', 'type': su['type'], 'why': su.get('why', ''), 'plan': plan_buy(su, e, s)})
            if any(n['sensitive'] for n in news):
                it['plan']['note'] = 'Price-sensitive announcement since the close — read it before buying. ' + it['plan']['note']
        if t in held and (held[t]['status'] == 'held' or held[t]['who'] == 'robot'):
            it.update({'hold': held[t], 'holdNote': plan_hold(held[t], e)})
            it.setdefault('kind', 'hold')
        items.append(it)
    orders = my_orders(watch, quotes, setups, ests, news_by, today, s)
    rbuys, rskip = rule_buys(setups, items, watch, wfile, sw, uni, s)
    orders = rbuys + orders
    out = {'date': today.isoformat(), 'at': now.isoformat(timespec='minutes'), 'scanDay': scan_day,
           'overnight': {k: {'label': v['label'], 'chg': round(v['chg'], 5), 'src': v['src']} for k, v in ov.items() if not k.startswith('us:')},
           'items': items, 'orders': orders, 'skipped': rskip, 'weak': (sw.get('market') or {}).get('up') is False,
           'riskLeft': wfile.get('riskLeft'), 'pause': wfile.get('pause')}
    U.save('preopen.json', out)
    return items, out


def email_body(out, page):
    """Phone-friendly: one short block per stock, with the exact Stake steps."""
    ov = out['overnight']
    orders = out.get('orders') or []
    acts = [o for o in orders if o['act'] in ('buy', 'sell-all', 'sell-half')]
    if not orders and not out.get('items'):
        why = ('The evening scan had no prices, so it could not look for setups — check the site tonight.' if out.get('scanEmpty')
               else 'No saved plans, no holdings and no setups from last night.')
        return '\n'.join(['**Nothing to do this morning.** Place no orders.', '', why, '',
                          'This email comes every trading morning, so a missing email means something went wrong — not that there is nothing to do.',
                          '', f'Site (evening): {page}'])
    L = [f"**{len(acts) or 'No'} order{'s' if len(acts) != 1 else ''} to place this morning.** Place them in the Stake app before you leave — "
         'limit orders wait for the 10:00 open; your limit price is the don’t-chase protection, so you don’t need to watch the open.', '']
    if ov:
        ats = [v['at'] for v in ov.values() if v.get('at')]
        when = ''
        if ats:
            from zoneinfo import ZoneInfo
            t = datetime.fromtimestamp(max(ats), ZoneInfo('Australia/Brisbane'))
            when = f" (prices as at {t.strftime('%-I:%M%p').lower()} Brisbane)"
        L.append(f'Overnight{when}: ' + ' · '.join(f"{v['label']} {move_txt(v['chg'])}" for v in ov.values()))
    else:
        L.append('Overnight data unavailable (price sources blocked) — estimates equal last close.')
    est = {i['t']: i for i in out['items']}
    n = 0
    for o in orders:
        i = est.get(o['t']) or {}
        e_txt = f" · likely open {money(i.get('est'))} ({money(i.get('lo'))}–{money(i.get('hi'))})" if i.get('est') else ''
        if o['act'] == 'buy' and o.get('rule'):
            n += 1
            kind = {'dip': 'dip', 'pullback': 'pullback (setup A)', 'breakout': 'breakout (setup B)'}.get(o['type'], o['type'])
            tp = f"half at **{money(o['target'])}**" + (f", the rest at **{money(o['target2'])}**" if o.get('target2') else ', then the rest by the plan')
            L += ['', f"### {n}. BUY {o['t']} — {kind}{e_txt}",
                  f"- Why: {o['why']}.",
                  f"- Stake: **Buy → Limit → {money(o['limit'])} → {o['qty']:,} shares → Good for day** (about A${o['qty'] * o['limit']:,.0f}). Don’t raise the limit; if it opens above {money(o['chase'])} it won’t fill — that’s fine.",
                  f"- **As soon as it has filled** (check between patients): Sell → **Stop** → **{money(o['stop'])}** → all {o['qty']:,} shares → **Good till cancelled, 30 days**. Risk if stopped: about A${o['risk']:,}.",
                  f"- Take profit: {tp}. Time limit: sell after {o['timeDays']} trading days if neither is hit.",
                  '- Tonight: record the fill in Buy & Sell (bucket ' + ('Dip' if o['type'] == 'dip' else 'Swing') + '), then press Save changes.']
            if not o.get('riskKnown'):
                L.append('- ⚠️ Sized at the full rule size: the site has not yet told the robot your open trades. Open the site tonight and press Save changes once.')
            if o.get('note'):
                L.append(f"- {o['note']}")
        elif o['act'] == 'buy':
            n += 1
            L += ['', f"### {n}. BUY {o['t']} (your plan){e_txt}",
                  f"- Stake: **Buy → Limit → A${o['limit']:g} → {(str(o['qty']) + ' shares') if o.get('qty') else 'quantity from your plan'} → Good for day**",
                  f"- Check between patients after the open (10:00 Sydney). **As soon as it has filled:** Sell → **Stop** → stop price **A${o['stop']:g}** → all the shares you bought → **Good till cancelled, 30 days**. Take profit from A${o['target']:g}." if o.get('stop') else '- As soon as it fills: place the stop order from your plan.']
            if o.get('note'):
                L.append(f"- {o['note']}")
        elif o['act'] in ('sell-all', 'sell-half'):
            n += 1
            L += ['', f"### {n}. {'SELL ALL' if o['act'] == 'sell-all' else 'SELL HALF'} {o['t']}{e_txt}", f"- {o['note']}"]
        elif o['act'] in ('skip', 'expired'):
            L += ['', f"### ⛔ {o['t']} — do not buy today{e_txt}", f"- {o['note']}"]
    holds = [o for o in orders if o['act'] == 'hold']
    if holds:
        L += ['', '**Your holdings — no action:** ' + ' · '.join(f"{o['t']} ({o.get('note', '')})" for o in holds)]
    if out.get('skipped'):
        L += ['', '**Also qualified, but not for you today:** ' + ' · '.join(f"{x['t']} ({x['why']})" for x in out['skipped'])]
    if out.get('riskLeft') is not None:
        L += ['', f"Risk budget: A${out['riskLeft']:,.0f} of your 4% limit was free before today’s orders" + (' · market weak (VAS under its 200-day average): half-size dips, max 2 open' if out.get('weak') else '') + '.']
    L += ['', 'Rules: limit orders only · never raise a buy limit · a fill means a stop order the same day, as soon as you see it (Stake can’t hold a stop and a take-profit on the same shares — split the parcel when selling half) · '
          'if this email is late, use last night’s plan prices.', '', f'Site (evening): {page}']
    return '\n'.join(L)
