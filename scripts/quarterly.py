#!/usr/bin/env python3
"""Quarterly figures, filled in by the robot: finds each company's Appendix 4C on the ASX and reads it.

For every company on the robot's lists (the site's companies, the Insect finder list, ASX 300 health care)
it looks through the company's recent ASX announcements for 4C / quarterly cash flow reports, reads the PDF
and keeps: receipts, staff, R&D, admin, other operating costs, government grants and R&D refunds (one-offs),
net operating cash flow and cash at the end of the quarter. Values in millions.

Writes data/quarterly.json (public company figures only, never holdings):
  {updated, companies: {T: [{period, receipts, staff, rnd, admin, other, oneoff, opcf, cash, ccy, quartersFunded, source, url, doc}]}, done: [doc ids], errors}
The app shows these rows in the growth tracker. Anything you type for the same quarter wins.
"""
import re, time, hashlib, calendar
from datetime import date, datetime, timedelta

FIND = re.compile(r'appendix\s*4c|quarterly\s+(activit\w*\s+)?(and\s+)?(cash\s*-?\s*flow|activit)|4c\s+(quarterly|cash)|quarterly\s+report', re.I)
NOT = re.compile(r'investor\s+presentation|webinar|transcript|briefing|conference\s+call|appendix\s*4[de]', re.I)
MAX_PDFS = 60          # per run, so one run stays well inside the workflow's time limit; the backfill continues next run
KEEP = 12              # quarters kept per company


# ---------------------------------------------------------------- promises (dated guidance in each quarterly report)
MON = {m: i for i, m in enumerate(['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'], 1)}
COMMIT = re.compile(r'\b(expect\w*|anticipat\w*|plan\w*|on track|will|target\w*|aim\w*|intend\w*|scheduled|guid\w*|on schedule|remains? on)\b', re.I)
STOPW = set("""about after again also anticipated because before being company companies completion continue current during expected first further
following global group including initial intends limited number other period planned quarter remains report results second should study their there these
third those through towards trial under until update which while within would january february march april june july august september october november
december calendar financial""".split())


def _mend(y, m):
    return date(y, m, calendar.monthrange(y, m)[1])


def due_date(s):
    """The end of the period a sentence promises something by, or None."""
    y2 = lambda v: 2000 + int(v) if len(v) == 2 else int(v)
    m = re.search(r'\b(?:Q([1-4])|([1-4])Q)\s*(CY|FY)?\s*[\'’]?(20\d\d|\d\d)\b', s, re.I)
    if m:
        q, fy, y = int(m.group(1) or m.group(2)), (m.group(3) or '').upper() == 'FY', y2(m.group(4))
        if fy:  # Australian financial year: Q1 FY27 = Jul-Sep 2026
            mo = {1: 9, 2: 12, 3: 3, 4: 6}[q]
            return _mend(y - 1 if q <= 2 else y, mo)
        return _mend(y, q * 3)
    m = re.search(r'\b(H1|H2|1H|2H|first half|second half)\s*(?:of\s*)?(?:the\s*)?(CY|FY|calendar year|financial year)?\s*[\'’]?(20\d\d|\d\d)\b', s, re.I)
    if m:
        h = 1 if m.group(1).lower() in ('h1', '1h', 'first half') else 2
        fy, y = (m.group(2) or '').lower() in ('fy', 'financial year'), y2(m.group(3))
        if fy:
            return _mend(y - 1, 12) if h == 1 else _mend(y, 6)
        return _mend(y, 6 if h == 1 else 12)
    m = re.search(r'\b(early|mid|middle of|late|end of|by the end of|year[- ]end)[- ]\s*(?:CY)?\s*(20\d\d)\b', s, re.I)
    if m:
        w, y = m.group(1).lower(), int(m.group(2))
        return _mend(y, 3 if w == 'early' else 6 if w in ('mid', 'middle of') else 12)
    m = re.search(r'\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(20\d\d)\b', s)
    if m:
        return _mend(int(m.group(2)), MON[m.group(1)[:3].lower()])
    return None


