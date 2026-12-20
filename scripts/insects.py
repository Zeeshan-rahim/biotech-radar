#!/usr/bin/env python3
"""Insect finder: a weekly screen of ASX health care companies for Dr Zee's FDA-hurdle rules.

The rules (ZHWA SF, 20 Dec 2026):
  - drug: in a Phase 3 trial, or a Phase 2 trial that is about to finish (primary completion within 6 months,
    or finished in the last 6 months)
  - medical device: a possible approval within 6 months (an FDA/TGA/CE submission announced in the last 9 months,
    with no clearance announced since)
  - management keeps its promises, and the company is lean (staff costs at or below the industry average)

The robot can check the first two from free public data:
  ClinicalTrials.gov (lead sponsor = the company) and the company's own ASX announcements.
Promises and staff costs come from your growth tracker; the robot only reports them where the site has the figures.
It suggests names for research. It never says buy.

Writes data/insects.json (public company facts only, never holdings).
"""
import json, re, time, urllib.parse
from datetime import date, datetime, timedelta

CT = 'https://clinicaltrials.gov/api/v2/studies'

# ASX health care companies with drug or device programmes. name = what ClinicalTrials.gov calls the lead sponsor
# (a distinctive part of it); kind = drug or device. Add more in data/insects_extra.json: [{"t": "XYZ", "name": "...", "kind": "drug"}]
SEED = [
    ('NEU', 'Neuren', 'drug'), ('DXB', 'Dimerix', 'drug'), ('CU6', 'Clarity Pharmaceuticals', 'drug'),
    ('OPT', 'Opthea', 'drug'), ('MSB', 'Mesoblast', 'drug'), ('IMU', 'Imugene', 'drug'),
    ('PAR', 'Paradigm Biopharmaceuticals', 'drug'), ('RAC', 'Race Oncology', 'drug'), ('PYC', 'PYC Therapeutics', 'drug'),
    ('BOT', 'Botanix', 'drug'), ('TLX', 'Telix', 'drug'), ('CUV', 'Clinuvel', 'drug'), ('IMM', 'Immutep', 'drug'),
    ('ACW', 'Actinogen', 'drug'), ('ATX', 'Amplia Therapeutics', 'drug'), ('ATH', 'Alterity', 'drug'),
    ('RCE', 'Recce Pharmaceuticals', 'drug'), ('NUZ', 'Neurizon', 'drug'), ('ALA', 'Arovella', 'drug'),
    ('SNT', 'Syntara', 'drug'), ('PER', 'Percheron', 'drug'), ('ILA', 'Island Pharmaceuticals', 'drug'),
    ('PTX', 'Prescient Therapeutics', 'drug'), ('SPL', 'Starpharma', 'drug'), ('TRP', 'Tissue Repair', 'drug'),
    ('NOX', 'Noxopharm', 'drug'), ('BIT', 'Biotron', 'drug'), ('IMC', 'Immuron', 'drug'), ('CHM', 'Chimeric Therapeutics', 'drug'),
    ('IXC', 'Invex Therapeutics', 'drug'), ('NTI', 'Neurotech International', 'drug'), ('PAB', 'Patrys', 'drug'),
    ('CBR', 'Cynata', 'drug'), ('LDX', 'Lumos Diagnostics', 'device'),
    ('EMV', 'EMVision', 'device'), ('EBR', 'EBR Systems', 'device'), ('AVH', 'Avita', 'device'), ('IMR', 'Imricor', 'device'),
    ('MX1', 'Micro-X', 'device'), ('4DX', '4DMedical', 'device'), ('AVR', 'Anteris', 'device'), ('EYE', 'Nova Eye', 'device'),
    ('CYC', 'Cyclopharm', 'device'), ('OCC', 'Orthocell', 'device'), ('PNV', 'PolyNovo', 'device'), ('OSL', 'OncoSil', 'device'),
    ('RSH', 'Respiri', 'device'), ('CVB', 'CurveBeam', 'device'), ('AT1', 'Atomo', 'device'), ('NAN', 'Nanosonics', 'device'),
    ('ARX', 'Aroa', 'device'), ('SOM', 'SomnoMed', 'device'), ('MDR', 'MedAdvisor', 'device'),
]
ACTIVE = {'RECRUITING', 'ACTIVE_NOT_RECRUITING', 'ENROLLING_BY_INVITATION', 'NOT_YET_RECRUITING'}
SUFFIX = re.compile(r'\b(limited|ltd\.?|pty|inc\.?|s\.a\.s\.?|corporation|corp\.?|holdings|group|plc)\b', re.I)

