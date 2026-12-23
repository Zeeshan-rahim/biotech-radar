#!/usr/bin/env python3
"""PSX robot: closing prices and new filings for the Pakistan companies in data/psx_companies.json.

Runs on GitHub Actions after the Karachi close (update.yml, "--psx" run) and inside each normal run.
GitHub's servers call dps.psx.com.pk directly, so the browser CORS problem of the old PSX radar does not apply.

Writes (public, company facts only, never holdings):
  data/psx_prices.json   {updated, source, prices: {T: {history: [[date, close, volume]], last, lastDate, source}}, errors}
  data/psx_filings.json  {updated, filings: {T: [{id, date, title, url}]}}
and returns plain-text alert lines for the daily PSX note (big moves, new filings, catalysts due).

Only the standard library.
"""
import json, os, re, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
DATA = os.path.join(ROOT, 'data')
BASE = 'https://dps.psx.com.pk'
UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36'
PKT = timezone(timedelta(hours=5))
MOVE_ALERT = 0.05          # a daily move of 5% or more goes in the note
SANITY_UP, SANITY_DOWN = 1.5, -0.6   # same filter as the old PSX radar: bigger jumps are held back for a manual check
BACKFILL_PER_RUN = 8      # companies per run whose past year is read from the PSX "Historical data" page
BACKFILL_MONTHS = 13      # months read for each (enough for the 200-day average)
MIN_HISTORY = 210         # a company with fewer daily closes than this gets backfilled
MONTHS = {m: i + 1 for i, m in enumerate(['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'])}


def log(*a):
    print(*a, flush=True)


def load(name, default):
    try:
        with open(os.path.join(DATA, name), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def save(name, obj):
    with open(os.path.join(DATA, name), 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))


def get(url, tries=2, timeout=20, xhr=False, data=None):
    h = {'User-Agent': UA, 'Accept': 'application/json, text/html, */*', 'Referer': BASE + '/'}
    if xhr:
        h['X-Requested-With'] = 'XMLHttpRequest'
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode()
        h['Content-Type'] = 'application/x-www-form-urlencoded; charset=UTF-8'
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=h), timeout=timeout) as r:
                return r.read().decode('utf-8', 'replace')
        except Exception as e:
            last = e
            time.sleep(1.5 * (i + 1))
    raise last


def pkt_date(ts):
    return datetime.fromtimestamp(int(ts), PKT).date().isoformat()


def parse_eod(txt):
    """/timeseries/eod/<T> answers {"status":1,"data":[[unix_ts, close, volume, open], ...]} (newest first, sometimes)."""
    j = json.loads(txt)
    rows = j.get('data') if isinstance(j, dict) else None
    if not isinstance(rows, list):
        raise ValueError('unexpected reply')
    out = {}
    for x in rows:
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        try:
            ts, c = float(x[0]), float(x[1])
        except (TypeError, ValueError):
            continue
        if ts <= 0 or c <= 0:
            continue
        vol = None
        if len(x) > 2:
            try:
                vol = int(float(x[2])) if x[2] not in (None, '') else None
            except (TypeError, ValueError):
                vol = None
        out[pkt_date(ts)] = [round(c, 4), vol]
    if not out:
        raise ValueError('no rows')
    return [[d, v[0], v[1]] for d, v in sorted(out.items())]


def _pdate(s):
    """'Dec 19, 2026' or '19 Dec 2026' or '2026-12-19' -> ISO date."""
    s = (s or '').strip().replace(',', ' ')
    m = re.match(r'(\d{4})-(\d\d)-(\d\d)', s)
    if m:
        return m.group(0)
    m = re.match(r'([A-Za-z]{3})[a-z]*\s+(\d{1,2})\s+(\d{4})', s)
    if m and m.group(1).lower() in MONTHS:
        return f'{int(m.group(3)):04d}-{MONTHS[m.group(1).lower()]:02d}-{int(m.group(2)):02d}'
    m = re.match(r'(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})', s)
    if m and m.group(2).lower() in MONTHS:
        return f'{int(m.group(3)):04d}-{MONTHS[m.group(2).lower()]:02d}-{int(m.group(1)):02d}'
    return None


def _text(html):
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', html or ''))


