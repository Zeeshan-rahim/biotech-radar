"""ZRPL rules v4 backtest - one-off, separate from the app and the daily robot (written 20 Dec 2026).

Replays the last 10 years of ASX trading days through the SAME rule code the robot and the morning
email use (swing.py: setups, stops, take-profits, sizes) and the robot's trade management
(buy at the next open with don't-chase, exits, 4% total-risk cap, drawdown pause, one dip per sector,
max open per pot, Stake brokerage), on A$50,000. Compares the result with simply holding VAS.

Run on GitHub:  Actions -> "Backtest rules (one-off)" -> Run workflow.
Run locally:    python scripts/backtest.py --cache DIR   (DIR holds TICKER.json price files)

Prices: Yahoo daily bars, adjusted for splits AND dividends (so holders get dividends; no fake "dips"
on ex-dividend days). What it CANNOT test: the news/results checks (no historical announcements),
and it uses TODAY's ASX 100 list (survivorship bias: companies that collapsed and left the index
are missing, which flatters dip buying).
"""
import json, os, random, sys, time, math
from datetime import datetime, timezone, date, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import swing as SW            # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, 'data', 'backtest')
CAPITAL = 50000.0
YEARS = 10
WINDOW = 320                  # bars given to SW.indicators (needs 252 for the 52-week tests, 200 for the average)


def fee(v):
    return 3.0 if v <= 30000 else round(v * 0.0001, 2)


# ------------------------------------------------------------------ data
def fetch_yahoo(t, p1, p2):
    import update as U
    url = (f'https://query2.finance.yahoo.com/v8/finance/chart/{t}.AX?period1={p1}&period2={p2}'
           '&interval=1d&events=div%7Csplit&includeAdjustedClose=true')
    last = None
    for i in range(3):
        try:
            return json.loads(U.yget(url))
        except Exception as e:
            last = e
            time.sleep(2 + 3 * i)
    raise last


def parse(j):
    """Yahoo chart JSON -> [[date, o, h, l, c, v], ...] adjusted for splits and dividends."""
    r = j['chart']['result'][0]
    off = r['meta'].get('gmtoffset') or 0
    q = r['indicators']['quote'][0]
    adj = ((r['indicators'].get('adjclose') or [{}])[0]).get('adjclose') or q['close']
    rows = []
    for k, ts in enumerate(r.get('timestamp') or []):
        o, h, l, c, v, a = (q['open'][k], q['high'][k], q['low'][k], q['close'][k], q['volume'][k], adj[k])
        if not c or not a or c <= 0 or not o or not h or not l:
            continue
        f = a / c
        d = datetime.fromtimestamp(ts + off, timezone.utc).date().isoformat()
        h, l = max(h, o, c), min(l, o, c)
        row = [d, o * f, h * f, l * f, a, (v or 0)]
        if rows and rows[-1][0] == d:
            rows[-1] = row
        else:
            rows.append(row)
    # drop obvious bad prints: a one-day spike of 60%+ that fully reverses the next day
    clean = []
    for i, x in enumerate(rows):
        if 0 < i < len(rows) - 1:
            p, n = rows[i - 1][4], rows[i + 1][4]
            if abs(x[4] / p - 1) > 0.6 and abs(n / p - 1) < 0.1:
                continue
        clean.append(x)
    return clean


def load_prices(tickers, cache=None):
    p2 = int(time.time())
    p1 = int(datetime(date.today().year - YEARS - 2, 1, 1, tzinfo=timezone.utc).timestamp())
    data, missing = {}, []
    for t in tickers:
        f = os.path.join(cache, f'{t}.json') if cache else None
        try:
            if f and os.path.exists(f):
                j = json.load(open(f))
                rows = j if isinstance(j, list) else parse(j)
            else:
                j = fetch_yahoo(t, p1, p2)
                rows = parse(j)
                if f:
                    json.dump(rows, open(f, 'w'))
                time.sleep(0.4)
            if len(rows) > 60:
                data[t] = rows
            else:
                missing.append(t)
        except Exception as e:
            print(f'  {t}: no data ({e})')
            missing.append(t)
    return data, missing