FDA = re.compile(r'\b(FDA|510\s?\(k\)|De Novo|PMA|IDE|TGA|CE[- ]mark|NDA|BLA|PDUFA|Breakthrough|Fast Track|Orphan|marketing authori[sz]ation)\b', re.I)
SUBMIT = re.compile(r'\b(submi\w*|lodg\w*|filed|filing|application|accepted for review|PDUFA)\b', re.I)
CLEARED = re.compile(r'\b(clear\w*|approv\w*|grant\w*|authori[sz]ed)\b', re.I)
P3_WORDS = re.compile(r'\b(phase\s?(3|III)|pivotal|registration(al)?)\b', re.I)


def _d(s):
    """'2027-03' or '2027-03-15' -> date (first of month when no day)."""
    if not s:
        return None
    m = re.match(r'(\d{4})-(\d\d)(?:-(\d\d))?', s)
    return date(int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)) if m else None


def trials_for(http, name, today):
    q = urllib.parse.urlencode({'query.spons': name, 'pageSize': 100, 'format': 'json',
                                'fields': 'NCTId,BriefTitle,Phase,OverallStatus,PrimaryCompletionDate,LeadSponsorName,Condition'})
    try:
        j = json.loads(http(f'{CT}?{q}', tries=2, timeout=20))
    except Exception:  # if the short field list is refused, ask for whole records
        q2 = urllib.parse.urlencode({'query.spons': name, 'pageSize': 100, 'format': 'json'})
        j = json.loads(http(f'{CT}?{q2}', tries=1, timeout=30))
    key = SUFFIX.sub('', name).strip().lower()
    out = []
    for s in j.get('studies', []):
        p = s.get('protocolSection', {})
        lead = ((p.get('sponsorCollaboratorsModule') or {}).get('leadSponsor') or {}).get('name', '')
        if key not in lead.lower():
            continue  # only trials the company runs itself
        st = p.get('statusModule') or {}
        phases = (p.get('designModule') or {}).get('phases') or []
        pcd = (st.get('primaryCompletionDateStruct') or {}).get('date') or ''
        status = st.get('overallStatus', '')
        out.append({'nct': (p.get('identificationModule') or {}).get('nctId', ''),
                    'title': ((p.get('identificationModule') or {}).get('briefTitle') or '')[:160],
                    'phase': '3' if 'PHASE3' in phases else ('2' if 'PHASE2' in phases else ('device' if phases in (['NA'], []) else 'early')),
                    'status': status, 'pcd': pcd, 'cond': ', '.join(((p.get('conditionsModule') or {}).get('conditions') or [])[:3])[:120]})
    return out


def qualifying(trials, today):
    """Trials that meet the rule: Phase 3 running or finished in the last 12 months; Phase 2 finishing within 6 months
    or finished in the last 6."""
    hits = []
    for t in trials:
        d = _d(t['pcd'])
        if t['phase'] == '3':
            if t['status'] in ACTIVE or (t['status'] == 'COMPLETED' and d and d >= today - timedelta(days=365)):
                hits.append(dict(t, why='Phase 3 ' + ('running' if t['status'] in ACTIVE else 'finished ' + t['pcd'])))
        elif t['phase'] == '2' and d and t['status'] in ACTIVE | {'COMPLETED'}:
            if today - timedelta(days=183) <= d <= today + timedelta(days=183):
                hits.append(dict(t, why=f'Phase 2 {"finishing" if d >= today else "finished"} {t["pcd"]}'))
    return hits


def regulatory(anns, today):
    """From ASX headlines: the latest regulatory submission with no clearance since, plus any approvals and Phase 3 news."""
    sub, clear, p3 = None, None, []
    for a in sorted(anns, key=lambda a: a['date']):
        h = a.get('headline', '')
        if P3_WORDS.search(h):
            p3.append({'date': a['date'], 'headline': h[:140], 'url': a.get('url', '')})
        if not FDA.search(h):
            continue
        if CLEARED.search(h) and not SUBMIT.search(h):
            clear = {'date': a['date'], 'headline': h[:140], 'url': a.get('url', '')}
        elif SUBMIT.search(h):
            sub = {'date': a['date'], 'headline': h[:140], 'url': a.get('url', '')}
    pending = sub if sub and sub['date'] >= (today - timedelta(days=274)).isoformat() and (not clear or clear['date'] < sub['date']) else None
    return {'pending': pending, 'lastClearance': clear, 'phase3News': p3[-3:]}


