"""Offline test: fakes the internet and runs the updater on a copy of the data folder.
Run:  python scripts/test_update.py
"""
import json, os, shutil, sys, tempfile
from datetime import date, datetime, timedelta

HERE = os.path.dirname(__file__)
sys.path.insert(0, HERE)
import update  # noqa: E402
import psx as _PX  # noqa: E402


def _no_net(url, **kw):
    raise RuntimeError('offline test')


_PX.get = _no_net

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


def test_psx():
    """PSX robot: daily closes, company-page fallback, filings, big-move filter, the note, and no holdings in the files."""
    import psx as PX
    tmp = tempfile.mkdtemp()
    shutil.copy(os.path.join(PX.DATA, 'psx_companies.json'), tmp)
    PX.DATA = tmp
    today = date(2026, 12, 18)
    def ts(d):
        return int(datetime(*d, 10, 0).timestamp())
    page = ('<div class="quote__close">Rs.432.10</div><div>As of Fri, Dec 18, 2026 3:30 PM</div><table>'
            '<tr><td>Dec 17, 2026</td><td>Financial Results for the Half Year</td><td><a href="/download/document/271234.pdf">PDF</a></td></tr>'
            '<tr><td>Nov 2, 2026</td><td>Board Meeting</td><td><a href="/download/document/270001.pdf">PDF</a></td></tr></table>')
    calls = []
    def fake(url, xhr=False, **kw):
        calls.append(url)
        t = url.rsplit('/', 1)[1]
        if '/timeseries/eod/' in url:
            if t == 'LUCK':
                return json.dumps({'status': 1, 'data': [[ts((2026, 12, 18)), 450.0, 120000, 440], [ts((2026, 12, 17)), 420.0, 90000, 418]]})
            if t == 'MARI':
                return json.dumps({'status': 1, 'data': [[ts((2026, 12, 18)), 9999.0, 10, 1]]})
            if t == 'OGDC':
                raise RuntimeError('HTTP Error 403')
            return json.dumps({'status': 1, 'data': [[ts((2026, 12, 17)), 100.0, 5, 100], [ts((2026, 12, 18)), 100.5, 5, 100]]})
        if '/company/' in url:
            if t in ('LUCK', 'OGDC'):
                return page
            return '<html>nothing</html>'
        raise RuntimeError(url)
    # first run: builds the filings list quietly
    PX.save('psx_prices.json', {'prices': {'MARI': {'history': [['2026-12-17', 600.0, None]], 'last': 600.0, 'lastDate': '2026-12-17'}}})
    al, er, got, n = PX.run(today, fetch=fake, pause=0)
    pp = PX.load('psx_prices.json', {})['prices']
    assert pp['LUCK']['last'] == 450.0 and pp['LUCK']['lastDate'] == '2026-12-18', pp['LUCK']
    assert pp['OGDC']['last'] == 432.1 and pp['OGDC']['lastDate'] == '2026-12-18' and 'company page' in pp['OGDC']['source'], pp['OGDC']
    assert pp['MARI']['last'] == 600.0, 'a 16x jump must be held back'
    assert any('Held back' in e and 'MARI' in e for e in er), er
    assert any('LUCK up 7.1%' in a['text'] for a in al), al
    assert not any(a['key'].startswith('psxfil') for a in al), 'first run must not flood the note with old filings'
    f = PX.load('psx_filings.json', {})['filings']
    assert f['LUCK'][0]['id'] == '271234' and f['LUCK'][0]['url'].startswith('https://dps.psx.com.pk/download/document/'), f['LUCK']
    # second run: a new filing is flagged
    page2 = page.replace('<table>', '<table><tr><td>Dec 18, 2026</td><td>Material Information</td><td><a href="/download/document/271300.pdf">PDF</a></td></tr>')
    page = page2
    al, er, got, n = PX.run(today, fetch=fake, pause=0)
    new = [a for a in al if a['key'].startswith('psxfil')]
    assert len(new) == 2 and 'Material Information' in new[0]['text'], new
    body = PX.note_body(al, got, n, 'https://x.github.io/y/')
    assert 'Analysis, not financial advice.' in body and 'Material Information' in body
    for fn in ('psx_prices.json', 'psx_filings.json'):
        txt = open(os.path.join(tmp, fn)).read().lower()
        for bad in ('qty', 'quantity', 'shares', 'holding', 'cost', 'rda', 'akd'):
            assert bad not in txt, (fn, bad)
    # when the daily-close feed refuses the first 3 companies, the run switches to company pages for all
    def refuse(url, xhr=False, **kw):
        if '/timeseries/eod/' in url:
            refuse.n += 1
            raise RuntimeError('HTTP Error 403')
        return page
    refuse.n = 0
    al, er, got, n = PX.run(today, fetch=refuse, pause=0)
    assert refuse.n == 3 and any('Daily-close feed refused' in e for e in er), (refuse.n, got, er[:2])
    assert PX._pdate('19 Dec 2026') == '2026-12-19' and PX._pdate('Dec 9, 2026') == '2026-12-09'
    print(body)
    print('psx tests ok')