# ------------------------------------------------------------------ preparation
class Stock:
    def __init__(self, t, rows, meta):
        self.t, self.rows, self.meta = t, rows, meta
        self.idx = {r[0]: i for i, r in enumerate(rows)}
        c = [r[4] for r in rows]
        rs = SW.rsi_series(c)
        self.cand = set()
        for i in range(10, len(rows)):
            ch5m4 = min(c[k] / c[k - 5] - 1 for k in range(i - 3, i + 1))
            if ch5m4 <= -0.06:                                   # loose pre-filter; SW.setups decides
                self.cand.add(i)
            elif rs[i] is not None and rs[i - 1] is not None and rs[i - 1] < 42 and rs[i] > rs[i - 1]:
                self.cand.add(i)
            elif i > 56 and c[i] > max(c[i - 55:i]):
                self.cand.add(i)
        self._ind = {}

    def ind(self, i):
        if i not in self._ind:
            self._ind[i] = SW.indicators(self.rows[max(0, i - WINDOW + 1):i + 1])
        return self._ind[i]

    def atr_at(self, i):
        return SW.atr(self.rows[max(0, i - 60):i + 1])


def market_series(vas):
    c = [r[4] for r in vas.rows]
    up, m5 = {}, {}
    for i, r in enumerate(vas.rows):
        s200 = sum(c[i - 199:i + 1]) / 200 if i >= 199 else None
        up[r[0]] = (c[i] > s200) if s200 else True
        m5[r[0]] = (c[i] / c[i - 5] - 1) if i >= 5 else None
    return up, m5