def extract_promises(text, made, url, limit=8):
    """Forward-looking sentences with a date: 'expects to complete enrolment in Q2 CY2027'."""
    t = re.sub(r'\s+', ' ', text or '')
    t = re.split(r'consolidated statement of cash ?flows', t, flags=re.I)[0]  # the narrative part only
    out, seen = [], set()
    md = date.fromisoformat(made)
    for sent in re.split(r'(?<=[.;!?])\s+(?=[A-Z•\-])|\s•\s', t):
        sent = sent.strip(' •-')
        if not (40 <= len(sent) <= 320) or not COMMIT.search(sent):
            continue
        d = due_date(sent)
        if not d or d < md or d > md + timedelta(days=3 * 365):
            continue
        key = hashlib.md5(re.sub(r'[^a-z]', '', sent.lower())[:160].encode()).hexdigest()[:10]
        if key in seen:
            continue
        seen.add(key)
        out.append({'id': key, 'text': sent, 'due': d.isoformat(), 'made': made, 'url': url, 'status': 'open', 'by': 'robot'})
        if len(out) >= limit:
            break
    return out


def check_promises(promises, anns, today):
    """Robot's guess, from later ASX headlines: kept when a headline shares 2+ key words before the due date (+30 days);
    'missed?' when 45 days have passed with nothing. You confirm or correct it in the app."""
    for p in promises:
        if p.get('status') in ('kept', 'missed') and p.get('by') == 'you':
            continue
        kw = {w for w in re.findall(r'[a-z0-9\-]{5,}', p['text'].lower()) if w not in STOPW}
        due = date.fromisoformat(p['due'])
        hit = None
        for a in anns:
            if not (p['made'] < a['date'] <= (due + timedelta(days=30)).isoformat()):
                continue
            h = set(re.findall(r'[a-z0-9\-]{5,}', a.get('headline', '').lower()))
            if len(kw & h) >= 2:
                hit = a
                break
        if hit:
            p.update(status='kept?', evidence=f"{hit['date']}: {hit['headline'][:120]}", evidenceUrl=hit.get('url', '').split('?')[0])
        elif today > due + timedelta(days=45):
            p.update(status='missed?', evidence='no matching ASX announcement within 45 days of the date')
        elif today > due:
            p.update(status='due')
    return promises


def other_costs(t, after):
    """Product manufacturing and operating costs, advertising and marketing, leased assets: the 4C's other payment lines."""
    tot, got = 0.0, False
    for rx in (r'product manufacturing and operating costs', r'advertising and marketing', r'leased assets'):
        v = after(t, rx)
        if v is not None:
            tot += abs(v)
            got = True
    return tot if got else None


def parse(U, text):
    """Builds on the robot's own 4C reader, adds 'other' costs, one-offs and the currency."""
    full = re.sub(r'[ \t\u00a0]+', ' ', text)
    i = re.search(r'consolidated statement of cash ?flows', full, re.I)
    t = full[i.start():] if i else full   # skip the activities narrative before the 4C tables
    f = U.parse_4c(t)
    if not f.get('period'):
        f.update({k: v for k, v in U.parse_4c(full).items() if k == 'period'})
    o = other_costs(t, U._after)
    if o is not None:
        f['other'] = round(o / 1000.0, 3)
    one = 0.0
    for k in ('grants',):
        if f.get(k):
            one += abs(f[k])
    f['oneoff'] = round(one, 3) if one else None
    f['ccy'] = 'USD' if re.search(r"US\$\s*'?000", t) else 'AUD'
    for k in ('staff', 'rnd', 'admin'):
        if f.get(k) is not None:
            f[k] = abs(f[k])
    return f


def companies_to_check(U):
    names = set()
    for c in (U.load('companies.json', {'companies': []}).get('companies') or []):
        if c.get('ticker'):
            names.add(c['ticker'].upper())
    try:
        import insects as INS
        names |= {t for t, _, _ in INS.SEED}
    except Exception:
        pass
    for e in U.load('insects_extra.json', []) or []:
        if e.get('t'):
            names.add(e['t'].upper())
    for u in (U.load('universe.json', {}) or {}).get('stocks') or []:
        if u.get('sector') == 'health' and u.get('t'):
            names.add(u['t'])
    for t in (U.load('quarterly_extra.json', []) or []):
        names.add(str(t).upper())
    return sorted(names)