def test_insects():
    """Insect finder: Phase 3 and late Phase 2 trials run by the company, a pending device submission, the lead-sponsor check."""
    import insects as INS
    today = date(2026, 12, 20)
    def st(nct, ph, status, pcd, lead):
        return {'protocolSection': {'identificationModule': {'nctId': nct, 'briefTitle': 'Trial ' + nct},
                'statusModule': {'overallStatus': status, 'primaryCompletionDateStruct': {'date': pcd}},
                'designModule': {'phases': ph}, 'sponsorCollaboratorsModule': {'leadSponsor': {'name': lead}},
                'conditionsModule': {'conditions': ['X']}}}
    def fake(url, **kw):
        if 'clinicaltrials.gov' in url:
            if 'Opthea' in url:
                return json.dumps({'studies': [st('NCT1', ['PHASE3'], 'ACTIVE_NOT_RECRUITING', '2027-02', 'Opthea Limited'),
                                               st('NCT9', ['PHASE3'], 'RECRUITING', '2027-05', 'Big Pharma Inc')]})
            if 'Dimerix' in url:
                return json.dumps({'studies': [st('NCT2', ['PHASE2'], 'RECRUITING', '2027-04-30', 'Dimerix Bioscience Pty Ltd'),
                                               st('NCT3', ['PHASE2'], 'COMPLETED', '2024-01', 'Dimerix Bioscience Pty Ltd')]})
            if 'Imugene' in url:
                return json.dumps({'studies': [st('NCT4', ['PHASE3'], 'RECRUITING', '2028-01', 'Some University')]})
            return json.dumps({'studies': []})
        if '/header' in url:
            return json.dumps({'data': {'priceLast': 0.5, 'marketCap': 250000000}})
        raise RuntimeError('no')
    class U:
        http = staticmethod(fake)
        saved = {}
        @staticmethod
        def load(n, d):
            return {'companies.json': {'companies': [{'ticker': 'DXB', 'finance': [{'staff': -1.2, 'rnd': -6.5, 'admin': -0.8}],
                                                      'promises': [{'status': 'kept'}, {'status': 'kept'}, {'status': 'missed'}]}]}}.get(n, d)
        @staticmethod
        def save(n, o):
            U.saved[n] = o
        @staticmethod
        def log(*a):
            print(*a)
        @staticmethod
        def fetch_announcements(t):
            if t == 'EMV':
                return [{'date': '2026-09-01', 'headline': 'FDA 510(k) submission for emu lodged'}]
            if t == 'IMR':
                return [{'date': '2026-06-01', 'headline': 'FDA 510(k) submission'}, {'date': '2026-11-01', 'headline': 'FDA 510(k) clearance received'}]
            return []
    out = INS.run(U, today, pause=0)
    by = {r['t']: r for r in out['companies']}
    assert by['OPT']['candidate'] and [x['nct'] for x in by['OPT']['trials']] == ['NCT1'], by['OPT']
    assert by['DXB']['candidate'] and by['DXB']['trials'][0]['nct'] == 'NCT2', by['DXB']
    assert by['DXB']['checks']['staffShare'] == 0.14 and by['DXB']['checks']['promisesKept'] == 0.67, by['DXB']['checks']
    assert not by['IMU']['candidate'], 'a trial run by someone else must not count'
    assert by['EMV']['candidate'] and 'submission 2026-09-01' in by['EMV']['checks']['stageWhy'], by['EMV']
    assert not by['IMR']['candidate'], 'cleared since the submission'
    assert by['OPT']['quote'] == {'price': 0.5, 'mcap': 250.0, 'shares': 500.0}, by['OPT'].get('quote')
    assert out['companies'][0]['candidate'] and U.saved['insects.json']['candidates'] == 3, U.saved['insects.json']['candidates']
    print('insect tests ok')


def test_quarterly():
    """The robot finds 4C reports in announcements, reads them, skips activities-only reports, and keeps one row per quarter."""
    import quarterly as QT
    saved = {}
    class U:
        parse_4c = staticmethod(update.parse_4c)
        _after = staticmethod(update._after)
        _iso = staticmethod(update._iso)
        MARKIT_TOKEN = 'x'
        @staticmethod
        def load(n, d):
            return saved.get(n) or {'companies.json': {'companies': [{'ticker': 'DXB'}]}}.get(n, d)
        @staticmethod
        def save(n, o):
            saved[n] = o
        @staticmethod
        def log(*a):
            print(*a)
        @staticmethod
        def http(url, **kw):
            if '/companies/DXB/' in url:
                return json.dumps({'data': {'items': [
                    {'documentKey': 'd1', 'date': '2026-10-28T22:00:00Z', 'headline': 'Quarterly Activities and Cash Flow Report'},
                    {'documentKey': 'd2', 'date': '2026-10-28T22:05:00Z', 'headline': 'Investor Presentation - Quarterly Activities'},
                    {'documentKey': 'd3', 'date': '2026-07-29T22:00:00Z', 'headline': 'Appendix 4C - Quarterly'},
                    {'documentKey': 'd4', 'date': '2026-07-20T22:00:00Z', 'headline': 'Quarterly Activities Report'}]}})
            return json.dumps({'data': {'items': []}})
        @staticmethod
        def fetch_announcements(t):
            return []
        @staticmethod
        def read_pdf_text(url):
            if '/d1' in url:
                return 'Activities: research and development up 12. The Company expects to complete enrolment of the ACTION3 trial in Q2 CY2027. More text.\n' + SAMPLE_4C
            if '/d3' in url:
                return SAMPLE_4C.replace('30 September 2026', '30 June 2026').replace('41,236', '49,186').replace('(7,950)', '(6,100)')
            return 'Narrative only, no tables.'
    out = QT.run(U, date(2026, 12, 20), pause=0)
    rows = out['companies']['DXB']
    assert [r['period'] for r in rows] == ['2026-06-30', '2026-09-30'], rows
    assert rows[1]['rnd'] == 6.512 and rows[1]['staff'] == 1.204 and rows[1]['cash'] == 41.236 and rows[1]['opcf'] == -7.95, rows[1]
    assert rows[0]['cash'] == 49.186 and rows[0]['opcf'] == -6.1, rows[0]
    assert 'd2' not in out['done'], 'presentations are not opened'
    pr = out['promises']['DXB']
    assert len(pr) == 1 and pr[0]['due'] == '2027-06-30' and pr[0]['status'] == 'open', pr
    out2 = QT.run(U, date(2026, 12, 21), pause=0)
    assert len(out2['companies']['DXB']) == 2
    print('quarterly tests ok')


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
    import model as M
    co = {'animal': 'snake', 'sleeve': 'watch', 'horizon': '2029-12-31', 'scenarios': [{'prob': 1, 'value': 2.0}]}
    cfgm = {'sleeves': {'watch': {'targetReturn': 0.15}}, 'rules': {'sellFloorReturn': 0.05}, 'gates': {}}
    try:
        assert M.evaluate(co, 0.4, cfgm, date(2026, 12, 14))['signal'] == 'Cheap — excluded animal'
        assert M.evaluate(dict(co, animal='monkey', researchVerdict='skip'), 0.4, cfgm, date(2026, 12, 14))['signal'] == 'Cheap — research says skip'
    except TypeError:
        pass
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
    su = SW.setups(ind, s, True, {'idx100': True})
    assert not [z for z in SW.setups(ind, s, True, {}) if z['type'] != 'dip'], 'swing setups only for ASX 100'
    su = [z for z in su if z['type'] == 'pullback']
    assert su, su
    x = su[0]
    assert x['stop'] < x['entry'] < x['target'] and abs((x['target'] - x['entry']) - 2 * (x['entry'] - x['stop'])) < 0.03, x
    assert x['atRisk'] <= 500 + 1e-6 and x['value'] <= 50000 * 0.40 + x['entry'], x
    half = [z for z in SW.setups(ind, s, False, {'idx100': True}) if z['type'] == 'pullback'][0]
    assert half['shares'] <= x['shares'] // 2 + 1, (half['shares'], x['shares'])
    # breakout: flat range then a high-volume close above the 55-day high
    rows = [['f%03d' % i, 10, 10.1, 9.9, 10 + (0.05 if i % 2 else -0.05), 100000] for i in range(250)]
    rows.append(['brk', 10.1, 10.6, 10.05, 10.5, 400000])
    brk_rows = list(rows)
    b = SW.setups(SW.indicators(rows), s, True, {'idx100': True})
    assert any(z['type'] == 'breakout' and z['trail'] for z in b), b
    # liquidity filter
    assert SW.setups(SW.indicators(rows), SW.cfg_swing({'swing': {'minTurnover': 10 ** 9}}), True) == []
    assert SW.rnd(1.2345, up=False) == 1.23 and SW.rnd(1.2345) == 1.235
    # dip (rules v3): a flat-then-falling stock is below its 200-day average and at a 52-week low -> skipped
    flat = [['q%03d' % i, 20, 20.2, 19.8, 20, 500000] for i in range(250)]
    px = 20.0
    for i in range(5):
        px *= 0.979
        flat.append(['dd%d' % i, px, px * 1.005, px * 0.99, px, 900000])
    flat.append(['up', px, px * 1.012, px * 0.998, px * 1.01, 900000])
    knife = SW.indicators(flat)
    assert knife['chg5Min4'] < -0.08
    assert not [z for z in SW.setups(knife, s, True, {'idx100': True}) if z['type'] == 'dip'], 'falling knife skipped'
    assert [z for z in SW.setups(knife, s, True, {'idx100': True, 'mkt5': -0.06}) if z['type'] == 'dip'], 'allowed when the whole market fell'
    # an uptrending ASX 100 share that drops ~10% in 5 days qualifies
    rows, px = [], 10.0
    for i in range(250):
        px *= 1.003
        rows.append(['u%03d' % i, px, px * 1.01, px * 0.99, px, 500000])
    for i in range(5):
        px *= 0.979
        rows.append(['dd%d' % i, px, px * 1.005, px * 0.99, px, 900000])
    falling = SW.indicators(rows)
    assert falling['chg5'] < -0.08 and falling['c'] > falling['sma200'], falling
    assert not [z for z in SW.setups(falling, s, True, {'idx100': True}) if z['type'] == 'dip'], 'still falling: wait for an up close'
    assert SW.dip_armed(falling, s, {'idx100': True})
    rows.append(['up', px, px * 1.012, px * 0.998, px * 1.01, 900000])     # first up close -> buy signal
    ind = SW.indicators(rows)
    d = [z for z in SW.setups(ind, s, True, {'idx100': True, 'sector': 'materials'}) if z['type'] == 'dip']
    assert d, 'dip expected'
    d = d[0]
    sp = 1 - d['stop'] / d['entry']
    assert 0.05 - 0.002 <= sp <= 0.12 and abs(sp * 100 - d['stopPct']) < 0.3, d
    assert abs(d['target'] / d['entry'] - 1 - max(0.05, sp)) < 0.003 and abs(d['stretch'] / d['entry'] - 1 - max(0.10, 2 * sp)) < 0.003, d
    # bounced too far (more than 4% above the low) -> no signal
    far = rows[:-1] + [['up', px, px * 1.06, px, px * 1.05, 900000]]
    assert not [z for z in SW.setups(SW.indicators(far), s, True, {'idx100': True}) if z['type'] == 'dip']
    assert 5000 <= d['value'] <= 20000 and (abs(d['atRisk'] - 800) < d['entry'] + 1 or d['value'] in (5000, 20000)), d
    assert d['sector'] == 'materials' and not d['newsCheck'], d
    weak = [z for z in SW.setups(ind, s, False, {'idx100': True}) if z['type'] == 'dip'][0]
    assert weak['atRisk'] <= 400 + weak['entry'] and weak['value'] <= 10000, weak
    assert not [z for z in SW.setups(SW.indicators(brk_rows), s, False, {'idx100': True}) if z['type'] == 'breakout'], 'no breakouts in a weak market'
    assert SW.fee(10000) == 3 and abs(SW.fee(50000) - 5) < 1e-9
    assert not [z for z in SW.setups(ind, s, True, {}) if z['type'] == 'dip'], 'dip only for ASX 100 / ETFs'
    assert [z for z in SW.setups(ind, s, True, {'etf': True}) if z['type'] == 'dip']
    # funds with US shares are never a dip buy
    assert not [z for z in SW.setups(ind, s, True, {'etf': True, 'name': 'iShares S&P 500 ETF'}) if z['type'] == 'dip']
    assert not [z for z in SW.setups(ind, s, True, {'etf': True, 'name': 'X', 'usExposure': True}) if z['type'] == 'dip']
    # rules v3: old saved configs move to the 20-day hold; a deliberate value after the change is kept
    assert SW.cfg_swing({'swing': {'dipDays': 63, 'dipRulesV': 2}})['dipDays'] == 20
    assert SW.cfg_swing({'swing': {'dipRulesV': 3}})['dipRulesV'] == 4
    assert SW.cfg_swing({'swing': {'dipDays': 40, 'dipRulesV': 3}})['dipDays'] == 40
    print('swing tests ok')