def parse_company(html):
    """The /company/<T> page: last price (class quote__close), its 'As of' date, and the filings table."""
    price = None
    m = re.search(r'class="[^"]*quote__close[^"]*"[^>]*>(.*?)</', html or '', re.S)
    if m:
        n = re.search(r'([\d,]+(?:\.\d+)?)', _text(m.group(1)).replace('Rs.', '').replace('Rs', ''))
        if n:
            price = float(n.group(1).replace(',', ''))
    body = _text(html)
    if not price:
        n = re.search(r'Rs\.?\s?([\d,]+\.\d+)', body)
        if n:
            price = float(n.group(1).replace(',', ''))
    dm = re.search(r'As of\s+(?:[A-Za-z]{3},\s*)?([A-Za-z]{3}\s+\d{1,2},\s*\d{4})', body)
    filings, seen = [], set()
    for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', html or '', re.S | re.I):
        a = re.search(r'href="([^"]*/download/document/(\d+)\.pdf)"', tr)
        tds = re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S | re.I)
        if not a or len(tds) < 2 or a.group(2) in seen:
            continue
        d = _pdate(_text(tds[0]))
        if not d:
            continue
        seen.add(a.group(2))
        url = a.group(1) if a.group(1).startswith('http') else BASE + a.group(1)
        filings.append({'id': a.group(2), 'date': d, 'title': _text(tds[1]).strip()[:160], 'url': url})
    pe = re.search(r'P/?E Ratio\s*\(TTM\)\s*\**\s*([\d,]+\.?\d*)', body, re.I)
    pe = float(pe.group(1).replace(',', '')) if pe else None
    return {'price': price if price and price > 0 else None, 'date': _pdate(dm.group(1)) if dm else None, 'filings': filings,
            'pe': pe if pe and 0 < pe < 500 else None}


def _num(x):
    x = _text(x).replace(',', '').strip()
    try:
        return float(x)
    except ValueError:
        return None


def parse_hist(html):
    """The PSX "Historical data" page (POST /historical with month, year, symbol): one table row per trading day,
    DATE | OPEN | HIGH | LOW | CLOSE | VOLUME. Returns [[date, close, volume, open, high, low]] oldest first."""
    out = {}
    for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', html or '', re.S | re.I):
        tds = re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S | re.I)
        if len(tds) < 5:
            continue
        d = _pdate(_text(tds[0]))
        if not d:
            continue
        o, hi, lo, c = (_num(x) for x in tds[1:5])
        v = _num(tds[5]) if len(tds) > 5 else None
        if not c or c <= 0:
            continue
        out[d] = [round(c, 4), int(v) if v else None, o, hi, lo]
    return [[d] + v for d, v in sorted(out.items())]


def backfill(t, today, fetch, months=BACKFILL_MONTHS, pause=0.4):
    """Read the past year of daily closes for one company, month by month. Stops at the first refusal."""
    rows, y, m = [], today.year, today.month
    for _ in range(months):
        got = parse_hist(fetch(f'{BASE}/historical', data={'month': m, 'year': y, 'symbol': t}, xhr=True))
        rows += got
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        if pause:
            time.sleep(pause)
    return sorted({r[0]: r for r in rows}.values())


def merge(old, hist):
    by = {h[0]: [h[1], h[2] if len(h) > 2 else None] for h in (old or {}).get('history', [])}
    for h in hist:
        prev = by.get(h[0])
        by[h[0]] = [h[1], h[2] if len(h) > 2 and h[2] else (prev[1] if prev else None)]
    m = sorted(by.items())[-800:]
    return [[d, v[0], v[1]] for d, v in m]


def sane(prev, new):
    if not prev or not new:
        return True
    ch = new / prev - 1
    return SANITY_DOWN <= ch <= SANITY_UP


