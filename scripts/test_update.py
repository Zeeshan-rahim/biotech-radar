"""Offline test: fakes the internet and runs the updater on a copy of the data folder.
Run:  python scripts/test_update.py
"""
import json, os, shutil, sys, tempfile
from datetime import date, datetime, timedelta

HERE = os.path.dirname(__file__)
sys.path.insert(0, HERE)
import update  # noqa: E402

SAMPLE_4C = """Appendix 4C Quarterly cash flow report for entities subject to Listing Rule 4.7B
Name of entity Dimerix Limited ABN Quarter ended ("current quarter") 30 September 2026
Consolidated statement of cash flows Current quarter $A'000 Year to date (3 months) $A'000
1. Cash flows from operating activities
1.1 Receipts from customers 120 120
1.2 Payments for (a) research and development (6,512) (6,512)
(b) product manufacturing and operating costs - -
(e) staff costs (1,204) (1,204)
(f) administration and corporate costs (803) (803)
1.9 Net cash from / (used in) operating activities (7,950) (7,950)
4.6 Cash and cash equivalents at end of period 41,236 41,236
8.6 As a result, estimated quarters of funding available (item 8.5 divided by item 8.3) 5.2
"""


def fake_http(url, binary=False, **kw):
    if 'yahoo' in url:
        base = datetime(2026, 10, 1, 10, 0)
        ts, cl = [], []
        p = 1.0
        for i in range(40):
            d = base + timedelta(days=i)
            if d.weekday() >= 5:
                continue
            ts.append(int(d.timestamp()))
            p = p * (1.25 if i == 20 else 1.0)
            cl.append(round(p, 3))
        return json.dumps({'chart': {'result': [{'timestamp': ts, 'indicators': {'quote': [{'close': cl}]}}]}})
    if 'announcements' in url:
        tk = url.split('/companies/')[1].split('/')[0]
        items = [
            {'documentKey': f'{tk}-1', 'date': (datetime.utcnow() - timedelta(days=45)).strftime('%Y-%m-%dT22:15:00.000Z'), 'headline': 'Quarterly Activities/Appendix 4C Cash Flow Report', 'isPriceSensitive': True},
            {'documentKey': f'{tk}-2', 'date': (datetime.utcnow() - timedelta(days=1)).strftime('%Y-%m-%dT21:30:00.000Z'), 'headline': 'Trading Halt', 'isPriceSensitive': True},
            {'documentKey': f'{tk}-3', 'date': '2026-11-19T22:00:00.000Z', 'headline': 'AMPLIFY Phase III topline results met primary endpoints', 'isPriceSensitive': True},
            {'documentKey': f'{tk}-4', 'date': '2026-11-10T03:00:00.000Z', 'headline': 'Application for quotation of securities - XYZ', 'isPriceSensitive': False},
            {'documentKey': f'{tk}-5', 'date': (datetime.utcnow() - timedelta(days=40)).strftime('%Y-%m-%dT03:00:00.000Z'), 'headline': 'Placement to raise $20 million', 'isPriceSensitive': True},
        ]
        return json.dumps({'data': {'items': items}})
    if '/file/' in url:
        return b'%PDF-fake'
    if 'api.github.com' in url or 'ntfy' in url:
        fake_http.sent.append(url)
        return '{}'
    raise RuntimeError('unexpected url ' + url)


fake_http.sent = []