def test_robot():
    import tempfile
    import update as U
    from datetime import date as D, timedelta
    U.DATA = tempfile.mkdtemp()
    cfg = {'portfolio': {'capital': 50000}, 'swing': {'capital': 20000, 'dipPot': 30000, 'dipSize': 15000, 'dipMaxOpen': 3, 'maxOpen': 2}}
    setup = {'t': 'JHX', 'type': 'dip', 'entry': 20.0, 'stop': 18.4, 'target': 21.0, 'stretch': 22.0, 'shares': 500, 'tooSmall': False, 'why': 'dip'}
    run = lambda d, q, su=(), m=100: U.swing_robot(cfg, {'scanDay': d.isoformat(), 'quotes': q, 'setups': list(su), 'market': {'c': m}}, d)
    # day 1: setup found at the close -> nothing bought yet; day 2: bought at the open
    assert run(D(2027, 1, 4), {'JHX': {'c': 20.0}}, [setup]) == []
    a = run(D(2027, 1, 5), {'JHX': {'o': 19.9, 'c': 20.1}})
    rb = U.load('swing_robot.json', {})
    assert rb['open'] and rb['open'][0]['entry'] == 19.9 and rb['open'][0]['shares'] == 500 and 'BUY 500 JHX' in a[0]['text'], (rb, a)
    assert abs(rb['open'][0]['stop'] - 18.3) < 0.011, rb['open'][0]          # stop re-based on the fill (same %)
    assert abs(rb['pots']['dip']['cash'] - (30000 - 500 * 19.9 - 3)) < 0.01, rb['pots']
    # +5%: half sold, stop moves to entry; same day again does nothing
    run(D(2027, 1, 6), {'JHX': {'c': 21.0}})
    assert run(D(2027, 1, 6), {'JHX': {'c': 21.0}}) == []
    rb = U.load('swing_robot.json', {})
    assert rb['open'][0]['shares'] == 250 and rb['open'][0]['stop'] == 19.9 and rb['open'][0]['half'], rb['open']
    # back to entry: rest stopped out at entry
    run(D(2027, 1, 7), {'JHX': {'c': 19.85}}, m=99)
    rb = U.load('swing_robot.json', {})
    sells = [t for t in rb['trades'] if t['side'] == 'sell']
    assert not rb['open'] and len(sells) == 2 and sells[0]['gain'] > 0, rb
    # capital added: cash split 40/60, history kept
    cfg['portfolio']['capital'] = 60000
    run(D(2027, 1, 8), {'JHX': {'c': 19.9}}, m=99)
    rb = U.load('swing_robot.json', {})
    assert rb['capital'] == 60000 and len(rb['history']) == 5 and rb['start'] == '2027-01-04', rb
    cfg['portfolio']['capital'] = 50000
    # don't chase: opens more than 2% above the signal close -> skipped
    U.DATA = tempfile.mkdtemp()
    run(D(2027, 1, 4), {'JHX': {'c': 20.0}}, [setup])
    a = run(D(2027, 1, 5), {'JHX': {'o': 20.6, 'c': 20.7}})
    assert not U.load('swing_robot.json', {})['open'] and "don't-chase" in a[0]['text'], a
    # one dip per sector, and the 4% total-risk cap (A$2,000 at A$50k)
    U.DATA = tempfile.mkdtemp()
    a1 = dict(setup, t='PLS', sector='materials', entry=2.4, stop=2.2, target=2.52, stretch=2.64, shares=4000)
    a2 = dict(setup, t='MIN', sector='materials', entry=30.0, stop=27.6, target=31.5, stretch=33.0, shares=300)
    a3 = dict(setup, t='WOW', sector='staples', entry=30.0, stop=27.6, target=31.5, stretch=33.0, shares=300)
    a4 = dict(setup, t='TLS', sector='telecom', entry=4.0, stop=3.68, target=4.2, stretch=4.4, shares=3000)
    q = {'PLS': {'c': 2.4}, 'MIN': {'c': 30.0}, 'WOW': {'c': 30.0}, 'TLS': {'c': 4.0}}
    run(D(2027, 1, 4), q, [a1, a2, a3, a4])
    run(D(2027, 1, 5), q)
    op = U.load('swing_robot.json', {})['open']
    assert sorted(p['t'] for p in op) == ['PLS', 'TLS', 'WOW'][:len(op)] and 'MIN' not in [p['t'] for p in op], op
    heat = sum(p['shares'] * (p['entry'] - p['stop']) for p in op)
    assert heat <= 2000 + 1e-6, heat
    # breakout runner: after half at 2R the stop trails 3 x ATR under the highest close, no time limit
    U.DATA = tempfile.mkdtemp()
    br = {'t': 'CAR', 'type': 'breakout', 'entry': 30.0, 'limit': 30.2, 'stop': 28.0, 'target': 34.0, 'shares': 300, 'tooSmall': False, 'why': 'b', 'trail': True}
    run(D(2027, 1, 4), {'CAR': {'c': 30.0, 'atr': 0.6}}, [br])
    day = D(2027, 1, 4)
    for px in [30.0, 34.5] + [35 + i * 0.2 for i in range(25)]:
        day += timedelta(days=1)
        run(day, {'CAR': {'o': px, 'c': px, 'atr': 0.6}})
    pos = U.load('swing_robot.json', {})['open'][0]
    assert pos['half'] and abs(pos['stop'] - (pos['hi'] - 1.8)) < 0.011 and pos['days'] > 15, pos
    # drawdown pause: equity 10% below peak -> no new trades
    U.DATA = tempfile.mkdtemp()
    big = dict(setup, t='XYZ', entry=10.0, stop=5.0, target=11, stretch=12, shares=1500)
    run(D(2027, 1, 4), {'XYZ': {'c': 10.0}}, [big])
    cfg['swing']['heatPct'] = 100
    run(D(2027, 1, 5), {'XYZ': {'o': 10.0, 'c': 10.0}})
    a = run(D(2027, 1, 6), {'XYZ': {'c': 5.5}, 'ABC': {'c': 10}}, [dict(setup, t='ABC', entry=10, stop=9.2, target=10.5, stretch=11, shares=500)])
    rb = U.load('swing_robot.json', {})
    run(D(2027, 1, 7), {'ABC': {'o': 10, 'c': 10}})
    assert rb.get('pausedUntil') and not [p for p in U.load('swing_robot.json', {})['open'] if p['t'] == 'ABC'], rb
    cfg['swing'].pop('heatPct')
    # dip held below +5% is sold at the 20-day limit
    U.DATA = tempfile.mkdtemp()
    d0 = D(2027, 2, 1)
    run(d0, {'JHX': {'c': 20.0}}, [setup])
    day, n, sold_at, bought = d0, 0, None, False
    while n < 40 and sold_at is None:
        day += timedelta(days=1)
        if day.weekday() >= 5:
            continue
        n += 1
        run(day, {'JHX': {'o': 20.0, 'c': 20.4}})
        op = U.load('swing_robot.json', {})['open']
        bought = bought or bool(op)
        if bought and not op:
            sold_at = n - 1
    assert sold_at == 20, sold_at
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
    assert SW.dip_armed(ind, s, {'idx100': True}), 'dip armed from own history (waits for an up close)'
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