def quote(U, t):
    """Price and market value from the ASX site's data feed. Market value in A$ millions."""
    j = json.loads(U.http(f'https://asx.api.markitdigital.com/asx-research/1.0/companies/{t}/header', tries=1, timeout=15))
    d = j.get('data', j) if isinstance(j, dict) else {}
    px = mc = None
    for k in ('priceLast', 'lastPrice', 'price', 'last'):
        if d.get(k) not in (None, ''):
            px = float(d[k]); break
    for k in ('marketCap', 'marketCapitalisation', 'marketCapitalization', 'mktCap'):
        if d.get(k) not in (None, ''):
            mc = float(d[k]); break
    if mc and mc > 1e5:   # given in dollars
        mc = mc / 1e6
    return {'price': px, 'mcap': round(mc, 2) if mc else None, 'shares': round(mc / px, 2) if mc and px else None}


def lean_and_promises(co):
    """From the site's research (companies.json): staff share of spending and promises kept, where known."""
    if not co:
        return None, None
    fin = [f for f in co.get('finance') or [] if f.get('staff') is not None]
    share = None
    if fin:
        f = fin[-1]
        parts = [abs(f.get(k) or 0) for k in ('staff', 'rnd', 'admin')]
        share = round(abs(f['staff']) / sum(parts), 2) if sum(parts) else None
    pr = [p for p in co.get('promises') or [] if p.get('status') in ('kept', 'late', 'missed', 'changed')]
    kept = round(sum(1 for p in pr if p['status'] == 'kept') / len(pr), 2) if pr else None
    return share, kept


def run(U, today=None, pause=0.5):
    """U is the update module (for http, load, save, fetch_announcements)."""
    today = today or date.today()
    companies = {c['ticker']: c for c in (U.load('companies.json', {'companies': []}).get('companies') or [])}
    uni = (U.load('universe.json', {}) or {}).get('stocks') or []
    extra = U.load('insects_extra.json', []) or []
    names = {}
    for t, n, k in SEED:
        names[t] = {'t': t, 'name': n, 'kind': k}
    for e in extra:
        if e.get('t') and e.get('name'):
            names[e['t'].upper()] = {'t': e['t'].upper(), 'name': e['name'], 'kind': e.get('kind', 'drug')}
    for u in uni:  # ASX 300 health care names not in the list: screened by their own name
        if u.get('sector') == 'health' and u.get('t') not in names and u.get('name'):
            names[u['t']] = {'t': u['t'], 'name': SUFFIX.sub('', u['name']).strip(), 'kind': 'drug'}
    rows, errors, ct_fail = [], [], 0
    for t, c in sorted(names.items()):
        row = {'t': t, 'name': c['name'], 'kind': c['kind'], 'trials': [], 'reg': None, 'checks': {}}
        if ct_fail < 5:
            try:
                tr = trials_for(U.http, c['name'], today)
                row['trials'] = qualifying(tr, today)
                row['allTrials'] = len(tr)
                ct_fail = 0
            except Exception as e:
                ct_fail += 1
                errors.append(f'{t}: ClinicalTrials.gov ({str(e)[:60]})')
        try:
            row['reg'] = regulatory(U.fetch_announcements(t), today)
        except Exception as e:
            errors.append(f'{t}: announcements ({str(e)[:60]})')
        if row['trials'] or (row['reg'] and row['reg']['pending']):
            try:
                row['quote'] = quote(U, t)
            except Exception as e:
                errors.append(f'{t}: price ({str(e)[:50]})')
        co = companies.get(t)
        share, kept = lean_and_promises(co)
        drug_ok = any(x['phase'] in ('2', '3') for x in row['trials'])
        dev_ok = bool(row['reg'] and row['reg']['pending'])
        row['checks'] = {
            'stage': 'yes' if (drug_ok or dev_ok) else 'no',
            'stageWhy': (row['trials'][0]['why'] if drug_ok else (f"submission {row['reg']['pending']['date']}: {row['reg']['pending']['headline']}" if dev_ok else
                         'no Phase 3, no Phase 2 near its end, and no pending submission found')),
            'staffShare': share, 'promisesKept': kept,
        }
        row['candidate'] = drug_ok or dev_ok
        rows.append(row)
        time.sleep(pause)
    rows.sort(key=lambda r: (not r['candidate'], r['t']))
    out = {'updated': datetime.now().isoformat(timespec='minutes'), 'asOf': today.isoformat(),
           'rules': 'Drug in Phase 3, or Phase 2 finishing within 6 months; device with a pending FDA/TGA/CE submission (approval possible within about 6 months). '
                    'Promises and staff costs: check in the growth tracker.',
           'screened': len(rows), 'candidates': sum(1 for r in rows if r['candidate']), 'companies': rows, 'errors': errors[:60]}
    U.save('insects.json', out)
    U.log(f"Insect finder: {out['candidates']} of {out['screened']} meet the stage rule, {len(errors)} problems")
    return out