def main():
    # 4C parser
    p = update.parse_4c(SAMPLE_4C)
    assert p['period'] == '2026-09-30', p
    assert abs(p['cash'] - 41.236) < 1e-6 and abs(p['opcf'] + 7.95) < 1e-6, p
    assert abs(p['rnd'] + 6.512) < 1e-6 and abs(p['staff'] + 1.204) < 1e-6 and abs(p['admin'] + 0.803) < 1e-6, p
    assert p['quartersFunded'] == 5.2, p
    print('4C parser ok:', p)

    tmp = tempfile.mkdtemp()
    shutil.copytree(os.path.join(HERE, '..', 'data'), os.path.join(tmp, 'data'))
    for f in ['prices.json', 'announcements.json', 'proposals.json', 'reactions.json', 'alerts.json', 'status.json', 'decisions.json', 'positions.json']:
        fp = os.path.join(tmp, 'data', f)
        if os.path.exists(fp):
            os.remove(fp)
    json.dump({'NEU': {'shares': 38000, 'cost': 15.4, 'bought': '2024-01-10', 'plan': [{'label': 'T1', 'price': 1.1, 'shares': 9500}]}},
              open(os.path.join(tmp, 'data', 'positions.json'), 'w'))
    update.DATA = os.path.join(tmp, 'data')
    update.http = fake_http
    update.read_pdf_text = lambda url: SAMPLE_4C
    update.time.sleep = lambda s: None
    os.environ['GITHUB_TOKEN'] = 'x'; os.environ['GITHUB_REPOSITORY'] = 'me/biotech-radar'; os.environ['GITHUB_REPOSITORY_OWNER'] = 'me'; os.environ['NTFY_TOPIC'] = 'abc'
    update.main()
    D = lambda n: json.load(open(os.path.join(tmp, 'data', n)))
    st = D('status.json'); pr = D('proposals.json'); al = D('alerts.json'); rx = D('reactions.json')
    print('status:', {k: st[k] for k in ['newAnnouncements', 'newProposals', 'pendingProposals', 'alerts']}, 'errors:', st['errors'])
    kinds = sorted({i['kind'] for i in pr['items']})
    print('proposal kinds:', kinds)
    assert 'finance' in kinds and 'halt' in kinds and 'raise' in kinds
    fin = [i for i in pr['items'] if i['kind'] == 'finance'][0]
    assert fin['patches'][0]['op'] == 'addFinance'
    cu = [i for i in pr['items'] if i['ticker'] == 'CU6' and 'AMPLIFY' in i['headline']][0]
    ops = [(x['op'], x.get('status') or x.get('catalystId')) for x in cu['patches']]
    print('CU6 AMPLIFY patches:', ops)
    assert ('trialStatus', 'positive') in ops
    assert any(o == 'catalystDone' for o, _ in ops)
    assert not any('quotation' in i['headline'].lower() for i in pr['items'])
    txt = '\n'.join(a['text'] for a in al['log'][0]['items'])
    print(txt[:1500])
    assert 'TRADING HALT' in txt and 'ladder' in txt
    assert any('github' in u for u in fake_http.sent) and any('ntfy' in u for u in fake_http.sent)
    print('reactions sample:', list(rx['NEU'].values())[:2])
    # second run: nothing new should be re-alerted
    fake_http.sent.clear()
    update.ERRORS.clear()
    update.main()
    st2 = D('status.json')
    assert st2['newProposals'] == 0, st2
    print('second run alerts:', st2['alerts'])
    print('ALL TESTS PASSED')


if __name__ == '__main__':
    main()