def test_entry_checks():
    import swing as SW
    import update as U
    from datetime import date as D, timedelta
    s = SW.cfg_swing({})
    today = D(2027, 2, 1)
    ago = lambda n: (today - timedelta(days=n)).isoformat()
    def feed(items):
        U.fetch_announcements = lambda t: [{'date': d, 'headline': h, 'sensitive': sens} for d, h, sens in items]
    feed([(ago(2), 'Guidance downgrade', True), (ago(60), 'Half Year Results', True)])
    assert 'price-sensitive' in U.entry_checks({'t': 'X', 'type': 'dip'}, today, s).get('skip', '')
    assert not U.entry_checks({'t': 'X', 'type': 'pullback'}, today, s).get('skip'), 'swing setups only flagged for news'
    feed([(ago(170), 'Appendix 4E and Annual Report', True)])
    assert 'results likely' in U.entry_checks({'t': 'X', 'type': 'dip'}, today, s).get('skip', '')
    feed([(ago(60), 'FY26 Results Presentation', True), (ago(30), 'Results of Meeting', False)])
    r = U.entry_checks({'t': 'X', 'type': 'dip'}, today, s)
    assert not r.get('skip') and r['nextResults'] == (today - timedelta(days=60) + timedelta(days=182)).isoformat(), r
    print('entry check tests ok')


def test_preopen_empty():
    import tempfile
    from datetime import date as D, datetime as DT
    import update as U, preopen as PO
    U.DATA = tempfile.mkdtemp()
    U.save('swing.json', {'scanDay': '2026-12-11', 'quotes': {}, 'setups': []})
    items, out = PO.run(U, D(2026, 12, 14), DT(2026, 12, 14, 7, 25))
    body = PO.email_body(out, 'https://x/')
    assert items == [] and out and 'Nothing to do' in body and 'no prices' in body, body
    print('empty preopen tests ok')