def announcements(U, t):
    """As many recent announcements as the ASX feed gives (it may cap how far back it goes)."""
    seen, out = set(), []
    for url in (f'https://asx.api.markitdigital.com/asx-research/1.0/companies/{t}/announcements?count=100&market_sensitive=false',
                f'https://asx.api.markitdigital.com/asx-research/1.0/companies/{t}/announcements?count=100&market_sensitive=true'):
        try:
            import json
            j = json.loads(U.http(url, tries=1))
            for a in (j.get('data') or {}).get('items') or []:
                key = a.get('documentKey') or a.get('id')
                dt = U._iso(a.get('date') or a.get('releaseDate'))
                if not key or not dt or key in seen:
                    continue
                seen.add(key)
                out.append({'id': str(key), 'date': dt.date().isoformat(), 'headline': (a.get('headline') or '').strip(),
                            'url': f'https://cdn-api.markitdigital.com/apiman-gateway/ASX/asx-research/1.0/file/{key}?access_token={U.MARKIT_TOKEN}'})
        except Exception:
            continue
    if not out:  # fall back to the robot's normal reader
        out = U.fetch_announcements(t)
    return out


def run(U, today=None, pause=0.3, max_pdfs=MAX_PDFS):
    today = today or date.today()
    Q = U.load('quarterly.json', {}) or {}
    data, done, proms = Q.get('companies', {}), set(Q.get('done', [])), Q.get('promises', {})
    errors, pdfs, found = [], 0, 0
    for t in companies_to_check(U):
        if pdfs >= max_pdfs:
            errors.append(f'Stopped after {max_pdfs} reports this run; the rest are read next run.')
            break
        try:
            anns = announcements(U, t)
        except Exception as e:
            errors.append(f'{t}: announcements ({str(e)[:60]})')
            continue
        cands = [a for a in anns if FIND.search(a.get('headline', '')) and not NOT.search(a.get('headline', '')) and a['id'] not in done]
        cands.sort(key=lambda a: a['date'], reverse=True)
        have = {r['period'] for r in data.get(t, [])}
        for a in cands[:6]:
            if pdfs >= max_pdfs:
                break
            pdfs += 1
            try:
                txt = U.read_pdf_text(a['url'])
                f = parse(U, txt)
                known = {p['id'] for p in proms.get(t, [])}
                proms[t] = proms.get(t, []) + [p for p in extract_promises(txt, a['date'], a['url'].split('?')[0]) if p['id'] not in known]
            except Exception as e:
                errors.append(f'{t}: could not read {a["date"]} report ({str(e)[:50]})')
                continue
            done.add(a['id'])
            if f.get('cash') is None or f.get('opcf') is None:
                continue  # an activities report without the 4C tables
            per = f.get('period') or a['date']
            row = {k: f.get(k) for k in ('receipts', 'staff', 'rnd', 'admin', 'other', 'oneoff', 'opcf', 'cash', 'ccy', 'quartersFunded')}
            row.update({'period': per, 'source': f'4C read by the robot ({a["date"]})', 'url': a['url'].split('?')[0], 'doc': a['id']})
            rows = [r for r in data.get(t, []) if r['period'] != per] + [row]
            data[t] = sorted(rows, key=lambda r: r['period'])[-KEEP:]
            found += 0 if per in have else 1
            time.sleep(pause)
        if proms.get(t):
            proms[t] = sorted(check_promises(proms[t], anns, today), key=lambda p: p['due'])[-40:]
        time.sleep(pause)
    out = {'updated': datetime.now().isoformat(timespec='minutes'), 'companies': data, 'promises': proms, 'done': sorted(done)[-3000:], 'errors': errors[:60]}
    U.save('quarterly.json', out)
    U.log(f'Quarterly: {sum(len(v) for v in proms.values())} promises on file;')
    U.log(f'Quarterly: read {pdfs} reports, {found} new quarters, {sum(len(v) for v in data.values())} quarters on file for {len(data)} companies')
    return out