def test_model():
    import model
    cfg = json.load(open(os.path.join(HERE, '..', 'data', 'config.json')))
    co = {'ticker': 'TST', 'sleeve': 'monkey', 'animal': 'monkey', 'reviewed': True, 'horizon': '2029-11-20',
          'scenarios': [{'name': 'B', 'prob': 50, 'value': 10, 'success': False}, {'name': 'G', 'prob': 50, 'value': 20, 'success': True}],
          'fundamentals': {'shares': 100, 'eps': 0.5, 'growth': 0.12, 'ebit': 80, 'netDebt': 100, 'fcf': 40, 'investedCapital': 400}}
    hist = [['2026-11-%02d' % d, 5.0, 100000] for d in range(1, 21)]
    m = model.metrics(co, 5.0, hist)
    assert abs(m['pe'] - 10) < 1e-9 and abs(m['peg'] - 10 / 12) < 1e-9, m
    assert abs(m['ev'] - 600) < 1e-9 and abs(m['evEbit'] - 7.5) < 1e-9 and abs(m['fcfYield'] - 0.08) < 1e-9, m
    assert abs(m['roc'] - 0.2) < 1e-9 and abs(m['liquidity'] - 500000) < 1e-6, m
    e = model.evaluate(co, 5.0, cfg, model.date(2026, 11, 22), hist)
    assert e['signal'] == 'Buy', (e['signal'], e['gates'])
    co['fundamentals']['growth'] = 0.30  # outside the Monkey 8-15% band
    e = model.evaluate(co, 5.0, cfg, model.date(2026, 11, 22), hist)
    assert e['signal'] == 'Cheap — fails checks', e['signal']
    co['thesisBroken'] = True
    e = model.evaluate(co, 5.0, cfg, model.date(2026, 11, 22), hist)
    assert e['signal'] == 'Sell — thesis broken'
    assert model.suggest_limit('thesis', 1.234, None, cfg)[0] == 1.205  # 1.209 rounded down to 0.005 tick
    assert model.suggest_limit('over', 2.503, 2.5, cfg)[0] == 2.51
    assert model.suggest_limit('over', 0.0512, 0.05, cfg)[0] == 0.052
    print('model tests ok')


def test_swing():
    import swing as SW
    s = SW.cfg_swing({'swing': {'capital': 50000, 'riskPct': 1, 'minTurnover': 1000}})
    # 260 days of a steady uptrend, then a 6-day dip and a bounce: should trigger the pullback setup
    rows, px = [], 10.0
    for i in range(260):
        px *= 1.003
        rows.append(['d%03d' % i, px, px * 1.01, px * 0.99, px, 100000])
    for i in range(6):
        px *= 0.975
        rows.append(['p%d' % i, px, px * 1.005, px * 0.985, px, 120000])
    px *= 1.02
    rows.append(['bounce', px * 0.99, px * 1.01, px * 0.985, px, 150000])
    ind = SW.indicators(rows)
    assert ind['trend'] == 'up' and ind['rsiPrev'] < 40 < 100 and ind['rsi'] > ind['rsiPrev'], ind
    su = SW.setups(ind, s, True)
    assert su and su[0]['type'] == 'pullback', su
    x = su[0]
    assert x['stop'] < x['entry'] < x['target'] and abs((x['target'] - x['entry']) - 2 * (x['entry'] - x['stop'])) < 0.03, x
    assert x['atRisk'] <= 500 + 1e-6 and x['value'] <= 50000 * 0.40 + x['entry'], x
    half = SW.setups(ind, s, False)[0]
    assert half['shares'] <= x['shares'] // 2 + 1, (half['shares'], x['shares'])
    # breakout: flat range then a high-volume close above the 55-day high
    rows = [['f%03d' % i, 10, 10.1, 9.9, 10 + (0.05 if i % 2 else -0.05), 100000] for i in range(250)]
    rows.append(['brk', 10.1, 10.6, 10.05, 10.5, 400000])
    b = SW.setups(SW.indicators(rows), s, True)
    assert any(z['type'] == 'breakout' for z in b), b
    # liquidity filter
    assert SW.setups(SW.indicators(rows), SW.cfg_swing({'swing': {'minTurnover': 10 ** 9}}), True) == []
    assert SW.rnd(1.2345, up=False) == 1.23 and SW.rnd(1.2345) == 1.235
    # dip: ASX 100 share down ~10% in 5 days
    rows = [['q%03d' % i, 20, 20.2, 19.8, 20, 500000] for i in range(250)]
    px = 20.0
    for i in range(5):
        px *= 0.979
        rows.append(['dd%d' % i, px, px * 1.005, px * 0.99, px, 900000])
    ind = SW.indicators(rows)
    assert ind['chg5'] < -0.08, ind['chg5']
    d = [z for z in SW.setups(ind, s, True, {'idx100': True}) if z['type'] == 'dip']
    assert d, 'dip expected'
    d = d[0]
    assert abs(d['stop'] / d['entry'] - 0.92) < 0.002 and abs(d['target'] / d['entry'] - 1.05) < 0.002 and abs(d['stretch'] / d['entry'] - 1.10) < 0.002, d
    assert 9000 < d['value'] <= 10000 and not d['newsCheck'], d
    assert SW.setups(ind, s, False, {'idx100': True})[0]['value'] <= 10000
    assert not [z for z in SW.setups(ind, s, True, {}) if z['type'] == 'dip'], 'dip only for ASX 100 / ETFs'
    assert [z for z in SW.setups(ind, s, True, {'etf': True}) if z['type'] == 'dip']
    # funds with US shares are never a dip buy
    assert not [z for z in SW.setups(ind, s, True, {'etf': True, 'name': 'iShares S&P 500 ETF'}) if z['type'] == 'dip']
    assert not [z for z in SW.setups(ind, s, True, {'etf': True, 'name': 'X', 'usExposure': True}) if z['type'] == 'dip']
    # 3-month dip hold: old saved configs (dipDays 10) move to 63; a deliberate value after the change is kept
    assert SW.cfg_swing({'swing': {'dipDays': 10}})['dipDays'] == 63
    assert SW.cfg_swing({'swing': {'dipDays': 40, 'dipRulesV': 2}})['dipDays'] == 40
    print('swing tests ok')