def test_preopen():
    import tempfile, json as J
    from datetime import date as D, datetime as DT
    import update as U, preopen as PO
    U.DATA = tempfile.mkdtemp()
    moves = {'^GSPC': (100, 101), 'AUDUSD=X': (0.66, 0.66), 'LIT': (10, 9.5), 'JHX': (25.0, 26.0), 'GC=F': (2000, 2000)}
    def fake_yget(url):
        sym = url.split('/chart/')[1].split('?')[0]
        if sym not in moves:
            raise ValueError('no')
        a, b = moves[sym]
        # Real Yahoo shape: dated bars, and the last bar's close carries float noise vs regularMarketPrice
        return J.dumps({'chart': {'result': [{'meta': {'regularMarketPrice': b, 'regularMarketTime': 1797451200, 'gmtoffset': -18000},
                                              'timestamp': [1797345000, 1797431400],
                                              'indicators': {'quote': [{'close': [a, b + 0.0000977]}]}}]}})
    U.yget = fake_yget
    U.fetch_announcements = lambda t: [{'headline': 'Trading halt', 'sensitive': True, 'at': '2026-12-14T09:30:00+11:00'}] if t == 'PLS' else []
    U.save('universe.json', {'stocks': [{'t': 'PLS', 'name': 'PLS Group', 'fn': 'New Battery Elements lithium'}, {'t': 'JHX', 'name': 'James Hardie'},
                                        {'t': 'CBA', 'name': 'CBA', 'fn': 'Banks'}, {'t': 'WOW', 'name': 'Woolworths'}, {'t': 'BXB', 'name': 'Brambles'}]})
    U.save('swing.json', {'scanDay': '2026-12-11', 'quotes': {'PLS': {'c': 2.40, 'atr': 0.09}, 'JHX': {'c': 38.42, 'atr': 0.9}, 'CBA': {'c': 161, 'atr': 2},
                                                            'WOW': {'c': 30, 'atr': 0.5}, 'BXB': {'c': 20, 'atr': 0.3}},
                          'setups': [{'t': 'PLS', 'type': 'dip', 'why': 'Dip', 'entry': 2.40, 'limit': 2.40, 'stop': 2.205, 'target': 2.52, 'shares': 4000},
                                     {'t': 'JHX', 'type': 'dip', 'why': 'Dip', 'entry': 38.42, 'limit': 38.42, 'stop': 35.95, 'target': 40.9, 'shares': 160},
                                     {'t': 'BXB', 'type': 'pullback', 'why': 'P', 'entry': 20, 'limit': 20.1, 'stop': 19.4, 'target': 21.2, 'shares': 800}]})
    U.save('swing_watch.json', {'trades': [
        {'t': 'JHX', 'status': 'plan', 'kind': 'dip', 'limit': 38.42, 'stop': 35.95, 'target': 40.9, 'planned': '2026-12-11'},
        {'t': 'PLS', 'status': 'plan', 'kind': 'dip', 'limit': 2.40, 'stop': 2.205, 'target': 2.52, 'planned': '2026-12-11'},
        {'t': 'CBA', 'status': 'held', 'stop': 150, 'target': 160, 'entry': 152, 'timeStop': '2027-01-10'},
        {'t': 'WOW', 'status': 'held', 'kind': 'dip', 'stop': 28, 'target': 31.5, 'entry': 29.5, 'timeStop': '2026-12-14'}]})
    items, out = PO.run(U, D(2026, 12, 14), DT(2026, 12, 14, 7, 25))
    o = {x['t']: x for x in out['orders']}
    assert o['JHX']['act'] == 'buy' and o['JHX']['limit'] == 38.42 and o['JHX']['qty'] == 160 and 'probably won' in o['JHX']['note'], o['JHX']
    assert o['PLS']['act'] == 'skip' and 'Price-sensitive' in o['PLS']['note'], o['PLS']
    assert o['CBA']['act'] == 'sell-half' and 'cancel the stop' in o['CBA']['note'] and 'A$152' in o['CBA']['note'], o['CBA']
    assert o['WOW']['act'] == 'sell-all' and 'Time limit' in o['WOW']['note'], o['WOW']
    assert o['BXB']['act'] == 'buy' and o['BXB'].get('rule') and o['BXB']['qty'] > 0, o['BXB']
    body = PO.email_body(out, 'https://x/')
    assert 'Buy → Limit → A$38.42 → 160 shares → Good for day' in body and 'SELL HALF CBA' in body and 'do not buy today' in body, body
    print(body)
    print('preopen tests ok')


