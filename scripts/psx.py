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
import json, os, re, sys, time, urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
DATA = os.path.join(ROOT, 'data')
BASE = 'https://dps.psx.com.pk'
UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36'
PKT = timezone(timedelta(hours=5))
MOVE_ALERT = 0.05          # a daily move of 5% or more goes in the note
SANITY_UP, SANITY_DOWN = 1.5, -0.6   # same filter as the old PSX radar: bigger jumps are held back for a manual check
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


def get(url, tries=2, timeout=20, xhr=False):
    h = {'User-Agent': UA, 'Accept': 'application/json, text/html, */*', 'Referer': BASE + '/'}
    if xhr:
        h['X-Requested-With'] = 'XMLHttpRequest'
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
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
    return {'price': price if price and price > 0 else None, 'date': _pdate(dm.group(1)) if dm else None, 'filings': filings}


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
    if held_back:
        errors.append('Held back (price jump too big, check by hand; a bonus issue or split can cause this): ' + '; '.join(held_back))
    now = datetime.now(PKT).isoformat(timespec='minutes')
    save('psx_prices.json', {'updated': now, 'source': BASE, 'got': got, 'of': len(tickers), 'prices': prices, 'errors': errors[:60]})
    save('psx_filings.json', {'updated': now, 'filings': fil})
    log(f'PSX: prices for {got} of {len(tickers)}, {sum(len(v) for v in fil.values())} filings on file, {len(alerts)} note lines, {len(errors)} problems')
    for e in errors[:15]:
        log('  !', e)
    return alerts, errors, got, len(tickers)


def note_body(alerts, got, n, page):
    act = [a for a in alerts if a['level'] == 'action']
    info = [a for a in alerts if a['level'] != 'action']
    out = [f'Prices for {got} of {n} PSX companies updated after the Karachi close.', '']
    if act:
        out += ['### Read before tomorrow'] + [f'- {a["text"]}' for a in act] + ['']
    if info:
        out += ['### For information'] + [f'- {a["text"]}' for a in info] + ['']
    out += ['Your RDA and AKD instructions are on the app\'s Today card (your holdings stay in your browser, never in this note).']
    if page:
        out += ['', f'Open the app: {page}']
    out += ['', 'Analysis, not financial advice.']
    return '\n'.join(out)


if __name__ == '__main__':
    al, er, g, n = run()
    print(note_body(al, g, n, ''))