def test_robot():
    import tempfile
    import update as U
    from datetime import date as D
    U.DATA = tempfile.mkdtemp()
    cfg = {'portfolio': {'capital': 50000}, 'swing': {'capital': 20000, 'dipPot': 30000, 'dipSize': 10000, 'dipMaxOpen': 3, 'maxOpen': 2}}
    setup = {'t': 'JHX', 'type': 'dip', 'entry': 20.0, 'stop': 18.4, 'target': 21.0, 'stretch': 22.0, 'shares': 500, 'tooSmall': False, 'why': 'dip'}
    out = {'scanDay': '2027-01-04', 'quotes': {'JHX': {'c': 20.0}}, 'setups': [setup], 'market': {'c': 100}}
    a = U.swing_robot(cfg, out, D(2027, 1, 4))
    rb = U.load('swing_robot.json', {})
    assert rb['open'] and rb['open'][0]['shares'] == 500 and a and 'BUY 500 JHX' in a[0]['text'], (rb, a)
    assert abs(rb['pots']['dip']['cash'] - (30000 - 10000 - 19.95)) < 0.01, rb['pots']
    # +5%: half sold, stop moves to entry; same day again does nothing
    out2 = {'scanDay': '2027-01-05', 'quotes': {'JHX': {'c': 21.1}}, 'setups': [setup], 'market': {'c': 101}}
    U.swing_robot(cfg, out2, D(2027, 1, 5))
    assert U.swing_robot(cfg, out2, D(2027, 1, 5)) == []
    rb = U.load('swing_robot.json', {})
    assert rb['open'][0]['shares'] == 250 and rb['open'][0]['stop'] == 20.0 and rb['open'][0]['half'], rb['open']
    # back to entry: rest stopped out at entry; no re-buy of the same setup while held, buys again after
    out3 = {'scanDay': '2027-01-06', 'quotes': {'JHX': {'c': 19.9}}, 'setups': [], 'market': {'c': 99}}
    U.swing_robot(cfg, out3, D(2027, 1, 6))
    rb = U.load('swing_robot.json', {})
    sells = [t for t in rb['trades'] if t['side'] == 'sell']
    assert not rb['open'] and len(sells) == 2 and sells[0]['gain'] > 0, rb
    assert len(rb['history']) == 3 and rb['history'][-1][2] == 50000 * 99 / 100
    # capital added: cash split 40/60, history kept
    cfg['portfolio']['capital'] = 60000
    out4 = {'scanDay': '2027-01-07', 'quotes': {'JHX': {'c': 19.9}}, 'setups': [], 'market': {'c': 99}}
    U.swing_robot(cfg, out4, D(2027, 1, 7))
    rb = U.load('swing_robot.json', {})
    assert rb['capital'] == 60000 and len(rb['history']) == 4 and rb['start'] == '2027-01-04', rb
    # dip held for weeks below +5% is not sold at 10 days any more; sold at the 63-day limit
    U.DATA = tempfile.mkdtemp()
    cfg = {'portfolio': {'capital': 50000}, 'swing': {'capital': 20000, 'dipPot': 30000, 'dipSize': 10000, 'dipMaxOpen': 3, 'maxOpen': 2}}
    d0 = D(2027, 2, 1)
    U.swing_robot(cfg, {'scanDay': d0.isoformat(), 'quotes': {'JHX': {'c': 20.0}}, 'setups': [setup], 'market': {'c': 100}}, d0)
    from datetime import timedelta
    day, n, sold_at = d0, 0, None
    while n < 70 and sold_at is None:
        day += timedelta(days=1)
        if day.weekday() >= 5:
            continue
        n += 1
        U.swing_robot(cfg, {'scanDay': day.isoformat(), 'quotes': {'JHX': {'c': 20.4}}, 'setups': [], 'market': {'c': 100}}, day)
        if not U.load('swing_robot.json', {})['open']:
            sold_at = n
    assert sold_at == 63, sold_at
    print('robot tests ok')