def test_rule_buys():
    """20 Dec 2026: setups that pass every rule become your BUY orders (real 18 Dec scan: STO dip, TNE/AMP pullbacks; TTX held)."""
    import tempfile
    from datetime import date as D, datetime as DT
    import update as U, preopen as PO
    U.DATA = tempfile.mkdtemp()
    U.yget = lambda url: (_ for _ in ()).throw(ValueError('offline'))
    U.STOOQ_KEY = None
    U.fetch_announcements = lambda t: []
    U.save('universe.json', {'stocks': [{'t': 'STO', 'name': 'Santos', 'sector': 'energy'}, {'t': 'TNE', 'name': 'Technology One', 'sector': 'it'},
                                        {'t': 'AMP', 'name': 'AMP', 'sector': 'financials'}, {'t': 'WDS', 'name': 'Woodside', 'sector': 'energy'}]})
    scan = {'scanDay': '2026-12-18', 'market': {'up': False, 'c': 109.08, 'sma200': 109.61},
            'quotes': {'STO': {'c': 9.2, 'atr': 0.3}, 'TNE': {'c': 30.57, 'atr': 0.9}, 'AMP': {'c': 2.04, 'atr': 0.05}},
            'setups': [{'t': 'TNE', 'type': 'pullback', 'why': 'Pullback', 'entry': 30.57, 'limit': 30.57, 'stop': 28.7, 'target': 34.31, 'shares': 132},
                       {'t': 'STO', 'type': 'dip', 'why': 'Dip: fell 9.9%', 'entry': 9.2, 'stop': 8.35, 'target': 10.05, 'shares': 542},
                       {'t': 'AMP', 'type': 'pullback', 'why': 'Pullback', 'entry': 2.04, 'limit': 2.08, 'stop': 1.915, 'target': 2.29, 'shares': 1999}]}
    U.save('swing.json', scan)
    ttx = {'t': 'TTX', 'status': 'held', 'kind': 'swing', 'entry': 5.1, 'stop': 4.2, 'target': 10.6, 'timeStop': '2027-09-30'}
    # A) A$585 of risk left: the dip comes first and fits (542 x 0.85 = A$461); the others wait (one a morning)
    U.save('swing_watch.json', {'riskLeft': 585, 'pause': None, 'trades': [ttx]})
    _, out = PO.run(U, D(2026, 12, 21), DT(2026, 12, 21, 6, 25))
    buys = [o for o in out['orders'] if o.get('rule')]
    assert [b['t'] for b in buys] == ['STO'] and buys[0]['qty'] == 542 and buys[0]['risk'] <= 585, buys
    sk = {x['t']: x['why'] for x in out['skipped']}
    assert 'one new trade' in sk['TNE'] and 'one new trade' in sk['AMP'], sk
    body = PO.email_body(out, 'https://x/')
    assert '1 order to place' in body and 'BUY STO — dip' in body and '542 shares' in body and 'A$10.05' in body and 'A$10.90' in body and 'Stop** → **A$8.35' in body and 'TTX' in body, body
    # B) only A$200 left: the dip is cut below the minimum size -> skipped with the reason; nothing to buy
    U.save('swing_watch.json', {'riskLeft': 200, 'trades': [ttx]})
    _, out = PO.run(U, D(2026, 12, 21), DT(2026, 12, 21, 6, 25))
    assert not [o for o in out['orders'] if o.get('rule')], out['orders']
    assert 'risk budget' in {x['t']: x['why'] for x in out['skipped']}['STO']
    # C) a dip already open in energy (WDS): STO skipped for the sector, TNE (pullback) is bought instead
    U.save('swing_watch.json', {'riskLeft': 1500, 'trades': [{'t': 'WDS', 'status': 'held', 'kind': 'dip', 'entry': 30, 'stop': 28}]})
    _, out = PO.run(U, D(2026, 12, 21), DT(2026, 12, 21, 6, 25))
    assert [o['t'] for o in out['orders'] if o.get('rule')] == ['TNE'], out['orders']
    assert 'sector' in {x['t']: x['why'] for x in out['skipped']}['STO']
    # D) pause in force: nothing bought
    U.save('swing_watch.json', {'riskLeft': 1500, 'pause': '3 losses in a row — one-week pause', 'trades': []})
    _, out = PO.run(U, D(2026, 12, 21), DT(2026, 12, 21, 6, 25))
    assert not [o for o in out['orders'] if o.get('rule')] and all('pause' in x['why'] for x in out['skipped'])
    # E) v5 (20 Dec 2026): a breakout that passes every rule is NOT ordered for you (the robot still paper-trades it)
    scan2 = dict(scan, setups=[{'t': 'AMP', 'type': 'breakout', 'why': 'Breakout', 'entry': 2.04, 'limit': 2.08, 'stop': 1.915, 'target': 2.29, 'shares': 1999}])
    U.save('swing.json', scan2)
    U.save('swing_watch.json', {'riskLeft': 1500, 'pause': False, 'trades': []})
    _, out = PO.run(U, D(2026, 12, 21), DT(2026, 12, 21, 6, 25))
    assert not [o for o in out['orders'] if o.get('rule')], out['orders']
    assert 'breakouts are off' in {x['t']: x['why'] for x in out['skipped']}['AMP'], out['skipped']
    U.save('swing.json', scan)
    print(body)
    print('rule buy tests ok')


def test_psx():
    """PSX robot: daily closes, company-page fallback, filings, big-move filter, the note, and no holdings in the files."""
    import psx as PX
    tmp = tempfile.mkdtemp()
    shutil.copy(os.path.join(PX.DATA, 'psx_companies.json'), tmp)
    PX.DATA = tmp
    today = date(2026, 12, 18)
    def ts(d):
        return int(datetime(*d, 10, 0).timestamp())
    page = ('<div class="quote__close">Rs.432.10</div><div>As of Fri, Dec 18, 2026 3:30 PM</div><table>'
            '<tr><td>Dec 17, 2026</td><td>Financial Results for the Half Year</td><td><a href="/download/document/271234.pdf">PDF</a></td></tr>'
            '<tr><td>Nov 2, 2026</td><td>Board Meeting</td><td><a href="/download/document/270001.pdf">PDF</a></td></tr></table>')
    calls = []
    def fake(url, xhr=False, **kw):
        calls.append(url)
        t = url.rsplit('/', 1)[1]
        if '/timeseries/eod/' in url:
            if t == 'LUCK':
                return json.dumps({'status': 1, 'data': [[ts((2026, 12, 18)), 450.0, 120000, 440], [ts((2026, 12, 17)), 420.0, 90000, 418]]})
            if t == 'MARI':
                return json.dumps({'status': 1, 'data': [[ts((2026, 12, 18)), 9999.0, 10, 1]]})
            if t == 'OGDC':
                raise RuntimeError('HTTP Error 403')
            return json.dumps({'status': 1, 'data': [[ts((2026, 12, 17)), 100.0, 5, 100], [ts((2026, 12, 18)), 100.5, 5, 100]]})
        if '/company/' in url:
            if t in ('LUCK', 'OGDC'):
                return page
            return '<html>nothing</html>'
        raise RuntimeError(url)
    # first run: builds the filings list quietly
    PX.save('psx_prices.json', {'prices': {'MARI': {'history': [['2026-12-17', 600.0, None]], 'last': 600.0, 'lastDate': '2026-12-17'}}})
    al, er, got, n = PX.run(today, fetch=fake, pause=0)
    pp = PX.load('psx_prices.json', {})['prices']
    assert pp['LUCK']['last'] == 450.0 and pp['LUCK']['lastDate'] == '2026-12-18', pp['LUCK']
    assert pp['OGDC']['last'] == 432.1 and pp['OGDC']['lastDate'] == '2026-12-18' and 'company page' in pp['OGDC']['source'], pp['OGDC']
    assert pp['MARI']['last'] == 600.0, 'a 16x jump must be held back'
    assert any('Held back' in e and 'MARI' in e for e in er), er
    assert any('LUCK up 7.1%' in a['text'] for a in al), al
    assert not any(a['key'].startswith('psxfil') for a in al), 'first run must not flood the note with old filings'
    f = PX.load('psx_filings.json', {})['filings']
    assert f['LUCK'][0]['id'] == '271234' and f['LUCK'][0]['url'].startswith('https://dps.psx.com.pk/download/document/'), f['LUCK']
    # second run: a new filing is flagged
    page2 = page.replace('<table>', '<table><tr><td>Dec 18, 2026</td><td>Material Information</td><td><a href="/download/document/271300.pdf">PDF</a></td></tr>')
    page = page2
    al, er, got, n = PX.run(today, fetch=fake, pause=0)
    new = [a for a in al if a['key'].startswith('psxfil')]
    assert len(new) == 2 and 'Material Information' in new[0]['text'], new
    body = PX.note_body(al, got, n, 'https://x.github.io/y/')
    assert 'Analysis, not financial advice.' in body and 'Material Information' in body
    for fn in ('psx_prices.json', 'psx_filings.json'):
        txt = open(os.path.join(tmp, fn)).read().lower()
        for bad in ('qty', 'quantity', 'shares', 'holding', 'cost', 'rda', 'akd'):
            assert bad not in txt, (fn, bad)
    # when the daily-close feed refuses the first 3 companies, the run switches to company pages for all
    def refuse(url, xhr=False, **kw):
        if '/timeseries/eod/' in url:
            refuse.n += 1
            raise RuntimeError('HTTP Error 403')
        return page
    refuse.n = 0
    al, er, got, n = PX.run(today, fetch=refuse, pause=0)
    assert refuse.n == 3 and any('Daily-close feed refused' in e for e in er), (refuse.n, got, er[:2])
    assert PX._pdate('19 Dec 2026') == '2026-12-19' and PX._pdate('Dec 9, 2026') == '2026-12-09'
    print(body)
    print('psx tests ok')