def run(today=None, fetch=None, pause=0.4):
    fetch = fetch or get
    today = today or datetime.now(PKT).date()
    psx = load('psx_companies.json', {'companies': [], 'catalysts': []})
    tickers = sorted({c['ticker'].upper() for c in psx.get('companies', []) if c.get('ticker')} | {str(x).upper() for x in psx.get('extra', []) if x})
    prices = load('psx_prices.json', {}).get('prices', {})
    fil = load('psx_filings.json', {}).get('filings', {})
    first = not fil
    errors, alerts, held_back = [], [], []
    got, dead, eod_off, eod_fails = 0, 0, False, 0
    for t in tickers:
        if dead >= 5 and not got:
            errors.append(f'PSX not reachable from the robot today: stopped after 5 companies ({", ".join(tickers[:5])}).')
            break
        hist, src, page = None, '', None
        if not eod_off:
            try:
                hist = parse_eod(fetch(f'{BASE}/timeseries/eod/{t}', xhr=True))
                src = 'PSX data portal (daily closes)'
                eod_fails = 0
            except Exception as e:
                eod_fails += 1
                if eod_fails >= 3 and not got:
                    eod_off = True
                    errors.append(f'Daily-close feed refused ({str(e)[:60]}); used each company page\'s last price instead (history builds up each run).')
        try:
            page = parse_company(fetch(f'{BASE}/company/{t}'))
        except Exception as e:
            errors.append(f'{t}: company page not available ({str(e)[:60]})')
        dead = dead + 1 if not hist and not page else 0
        if not hist and page and page['price']:
            hist = [[page['date'] or today.isoformat(), page['price'], None]]
            src = 'PSX company page (last price; history builds up each run)'
        if hist:
            old = prices.get(t) or {}
            prev = old.get('last')
            if not sane(prev, hist[-1][1]):
                held_back.append(f'{t} {prev} → {hist[-1][1]}')
            else:
                h = merge(old, hist)
                prices[t] = {'history': h, 'last': h[-1][1], 'lastDate': h[-1][0], 'source': src}
                for k in ('bfTried', 'pe'):
                    if old.get(k):
                        prices[t][k] = old[k]
                if page and page.get('pe'):
                    prices[t]['pe'], prices[t]['peDate'] = page['pe'], page['date'] or today.isoformat()
                got += 1
                if len(h) >= 2 and h[-1][0] >= (today - timedelta(days=4)).isoformat():
                    ch = h[-1][1] / h[-2][1] - 1
                    if abs(ch) >= MOVE_ALERT:
                        alerts.append({'level': 'info', 'key': f'psxmove:{t}:{h[-1][0]}',
                                       'text': f'PSX {t} {"up" if ch > 0 else "down"} {abs(ch)*100:.1f}% to Rs {h[-1][1]:,.2f} ({h[-1][0]}).'})
        if page and page['filings']:
            known = {f['id'] for f in fil.get(t, [])}
            fresh = [f for f in page['filings'] if f['id'] not in known]
            fil[t] = sorted(fil.get(t, []) + fresh, key=lambda f: f['date'], reverse=True)[:40]
            if not first:
                for f in fresh:
                    if f['date'] >= (today - timedelta(days=10)).isoformat():
                        alerts.append({'level': 'action', 'key': f'psxfil:{f["id"]}',
                                       'text': f'PSX {t} new filing {f["date"]}: {f["title"]} [PDF]({f["url"]})'})
        time.sleep(pause)
    # catalysts due in the next 3 days, and ones that just passed
    soon = (today + timedelta(days=3)).isoformat()
    for c in psx.get('catalysts', []):
        d = c.get('date') or ''
        if c.get('done') or not d:
            continue
        if today.isoformat() <= d <= soon:
            alerts.append({'level': 'action' if c.get('big') else 'info', 'key': f'psxcat:{c.get("t")}:{d}:{c.get("title","")[:30]}',
                           'text': f'PSX {c.get("t")} due {c.get("when") or d}: {c.get("title")}'})
    # past year of daily closes, a few companies per run, so the AKD dip and pullback rules have a 200-day average to work with
    filled = 0
    if got:
        week = (today - timedelta(days=7)).isoformat()
        need = [t for t in tickers if t in prices and len(prices[t].get('history', [])) < MIN_HISTORY and (prices[t].get('bfTried') or '') < week]
        for t in need[:BACKFILL_PER_RUN]:
            prices[t]['bfTried'] = today.isoformat()
            try:
                rows = backfill(t, today, fetch, pause=pause)
            except Exception as e:
                errors.append(f'Past prices: the PSX historical page refused ({str(e)[:60]}). History builds up one day per run instead.')
                break
            if rows:
                h = merge(prices[t], [[r[0], r[1], r[2]] for r in rows])
                prices[t].update({'history': h, 'last': h[-1][1], 'lastDate': h[-1][0]})
                filled += 1
        if need:
            log(f'PSX: past year read for {filled} of {min(len(need), BACKFILL_PER_RUN)} companies ({len(need)} still short of {MIN_HISTORY} days)')
    if held_back:
        errors.append('Held back (price jump too big, check by hand; a bonus issue or split can cause this): ' + '; '.join(held_back))
    now = datetime.now(PKT).isoformat(timespec='minutes')
    save('psx_prices.json', {'updated': now, 'source': BASE, 'got': got, 'of': len(tickers), 'prices': prices, 'errors': errors[:60]})
    save('psx_filings.json', {'updated': now, 'filings': fil})
    sig = signals(prices, psx, today)
    save('psx_signals.json', sig)
    lines, nact = advice(prices, sig, load('psx_watch.json', None), today)
    for i, ln in enumerate(lines):   # keyed by day, so a standing instruction repeats each day until it's done
        alerts.append({'level': 'signal', 'key': f'psxadv:{today.isoformat()}:{i}:{ln[:40]}', 'text': ln})
    log(f'PSX: prices for {got} of {len(tickers)}, {sum(len(v) for v in fil.values())} filings on file, {len(alerts)} note lines, {len(errors)} problems')
    for e in errors[:15]:
        log('  !', e)
    return alerts, errors, got, len(tickers)