# ------------------------------------------------------------------ engine (mirrors update.swing_robot)
def run(stocks, cal, start, s, mode='robot', exits='close', slip=0.0, only=None):
    vas = stocks['VAS']
    mup, m5 = market_series(vas)
    pots = {'swing': CAPITAL * 0.4, 'dip': CAPITAL * 0.6}
    open_, trades, rounds, hist = [], [], [], []
    pend = []
    peak, paused_until = CAPITAL, None
    heat_cap = CAPITAL * s['heatPct'] / 100
    days = [d for d in cal if d >= start]

    def bar(t, d):
        st = stocks[t]
        i = st.idx.get(d)
        return (st.rows[i], i) if i is not None else (None, None)

    def sell(pos, sh, px, why, d):
        px = px * (1 - slip)
        amt = sh * px
        f = fee(amt)
        unit = pos['cost'] / pos['shares0']
        gain = amt - f - sh * unit
        pots[pos['pot']] += amt - f
        pos['shares'] -= sh
        pos['gain'] += gain
        pos['fees'] += f
        trades.append((d, pos['t'], 'sell', sh, px, why))
        if pos['shares'] <= 0:
            risk0 = pos['shares0'] * max(pos['entry'] - pos['stop0'], 1e-4)
            rounds.append({'t': pos['t'], 'type': pos['type'], 'buy': pos['date'], 'sell': d, 'days': pos['days'],
                           'gain': round(pos['gain'], 2), 'R': round(pos['gain'] / risk0, 3), 'why': why,
                           'value': round(pos['shares0'] * pos['entry'], 0), 'fees': round(pos['fees'], 2)})

    for di, d in enumerate(days):
        # 1) manage open positions
        for pos in list(open_):
            r, i = bar(pos['t'], d)
            if r is None:
                continue
            o, h, l, c = r[1], r[2], r[3], r[4]
            pos['days'] += 1
            if exits == 'orders':           # Stake stop orders + limit take-profits during the day
                if l <= pos['stop']:
                    sell(pos, pos['shares'], min(o, pos['stop']), 'stop' if pos['stop'] < pos['entry'] else 'raised stop', d)
                elif pos['type'] == 'dip' and pos.get('stretch') and h >= pos['stretch'] and pos['half']:
                    sell(pos, pos['shares'], max(o, pos['stretch']), 'second take profit', d)
                elif h >= pos['target'] and not pos['half']:
                    sell(pos, pos['shares'] // 2 or pos['shares'], max(o, pos['target']), 'take profit (half)', d)
                    pos['half'] = True
                    pos['stop'] = max(pos['stop'], pos['entry'])
                elif pos['days'] >= (s['dipDays'] if pos['type'] == 'dip' else s['timeStopDays']) and not (pos.get('trail') and pos['half']):
                    sell(pos, pos['shares'], c, 'time limit', d)
            elif pos['type'] == 'dip':      # robot: decides on the close
                if c <= pos['stop']:
                    sell(pos, pos['shares'], c, 'stop' if not pos['half'] else 'raised stop', d)
                elif pos.get('stretch') and c >= pos['stretch']:
                    sell(pos, pos['shares'], c, 'second take profit', d)
                elif c >= pos['target'] and not pos['half']:
                    sell(pos, pos['shares'] // 2 or pos['shares'], c, 'take profit (half)', d)
                    pos['half'] = True
                    pos['stop'] = pos['entry']
                elif pos['days'] >= s['dipDays']:
                    sell(pos, pos['shares'], c, 'time limit', d)
            else:
                if c <= pos['stop']:
                    sell(pos, pos['shares'], c, 'stop' if pos['stop'] < pos['entry'] else 'raised stop', d)
                elif c >= pos['target'] and not pos['half']:
                    sell(pos, pos['shares'] // 2 or pos['shares'], c, 'target 2R (half)', d)
                    pos['half'] = True
                    pos['stop'] = max(pos['stop'], pos['entry'])
                elif pos['days'] >= s['timeStopDays'] and not (pos.get('trail') and pos['half']):
                    sell(pos, pos['shares'], c, 'time limit', d)
                elif c >= pos['entry'] + (pos['entry'] - pos['stop0']):
                    pos['stop'] = max(pos['stop'], pos['entry'])
            if pos['shares'] > 0 and pos.get('trail') and pos['half']:
                a = stocks[pos['t']].atr_at(i)
                if a:
                    pos['hi'] = max(pos.get('hi') or c, c)
                    pos['stop'] = max(pos['stop'], SW.rnd(pos['hi'] - s['trailAtrMult'] * a, up=False))
            if pos['shares'] <= 0:
                open_.remove(pos)

        # 2) yesterday's setups at today's open
        def px_of(p):
            r, _ = bar(p['t'], d)
            return r[4] if r else p['last']
        for p in open_:
            p['last'] = px_of(p)
        eq = sum(pots.values()) + sum(p['shares'] * p['last'] for p in open_)
        peak = max(peak, eq)
        if eq < peak * (1 - s['ddPausePct'] / 100) and not paused_until:
            paused_until = days[min(di + s['ddPauseDays'], len(days) - 1)]
        if paused_until and d >= paused_until:
            paused_until, peak = None, eq
        market_up = mup.get(d, True)
        held = {p['t'] for p in open_}
        bought = 0
        for x in ([] if paused_until else pend):
            if mode == 'email' and bought:
                break
            kind = 'dip' if x['type'] == 'dip' else 'swing'
            nopen = sum(1 for p in open_ if (p['type'] == 'dip') == (kind == 'dip'))
            lim = (int(s.get('dipMaxOpen', 3)) if market_up else int(s.get('dipMaxOpenWeak', 2))) if kind == 'dip' else int(s['maxOpen'])
            if x['t'] in held or nopen >= lim or x.get('tooSmall'):
                continue
            r, _ = bar(x['t'], d)
            if r is None:
                continue
            opx = r[1]
            chase = x['entry'] * (1 + s['chaseDipPct'] / 100) if kind == 'dip' else (x.get('limit') or x['entry'])
            if opx > chase or opx <= x['stop']:
                continue
            if kind == 'dip':
                f = opx / x['entry']
                x = dict(x, stop=SW.rnd(x['stop'] * f, up=False), target=SW.rnd(x['target'] * f),
                         stretch=SW.rnd(x['stretch'] * f) if x.get('stretch') else None)
            x = dict(x, entry=SW.rnd(opx, up=False))
            if kind == 'dip' and s.get('dipOnePerSector', True) and x.get('sector') and any(
                    p['type'] == 'dip' and p.get('sector') == x['sector'] for p in open_):
                continue
            px = x['entry'] * (1 + slip)
            cash = pots[kind]
            sh = int(min(x['shares'] * px, cash - 10) // px)
            heat = sum(p['shares'] * max(p['entry'] - p['stop'], 0) for p in open_)
            room = heat_cap - heat
            if sh * (px - x['stop']) > room:
                sh = int(max(room, 0) // max(px - x['stop'], 1e-9))
            if sh <= 0 or sh * px < min(s['minTradeValue'], 5000):
                continue
            amt = sh * px
            f = fee(amt)
            pots[kind] -= amt + f
            open_.append({'t': x['t'], 'type': x['type'], 'pot': kind, 'date': d, 'shares': sh, 'shares0': sh, 'entry': px,
                          'cost': amt + f, 'stop': x['stop'], 'stop0': x['stop'], 'target': x['target'], 'stretch': x.get('stretch'),
                          'half': False, 'days': 0, 'sector': x.get('sector'), 'trail': bool(x.get('trail')), 'gain': 0.0,
                          'fees': f, 'last': px})
            held.add(x['t'])
            trades.append((d, x['t'], 'buy', sh, px, x['type']))
            bought += 1

        # 3) today's setups wait for tomorrow
        found = []
        mk5 = m5.get(d)
        for t, st in stocks.items():
            i = st.idx.get(d)
            if i is None or i not in st.cand or i < 30:
                continue
            ind = st.ind(i)
            for su in SW.setups(ind, s, market_up, dict(st.meta, mkt5=mk5)):
                if only and su['type'] not in only:
                    continue
                su.update({'t': t, 'sector': st.meta.get('sector')})
                found.append(su)
        if mode == 'email':
            order = {'dip': 0, 'pullback': 1, 'breakout': 2}
            found.sort(key=lambda x: (x['tooSmall'], order.get(x['type'], 9), -(x['turn20'] or 0)))
        else:
            found.sort(key=lambda x: (x['tooSmall'], -(x['turn20'] or 0)))
        pend = found

        # 4) equity
        for p in open_:
            p['last'] = px_of(p)
        eq = sum(pots.values()) + sum(p['shares'] * p['last'] for p in open_)
        hist.append((d, eq, sum(p['shares'] * p['last'] for p in open_)))
    return {'rounds': rounds, 'hist': hist, 'open': len(open_)}


# ------------------------------------------------------------------ statistics
def max_dd(vals):
    pk, dd = vals[0], 0.0
    for v in vals:
        pk = max(pk, v)
        dd = min(dd, v / pk - 1)
    return dd


def summarise(res, years):
    h = res['hist']
    eq = [x[1] for x in h]
    rs = res['rounds']
    n = len(rs)
    wins = [r for r in rs if r['gain'] > 0]
    gp = sum(r['gain'] for r in wins)
    gl = -sum(r['gain'] for r in rs if r['gain'] <= 0)
    Rs = [r['R'] for r in rs]
    lo = hi = None
    if n >= 5:
        rnd = random.Random(7)
        boots = sorted(sum(rnd.choice(Rs) for _ in range(n)) / n for _ in range(2000))
        lo, hi = boots[50], boots[1949]
    by = {}
    for k in ('dip', 'pullback', 'breakout'):
        sub = [r for r in rs if r['type'] == k]
        if sub:
            by[k] = {'trades': len(sub), 'winRate': round(len([r for r in sub if r['gain'] > 0]) / len(sub), 3),
                     'avgR': round(sum(r['R'] for r in sub) / len(sub), 3), 'net': round(sum(r['gain'] for r in sub), 0)}
    exits = {}
    for r in rs:
        exits[r['why']] = exits.get(r['why'], 0) + 1
    return {
        'endEquity': round(eq[-1], 0), 'totalReturn': round(eq[-1] / CAPITAL - 1, 4),
        'cagr': round((eq[-1] / CAPITAL) ** (1 / years) - 1, 4), 'maxDrawdown': round(max_dd(eq), 4),
        'trades': n, 'tradesPerYear': round(n / years, 1), 'winRate': round(len(wins) / n, 3) if n else None,
        'avgR': round(sum(Rs) / n, 3) if n else None, 'avgR95': [round(lo, 3), round(hi, 3)] if lo is not None else None,
        'profitFactor': round(gp / gl, 2) if gl else None, 'avgDays': round(sum(r['days'] for r in rs) / n, 1) if n else None,
        'avgInvested': round(sum(x[2] for x in h) / len(h) / CAPITAL, 3), 'fees': round(sum(r['fees'] for r in rs), 0),
        'net': round(sum(r['gain'] for r in rs), 0), 'bySetup': by, 'exits': exits,
        'worstTrade': min(rs, key=lambda r: r['gain']) if rs else None, 'bestTrade': max(rs, key=lambda r: r['gain']) if rs else None,
    }


def yearly(res, vas, start):
    out, prev, pv = [], CAPITAL, None
    vi = {r[0]: r[4] for r in vas.rows}
    h = res['hist']
    years = sorted({d[:4] for d, _, _ in h})
    v0 = vi[h[0][0]]
    for y in years:
        last = [x for x in h if x[0][:4] == y][-1]
        vy = vi[last[0]]
        out.append({'year': y, 'rules': round(last[1] / prev - 1, 4), 'vas': round(vy / (pv or v0) - 1, 4)})
        prev, pv = last[1], vy
    return out


# ------------------------------------------------------------------ report
def pct(x):
    return '—' if x is None else f"{x * 100:+.1f}%"


def report(R, meta):
    m, v = R['main'], R['vas']
    L = [f"# 🧪 ZRPL rules v4 backtest — {meta['from']} to {meta['to']}",
         '',
         f"A$50,000 traded by the robot's own rule code on {meta['n']} ASX 100 shares + Australian-share ETFs "
         f"(prices adjusted for dividends and splits, Stake fees). Compared with simply holding VAS.",
         '',
         '| | Rules v4 (robot) | Hold VAS |', '|---|---|---|',
         f"| End value | A${m['endEquity']:,.0f} | A${v['endEquity']:,.0f} |",
         f"| Return a year | {pct(m['cagr'])} | {pct(v['cagr'])} |",
         f"| Worst fall from a peak | {pct(m['maxDrawdown'])} | {pct(v['maxDrawdown'])} |",
         f"| Money invested on an average day | {m['avgInvested'] * 100:.0f}% | 100% |",
         '',
         f"**Trades:** {m['trades']} ({m['tradesPerYear']} a year) · won {pct(m['winRate']).lstrip('+')} · "
         f"average {m['avgR']:+.2f}R a trade (95% range {m['avgR95'][0]:+.2f}R to {m['avgR95'][1]:+.2f}R) · "
         f"profit factor {m['profitFactor']} · held {m['avgDays']} days on average · fees A${m['fees']:,.0f}.",
         '', '**By setup:**']
    for k, b in m['bySetup'].items():
        L.append(f"- {k}: {b['trades']} trades, won {b['winRate'] * 100:.0f}%, average {b['avgR']:+.2f}R, net A${b['net']:,.0f}")
    L += ['', '**Each year (rules vs VAS):** ' + ' · '.join(f"{y['year']} {pct(y['rules'])} vs {pct(y['vas'])}" for y in R['years'])]
    L += ['', '**Same rules, different assumptions:**', '', '| Version | Return a year | Worst fall | Trades | Avg R (95% range) |', '|---|---|---|---|---|']
    for name, x in R['variants'].items():
        rng = f"{x['avgR']:+.2f}R ({x['avgR95'][0]:+.2f} to {x['avgR95'][1]:+.2f})" if x.get('avgR95') else (f"{x['avgR']:+.2f}R" if x.get('avgR') is not None else '—')
        L.append(f"| {name} | {pct(x['cagr'])} | {pct(x['maxDrawdown'])} | {x['trades']} | {rng} |")
    L += ['', '**How to read it:** an edge exists only if the average R is above zero *and* its 95% range stays above zero. '
          'If the range crosses zero, ten years of data cannot tell the rules apart from luck.',
          '', '**Limits:** uses today\'s ASX 100 list, so companies that collapsed out of the index are missing (this flatters dip buying); '
          'the news and results checks could not be tested; idle cash earns nothing here (in real life it earns interest, which raises the bar); '
          'fills assume you get the opening price.',
          '', f"Missing price history: {', '.join(meta['missing']) or 'none'}. Full results: data/backtest/results.json"]
    return '\n'.join(L)


def main():
    cache = None
    if '--cache' in sys.argv:
        cache = sys.argv[sys.argv.index('--cache') + 1]
        os.makedirs(cache, exist_ok=True)
    uni = json.load(open(os.path.join(ROOT, 'data', 'universe.json')))['stocks']
    s = SW.cfg_swing({})
    meta_by = {x['t']: x for x in uni if (x.get('idx100') or (x.get('etf') and not SW.us_fund(x)))}
    meta_by.setdefault('VAS', {'t': 'VAS', 'etf': True, 'sector': 'etf'})
    tick = sorted(meta_by)
    print(f'Loading {len(tick)} price histories...')
    data, missing = load_prices(tick, cache)
    if 'VAS' not in data:
        raise SystemExit('No VAS history - cannot run (market filter and benchmark need it).')
    stocks = {t: Stock(t, rows, meta_by[t]) for t, rows in data.items()}
    cal = [r[0] for r in stocks['VAS'].rows]
    to = cal[-1]
    start = (datetime.fromisoformat(to) - timedelta(days=365 * YEARS + 2)).date().isoformat()
    start = next(d for d in cal if d >= start)
    years = (datetime.fromisoformat(to) - datetime.fromisoformat(start)).days / 365.25
    print(f'Backtest {start} to {to} ({years:.1f} years), {len(stocks)} stocks')

    t0 = time.time()
    main_res = run(stocks, cal, start, s)
    print(f'  main run {time.time() - t0:.0f}s')
    vi = [r for r in stocks['VAS'].rows if r[0] >= start]
    vas_eq = [CAPITAL * r[4] / vi[0][4] for r in vi]
    R = {'main': summarise(main_res, years),
         'vas': {'endEquity': round(vas_eq[-1], 0), 'cagr': round((vas_eq[-1] / CAPITAL) ** (1 / years) - 1, 4), 'maxDrawdown': round(max_dd(vas_eq), 4)},
         'years': yearly(main_res, stocks['VAS'], start), 'variants': {}}

    def var(name, s2=None, **kw):
        t1 = time.time()
        r = summarise(run(stocks, cal, start, s2 or s, **kw), years)
        R['variants'][name] = {k: r[k] for k in ('cagr', 'maxDrawdown', 'trades', 'avgR', 'avgR95', 'winRate', 'net', 'bySetup')}
        print(f'  {name}: {time.time() - t1:.0f}s')

    var('Morning email way (one new trade a day, dips first)', mode='email')
    var('Stake stop orders + take-profit orders during the day', exits='orders')
    var('Robot + 0.2% spread each way', slip=0.002)
    var('Dips only', only={'dip'})
    var('Pullbacks only', only={'pullback'})
    var('Breakouts only', only={'breakout'})
    var('Dips, no v4 filters (old rules: buy the fall, no trend check)', dict(s, dipConfirm=False, dipTrend=False, dipNewLowPct=-100), only={'dip'})
    var('Dips at 6% fall', dict(s, dipFallPct=6), only={'dip'})
    var('Dips at 10% fall', dict(s, dipFallPct=10), only={'dip'})
    var('Dips held 10 days max', dict(s, dipDays=10), only={'dip'})

    meta = {'from': start, 'to': to, 'n': len(stocks), 'missing': missing}
    os.makedirs(OUT_DIR, exist_ok=True)
    R['meta'] = meta
    R['tradesList'] = main_res['rounds']
    json.dump(R, open(os.path.join(OUT_DIR, 'results.json'), 'w'), indent=1)
    md = report(R, meta)
    open(os.path.join(OUT_DIR, 'results.md'), 'w').write(md)
    print(md)
    tok, repo, owner = os.environ.get('GITHUB_TOKEN'), os.environ.get('GITHUB_REPOSITORY'), os.environ.get('GITHUB_REPOSITORY_OWNER', '')
    if tok and repo:
        import update as U
        m = R['main']
        title = f"🧪 Backtest of your rules, 10 years: {pct(m['cagr'])} a year vs VAS {pct(R['vas']['cagr'])} · avg {m['avgR']:+.2f}R over {m['trades']} trades"
        U.http(f'https://api.github.com/repos/{repo}/issues', method='POST',
               data=json.dumps({'title': title, 'body': md + (f'\n\n@{owner}' if owner else ''), 'labels': ['radar-alert']}).encode(),
               headers={'Authorization': f'Bearer {tok}', 'Accept': 'application/vnd.github+json', 'Content-Type': 'application/json'}, tries=1)
        print('Results emailed (GitHub issue).')


if __name__ == '__main__':
    main()