def test_insects():
    """Insect finder: Phase 3 and late Phase 2 trials run by the company, a pending device submission, the lead-sponsor check."""
    import insects as INS
    today = date(2026, 12, 20)
    def st(nct, ph, status, pcd, lead):
        return {'protocolSection': {'identificationModule': {'nctId': nct, 'briefTitle': 'Trial ' + nct},
                'statusModule': {'overallStatus': status, 'primaryCompletionDateStruct': {'date': pcd}},
                'designModule': {'phases': ph}, 'sponsorCollaboratorsModule': {'leadSponsor': {'name': lead}},
                'conditionsModule': {'conditions': ['X']}}}
    def fake(url, **kw):
        if 'clinicaltrials.gov' in url:
            if 'Opthea' in url:
                return json.dumps({'studies': [st('NCT1', ['PHASE3'], 'ACTIVE_NOT_RECRUITING', '2027-02', 'Opthea Limited'),
                                               st('NCT9', ['PHASE3'], 'RECRUITING', '2027-05', 'Big Pharma Inc')]})
            if 'Dimerix' in url:
                return json.dumps({'studies': [st('NCT2', ['PHASE2'], 'RECRUITING', '2027-04-30', 'Dimerix Bioscience Pty Ltd'),
                                               st('NCT3', ['PHASE2'], 'COMPLETED', '2024-01', 'Dimerix Bioscience Pty Ltd')]})
            if 'Imugene' in url:
                return json.dumps({'studies': [st('NCT4', ['PHASE3'], 'RECRUITING', '2028-01', 'Some University')]})
            return json.dumps({'studies': []})
        if '/header' in url:
            return json.dumps({'data': {'priceLast': 0.5, 'marketCap': 250000000}})
        raise RuntimeError('no')
    class U:
        http = staticmethod(fake)
        saved = {}
        @staticmethod
        def load(n, d):
            return {'companies.json': {'companies': [{'ticker': 'DXB', 'finance': [{'staff': -1.2, 'rnd': -6.5, 'admin': -0.8}],
                                                      'promises': [{'status': 'kept'}, {'status': 'kept'}, {'status': 'missed'}]}]}}.get(n, d)
        @staticmethod
        def save(n, o):
            U.saved[n] = o
        @staticmethod
        def log(*a):
            print(*a)
        @staticmethod
        def fetch_announcements(t):
            if t == 'EMV':
                return [{'date': '2026-09-01', 'headline': 'FDA 510(k) submission for emu lodged'}]
            if t == 'IMR':
                return [{'date': '2026-06-01', 'headline': 'FDA 510(k) submission'}, {'date': '2026-11-01', 'headline': 'FDA 510(k) clearance received'}]
            return []
    out = INS.run(U, today, pause=0)
    by = {r['t']: r for r in out['companies']}
    assert by['OPT']['candidate'] and [x['nct'] for x in by['OPT']['trials']] == ['NCT1'], by['OPT']
    assert by['DXB']['candidate'] and by['DXB']['trials'][0]['nct'] == 'NCT2', by['DXB']
    assert by['DXB']['checks']['staffShare'] == 0.14 and by['DXB']['checks']['promisesKept'] == 0.67, by['DXB']['checks']
    assert not by['IMU']['candidate'], 'a trial run by someone else must not count'
    assert by['EMV']['candidate'] and 'submission 2026-09-01' in by['EMV']['checks']['stageWhy'], by['EMV']
    assert not by['IMR']['candidate'], 'cleared since the submission'
    assert by['OPT']['quote'] == {'price': 0.5, 'mcap': 250.0, 'shares': 500.0}, by['OPT'].get('quote')
    assert out['companies'][0]['candidate'] and U.saved['insects.json']['candidates'] == 3, U.saved['insects.json']['candidates']
    print('insect tests ok')


def test_quarterly():
    """The robot finds 4C reports in announcements, reads them, skips activities-only reports, and keeps one row per quarter."""
    import quarterly as QT
    saved = {}
    class U:
        parse_4c = staticmethod(update.parse_4c)
        _after = staticmethod(update._after)
        _iso = staticmethod(update._iso)
        MARKIT_TOKEN = 'x'
        @staticmethod
        def load(n, d):
            return saved.get(n) or {'companies.json': {'companies': [{'ticker': 'DXB'}]}}.get(n, d)
        @staticmethod
        def save(n, o):
            saved[n] = o
        @staticmethod
        def log(*a):
            print(*a)
        @staticmethod
        def http(url, **kw):
            if '/companies/DXB/' in url:
                return json.dumps({'data': {'items': [
                    {'documentKey': 'd1', 'date': '2026-10-28T22:00:00Z', 'headline': 'Quarterly Activities and Cash Flow Report'},
                    {'documentKey': 'd2', 'date': '2026-10-28T22:05:00Z', 'headline': 'Investor Presentation - Quarterly Activities'},
                    {'documentKey': 'd3', 'date': '2026-07-29T22:00:00Z', 'headline': 'Appendix 4C - Quarterly'},
                    {'documentKey': 'd4', 'date': '2026-07-20T22:00:00Z', 'headline': 'Quarterly Activities Report'}]}})
            return json.dumps({'data': {'items': []}})
        @staticmethod
        def fetch_announcements(t):
            return []
        @staticmethod
        def read_pdf_text(url):
            if '/d1' in url:
                return 'Activities: research and development up 12. The Company expects to complete enrolment of the ACTION3 trial in Q2 CY2027. More text.\n' + SAMPLE_4C
            if '/d3' in url:
                return SAMPLE_4C.replace('30 September 2026', '30 June 2026').replace('41,236', '49,186').replace('(7,950)', '(6,100)')
            return 'Narrative only, no tables.'
    out = QT.run(U, date(2026, 12, 20), pause=0)
    rows = out['companies']['DXB']
    assert [r['period'] for r in rows] == ['2026-06-30', '2026-09-30'], rows
    assert rows[1]['rnd'] == 6.512 and rows[1]['staff'] == 1.204 and rows[1]['cash'] == 41.236 and rows[1]['opcf'] == -7.95, rows[1]
    assert rows[0]['cash'] == 49.186 and rows[0]['opcf'] == -6.1, rows[0]
    assert 'd2' not in out['done'], 'presentations are not opened'
    pr = out['promises']['DXB']
    assert len(pr) == 1 and pr[0]['due'] == '2027-06-30' and pr[0]['status'] == 'open', pr
    out2 = QT.run(U, date(2026, 12, 21), pause=0)
    assert len(out2['companies']['DXB']) == 2
    print('quarterly tests ok')