AKD = {   # the ZRPL dip and pullback rules, for the PSX (AKD trading account). Sizes are worked out in the app from your AKD capital.
    'dipFallPct': 8, 'dipBounceMaxPct': 4, 'dipStopMin': 5, 'dipStopMax': 12, 'dipStopPct': 8, 'dipAtrMult': 2.75,
    'dipTakePct': 5, 'dipStretchPct': 10, 'dipDays': 20, 'dipNewLowPct': 1, 'dipMarketFallPct': 5, 'dipNewsDayPct': 6,
    'rsiLow': 40, 'atrMult': 2.0, 'rr': 2.0, 'timeStopDays': 15, 'minBars': 7,   # 6 closes give the 5-day fall; the trend check waits for 50 days (like ZRPL with a short history)
    'minTurnover': 20_000_000,   # Rs a day (20-day average), only when the robot has volumes
}


def _ind(hist):
    import swing as SW
    rows = [[h[0], h[1], h[1], h[1], h[1], h[2] if len(h) > 2 else None] for h in hist if h and h[1]]
    return SW.indicators(rows)


def signals(prices, psx, today):
    """AKD buy ideas from the PSX daily closes, with the same rules as ZRPL: C, a dip (fell 8%+ in 5 days and turned up)
    above the 200-day average; A, a pullback in an uptrend (RSI dipped under 40 and turned up). Highs and lows are not
    available, so the daily move (ATR) is measured from close to close. Holdings are never in this file."""
    import swing as SW
    s = AKD
    names = {c['ticker'].upper(): c.get('name', '') for c in psx.get('companies', [])}
    inds, short = {}, []
    for t, p in sorted(prices.items()):
        h = p.get('history') or []
        ind = _ind(h) if len(h) >= 7 else None
        if not ind or ind['bars'] < s['minBars']:
            short.append(t)
            continue
        if p.get('lastDate', '') < (today - timedelta(days=6)).isoformat():
            continue
        inds[t] = ind
    with200 = [i for i in inds.values() if i.get('sma200')]
    market_up = (sum(1 for i in with200 if i['c'] > i['sma200']) >= len(with200) / 2) if len(with200) >= 5 else None
    falls = sorted(i['chg5'] for i in inds.values() if i.get('chg5') is not None)
    mkt5 = falls[len(falls) // 2] if len(falls) >= 5 else None
    market_fell = mkt5 is not None and mkt5 <= -s['dipMarketFallPct'] / 100
    out, watch = [], []
    for t, ind in inds.items():
        c = ind['c']
        has_vol = bool(ind.get('vol20'))
        if has_vol and (ind.get('turn20') or 0) < s['minTurnover']:
            continue
        trend = 'up' if ind.get('sma200') and c > ind['sma200'] else ('down' if ind.get('sma200') else (
            ('up50' if c > ind['sma50'] else 'down50') if ind.get('sma50') else 'unknown'))
        base = {'t': t, 'name': names.get(t, ''), 'd': ind['d'], 'close': c, 'bars': ind['bars'], 'rsi': ind.get('rsi'),
                'sma200': ind.get('sma200'), 'sma50': ind.get('sma50'), 'chg5': ind.get('chg5')}
        # C: dip
        fell = min(ind['chg5'], ind['chg5Min4'] if ind.get('chg5Min4') is not None else ind['chg5']) if ind.get('chg5') is not None else 0
        if fell <= -s['dipFallPct'] / 100:
            why = None
            if (ind.get('chg') or 0) <= 0:
                watch.append(dict(base, why=f'Fell {abs(fell)*100:.1f}% in 5 days and is still falling. A dip buy only after the first up close.'))
            elif c > (ind.get('low4') or c) * (1 + s['dipBounceMaxPct'] / 100):
                pass
            elif trend in ('down', 'down50') and not market_fell:
                watch.append(dict(base, why=f'Fell {abs(fell)*100:.1f}% but it is in a downtrend (under its {"200" if ind.get("sma200") else "50"}-day average). Not a dip buy.'))
            elif ind['bars'] >= 120 and min(c, ind.get('low4') or c) <= ind['lo52'] * (1 + s['dipNewLowPct'] / 100) and not market_fell:
                watch.append(dict(base, why='At a new 52-week low (falling knife). Not a dip buy.'))
            else:
                sp = SW.dip_stop_pct(ind, s)
                tp1, tp2 = max(s['dipTakePct'] / 100, sp), max(s['dipStretchPct'] / 100, 2 * sp)
                news = (ind.get('worstDay5') or 0) <= -s['dipNewsDayPct'] / 100
                why = (f'Dip: fell {abs(fell)*100:.1f}% in 5 trading days and turned up today, '
                       + ('the whole market fell' if market_fell else 'above its 200-day average' if trend == 'up' else 'above its 50-day average (under a year of prices, so the 200-day is not known yet)' if trend == 'up50' else f'trend not known yet (only {ind["bars"]} days of PSX prices): check the chart is not in a long fall before you buy')
                       + f'; stop {sp*100:.1f}% below.' + (f' One day fell {abs(ind["worstDay5"])*100:.1f}%: check PSX filings for news first.' if news else ''))
                out.append(dict(base, type='dip', why=why, limit=round(c, 2), stop=round(c * (1 - sp), 2), target=round(c * (1 + tp1), 2),
                                stretch=round(c * (1 + tp2), 2), stopPct=round(sp * 100, 2), days=s['dipDays'], newsCheck=news))
                continue
        # A: pullback in an uptrend (needs the 200-day average)
        if (trend == 'up' and ind.get('sma50') and ind['sma50'] > ind['sma200'] and ind.get('rsiPrev') is not None and ind.get('rsi') is not None
                and ind['rsiPrev'] < s['rsiLow'] and ind['rsi'] > ind['rsiPrev'] and (ind.get('chg') or 0) > 0 and ind.get('atr')):
            stop = round(c - s['atrMult'] * ind['atr'], 2)
            if stop < c:
                out.append(dict(base, type='pullback', why=f'Pullback in an uptrend: above its 200-day average, RSI dipped under {s["rsiLow"]} and turned up today.',
                                limit=round(c, 2), stop=stop, target=round(c + s['rr'] * (c - stop), 2), stretch=None,
                                stopPct=round((c - stop) / c * 100, 2), days=s['timeStopDays'], newsCheck=False))
    return {'updated': datetime.now(PKT).isoformat(timespec='minutes'), 'rules': 'AKD: ZRPL dip and pullback rules on PSX daily closes',
            'marketUp': market_up, 'market5': mkt5, 'ready': len(inds), 'short': short, 'minBars': s['minBars'],
            'akd': sorted(out, key=lambda x: x['type']), 'watch': watch}


NEAR_TP = 0.02


def advice(prices, sig, watch, today):
    """Daily buy/sell lines for the PSX note. watch = data/psx_watch.json saved by the app: AKD stops and targets (prices and
    dates only, no share counts) and the RDA screen facts (margin, debt, average PE, EPS). Returns (lines, n_actions)."""
    td = today.isoformat()
    L, n = [], 0
    def last(t):
        p = prices.get(t) or {}
        return p.get('last'), p.get('lastDate'), p.get('pe')
    # AKD: sells first
    for w in (watch or {}).get('akd', []):
        t, c = w.get('t'), last(w.get('t'))[0]
        if not t or not c:
            continue
        stop, half = w.get('stop'), w.get('half')
        tg = w.get('stretch') if half and w.get('stretch') else w.get('target')
        what = 'the rest' if half else ('half' if w.get('stretch') else 'all')
        if stop and c <= stop:
            L.append(f'AKD SELL {t}: Rs {c:,.2f} is at or below your stop Rs {stop:,.2f}. Check the stop filled; if not, sell at the open.'); n += 1
        elif tg and c >= tg:
            L.append(f'AKD SELL {what.upper()} {t}: Rs {c:,.2f} reached your take-profit Rs {tg:,.2f}. Cancel the stop, Limit SELL {what} at Rs {tg:,.2f} or better, Good for day.'
                     + (' Then a new stop for the other half at your buy price.' if what == 'half' else '')); n += 1
        elif tg and c >= tg * (1 - NEAR_TP):
            L.append(f'AKD near take-profit {t}: Rs {c:,.2f}, take-profit Rs {tg:,.2f}. When it touches, cancel the stop and Limit SELL {what} at Rs {tg:,.2f}.'); n += 1
        if w.get('timeStop') and w['timeStop'] <= td:
            L.append(f'AKD SELL {t}: past its time limit {w["timeStop"]}. Sell at the open unless you re-plan it.'); n += 1
    held = {w.get('t') for w in (watch or {}).get('akd', [])}
    for b in (sig or {}).get('akd', []):
        if b['t'] in held:
            continue
        L.append(f'AKD BUY {b["t"]} ({b["type"]}): limit Rs {b["limit"]:,.2f}, stop Rs {b["stop"]:,.2f}, take-profit Rs {b["target"]:,.2f}'
                 + (f' then Rs {b["stretch"]:,.2f}' if b.get('stretch') else '') + f'. {b["why"]} Share count on the app\'s AKD page.'); n += 1
    # RDA: dividend screen
    sc = (watch or {}).get('screen', {})
    rules = (watch or {}).get('rules', {}) or {}
    npm_min, debt_max, disc = rules.get('npmMin', 18), rules.get('debtMax', 75), rules.get('peDiscount', 30)
    near = []
    for t, f in sorted(sc.items()):
        c, d, rpe = last(t)
        if not c or f.get('npm') is None or f.get('debtPct') is None or not f.get('avgPE'):
            continue
        pe = c / f['eps'] if f.get('eps') else (rpe or f.get('pe'))
        if not pe or f['npm'] < npm_min or f['debtPct'] >= debt_max:
            continue
        buy_pe = f['avgPE'] * (1 - disc / 100)
        eps = f.get('eps') or (c / rpe if rpe else None)
        zone = f' (buy up to Rs {buy_pe * eps:,.2f})' if eps else ''
        if pe <= buy_pe:
            L.append(f'RDA BUY {t}: Rs {c:,.2f}, PE {pe:.1f} vs average {f["avgPE"]:g}{zone}; margin {f["npm"]:g}%, debt {f["debtPct"]:g}% of assets.'); n += 1
        elif pe <= buy_pe * 1.1:
            near.append(f'{t} (PE {pe:.1f}, buy at {buy_pe:.1f}{zone})')
    if near:
        L.append('RDA close to the buy zone: ' + ', '.join(near) + '.')
    if not n:
        r = (sig or {}).get('ready', 0)
        bars = max([len(p.get('history') or []) for p in prices.values()] or [0])
        L.append('No AKD or RDA buy or sell today.' + (f' AKD dip checks start once the robot has {(sig or {}).get("minBars", 7)} days of PSX prices (it has {bars}).' if not r else f' AKD: {r} companies checked.')
                 + ('' if sc else ' RDA: no company facts saved yet. Fill in margin, debt, average PE and EPS on each PSX company in the app, then press Save changes.')
                 + ('' if (watch or {}).get('akd') is not None else ' AKD holdings are not saved for the robot yet: press Save changes in the app.'))
    return L, n


def note_body(alerts, got, n, page):
    sig = [a for a in alerts if a['level'] == 'signal']
    act = [a for a in alerts if a['level'] == 'action']
    info = [a for a in alerts if a['level'] not in ('action', 'signal')]
    out = [f'Prices for {got} of {n} PSX companies updated after the Karachi close.', '']
    if sig:
        out += ['### Buy and sell (AKD and RDA)'] + [f'- {a["text"]}' for a in sig] + ['']
    if act:
        out += ['### Read before tomorrow'] + [f'- {a["text"]}' for a in act] + ['']
    if info:
        out += ['### For information'] + [f'- {a["text"]}' for a in info] + ['']
    out += ['Share counts are on the app\'s AKD and RDA pages (they stay in your browser, never in this note).']
    if page:
        out += ['', f'Open the app: {page}']
    out += ['', 'Analysis, not financial advice.']
    return '\n'.join(out)


if __name__ == '__main__':
    al, er, g, n = run()
    print(note_body(al, g, n, ''))