def test_price_fallback():
    import tempfile, json as J
    import swing as SW
    import update as U
    U.DATA = tempfile.mkdtemp()
    U.CLOSES.update({'data': None, 'dirty': False})
    def boom(*a, **k):
        raise ValueError('HTTP Error 429')
    U._yahoo_ohlc, U._stooq_ohlc = boom, boom
    U._asx_quote = lambda t: (9.0, 1000000)
    U._last_trading_day = lambda: '2026-12-14'
    seed = [['2026-12-0%d' % d, 10.0, 900000] for d in range(1, 9)]
    J.dump({'PLS': seed}, open(U.DATA + '/closes.json', 'w'))
    rows = U.fetch_ohlc('PLS')
    ind = SW.indicators(rows)
    assert len(rows) == 9 and ind and abs(ind['chg5'] + 0.10) < 1e-9 and ind['trend'] == 'n/a', ind
    s = SW.cfg_swing({})
    assert [z for z in SW.setups(ind, s, True, {'idx100': True}) if z['type'] == 'dip'], 'dip found from own history'
    U.save_closes()
    assert J.load(open(U.DATA + '/closes.json'))['PLS'][-1] == ['2026-12-14', 9.0, 1000000]
    # a good Yahoo answer is copied into the history
    U._yahoo_ohlc = lambda t: [['2026-12-%02d' % d, 1, 1, 1, 2.0, 5] for d in range(1, 31)]
    U.fetch_ohlc('JHX')
    assert len(U._closes()['JHX']) == 30
    # circuit breaker: 6 failures in a row with no success -> Yahoo skipped
    U._YH.update({'fails': 0, 'ok': 0, 'off': False})
    U.http = boom
    import builtins
    real = builtins.__import__
    builtins.__import__ = lambda n, *a, **k: (_ for _ in ()).throw(ImportError()) if n.startswith('curl_cffi') else real(n, *a, **k)
    try:
        for _ in range(6):
            try:
                U.yget('https://x')
            except Exception:
                pass
    finally:
        builtins.__import__ = real
    assert U._YH['off']
    print('price fallback tests ok')


if __name__ == '__main__':
    test_model()
    test_swing()
    test_robot()
    test_price_fallback()