def test_psx_history_and_akd_signals():
    """PSX: the past year comes from the Historical data page; AKD gets dip and pullback ideas from it."""
    import psx as PX
    from datetime import timedelta as TD
    tmp = tempfile.mkdtemp()
    shutil.copy(os.path.join(PX.DATA, 'psx_companies.json'), tmp)
    PX.DATA = tmp
    html = ('<table><tr><th>DATE</th><th>OPEN</th></tr><tr><td>Dec 17, 2026</td><td>100.00</td><td>102.00</td><td>99.00</td><td>101.50</td><td>1,234,567</td></tr>'
            '<tr><td>Dec 18, 2026</td><td>101.5</td><td>103</td><td>100</td><td>102.25</td><td>2,000,000</td></tr></table>')
    r = PX.parse_hist(html)
    assert r == [['2026-12-17', 101.5, 1234567, 100.0, 102.0, 99.0], ['2026-12-18', 102.25, 2000000, 101.5, 103.0, 100.0]], r
    assert PX.parse_company('<div>P/E Ratio (TTM) ** 7.85</div>')['pe'] == 7.85
    # a company that rose for a year, then fell 9% in 5 days and turned up today: a dip buy
    today = date(2026, 12, 18)
    d0 = today - TD(days=400)
    days, d = [], d0
    while d <= today:
        if d.weekday() < 5:
            days.append(d.isoformat())
        d += TD(days=1)
    closes = [100 + i * 0.3 for i in range(len(days))]
    top = closes[-7]
    closes[-6:] = [top * 0.98, top * 0.96, top * 0.94, top * 0.92, top * 0.905, top * 0.915]
    hist = [[dd, round(c, 2), 5_000_000] for dd, c in zip(days, closes)]
    flat = [[dd, 50.0 + (i % 3) * 0.1, 5_000_000] for i, dd in enumerate(days)]
    prices = {'LUCK': {'history': hist, 'last': hist[-1][1], 'lastDate': hist[-1][0]},
              'OGDC': {'history': flat, 'last': 50, 'lastDate': days[-1]},
              'NEW': {'history': hist[-10:], 'last': 1, 'lastDate': days[-1]}}
    sig = PX.signals(prices, {'companies': [{'ticker': 'LUCK', 'name': 'Lucky Cement'}]}, today)
    b = [x for x in sig['akd'] if x['t'] == 'LUCK']
    assert len(b) == 1 and b[0]['type'] == 'dip' and b[0]['stop'] < b[0]['limit'] < b[0]['target'], sig
    assert 5 <= b[0]['stopPct'] <= 12 and not any(x['t'] == 'OGDC' for x in sig['akd']), sig
    prices['TINY'] = {'history': hist[-5:], 'last': 1, 'lastDate': days[-1]}
    assert 'TINY' in PX.signals(prices, {'companies': []}, today)['short']
    del prices['TINY']
    # a short history (10 days) still gives a dip idea, with the trend marked unknown
    short = {'NEW': {'history': hist[-10:], 'last': hist[-1][1], 'lastDate': days[-1]}}
    sb = PX.signals(short, {'companies': []}, today)['akd']
    assert len(sb) == 1 and 'trend not known yet' in sb[0]['why'], sb
    # the daily buy/sell lines: AKD sells from the saved stops, AKD buys, RDA screen buys
    sig = PX.signals(prices, {'companies': []}, today)
    pp = {'LUCK': prices['LUCK'], 'MCB': {'history': [], 'last': 200.0, 'lastDate': days[-1]}, 'FFC': {'history': [], 'last': 300.0, 'lastDate': days[-1], 'pe': 6.0},
          'HBL': {'history': [], 'last': 100.0, 'lastDate': days[-1]}}
    watch = {'akd': [{'t': 'MCB', 'entry': 210, 'stop': 205, 'target': 230}],
             'screen': {'FFC': {'npm': 25, 'debtPct': 40, 'avgPE': 10}, 'HBL': {'npm': 10, 'debtPct': 40, 'avgPE': 20, 'eps': 20}}}
    lines, n = PX.advice(pp, sig, watch, today)
    txt = ' | '.join(lines)
    assert 'AKD SELL MCB' in txt and 'AKD BUY LUCK' in txt and 'RDA BUY FFC' in txt and 'HBL' not in txt, txt
    lines, n = PX.advice({}, {'akd': [], 'ready': 0, 'minBars': 7}, None, today)
    assert n == 0 and 'No AKD or RDA buy or sell today' in lines[0] and 'Save changes' in lines[0], lines
    # still falling: on the watch list, not a buy
    prices.pop('NEW', None)
    prices['LUCK']['history'] = hist[:-1]
    sig = PX.signals(prices, {'companies': []}, today)
    assert not sig['akd'] and any(w['t'] == 'LUCK' for w in sig['watch']), sig
    # the run backfills short histories through the historical page and writes psx_signals.json
    calls = []
    def fake(url, xhr=False, data=None, **kw):
        calls.append((url, data))
        if url.endswith('/historical'):
            return html if data['month'] == 12 else '<table></table>'
        if '/timeseries/eod/' in url:
            raise RuntimeError('HTTP Error 403')
        return '<div class="quote__close">Rs.102.25</div><div>As of Fri, Dec 18, 2026</div>'
    PX.save('psx_prices.json', {'prices': {}})
    al, er, got, n = PX.run(today, fetch=fake, pause=0)
    pp = PX.load('psx_prices.json', {})['prices']
    filled = [t for t, v in pp.items() if len(v['history']) == 2]
    assert len(filled) == PX.BACKFILL_PER_RUN, (len(filled), er)
    assert os.path.exists(os.path.join(tmp, 'psx_signals.json'))
    n_hist = sum(1 for c in calls if c[0].endswith('/historical'))
    al, er, got, n = PX.run(today, fetch=fake, pause=0)
    n2 = sum(1 for c in calls if c[0].endswith('/historical')) - n_hist
    assert n2 == PX.BACKFILL_PER_RUN * PX.BACKFILL_MONTHS, n2   # the next 8, not the same 8 again
    txt = open(os.path.join(tmp, 'psx_signals.json')).read().lower()
    for bad in ('qty', 'quantity', 'holding', 'cost', 'rda'):
        assert bad not in txt, bad
    print('psx history and AKD signal tests ok')

if __name__ == '__main__':
    test_psx_history_and_akd_signals()
    test_model()
    test_swing()
    test_robot()
    test_price_fallback()
    test_preopen()
    test_rule_buys()
    test_entry_checks()
    test_preopen_empty()
    test_psx()
    test_insects()
    test_quarterly()
