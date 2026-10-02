"""Founder contacts blueprint: reads JobHunt exports, records manual reviews, exports CSV."""
import json
import os

import pytest
from flask import Flask

from backend.founder_contacts import founder_contacts_bp

TEMPLATES = os.path.join(os.path.dirname(__file__), '..', 'frontend', 'templates')


def _row(cid, status, email='', best=True, **kw):
    r = {'contact_id': cid, 'priority': 'P0_shortlist', 'founder_name': 'Alex Example',
         'founder_title': 'CEO', 'company_name': 'Acme', 'company_domain': 'acme.example',
         'domain_status': 'confirmed', 'email': email, 'email_type': 'founder',
         'verification_status': status, 'match_confidence': 90, 'discovery_source': 'github',
         'source_url': 'https://github.com/x', 'discovery_method': 'github_public_commit',
         'structural_match': 'first_only', 'is_best_for_founder': best,
         'decision_reasons': ['reason a', 'reason b'], 'evidence': [], 'evidence_summary': '',
         'linkedin': 'https://linkedin.com/in/x', 'funding_amount': '$10M', 'funding_round': 'Seed',
         'funding_date': '2026-08-01', 'verification_date': '', 'last_checked': '2026-09-28',
         'review_status': '', 'review_note': ''}
    r.update(kw)
    return r


@pytest.fixture
def client(tmp_path):
    base = tmp_path / 'data' / 'founder_enrichment'
    vd = base / 'v1_2026-09-28'
    vd.mkdir(parents=True)
    rows = [_row('a1', 'verified', 'alex@acme.example'),
            _row('b2', 'inferred', 'sam@venice.example', company_name='Venice Labs', founder_name='Sam Sample'),
            _row('c3', 'invalid', 'pat.doe@treeline.example', best=False, company_name='Treeline'),
            _row('d4', 'not_found', '', company_name='CivilGrid', founder_name='Jordan Test',
                 priority='P1_profile_no_email'),
            _row('e5', 'needs_manual_review', '=HYPERLINK("x")', company_name='Evil')]
    (vd / 'founder_contacts.json').write_text(json.dumps({'contacts': rows}), encoding='utf-8')
    (vd / 'report.json').write_text(json.dumps({'generated': 'now', 'founders_processed': 4}),
                                    encoding='utf-8')
    (base / 'latest.json').write_text(json.dumps({'version_dir': 'v1_2026-09-28'}), encoding='utf-8')
    app = Flask(__name__, template_folder=os.path.abspath(TEMPLATES))
    app.config['JOBHUNT_DIR'] = str(tmp_path)
    app.register_blueprint(founder_contacts_bp)
    c = app.test_client()
    c.base = base
    return c


def test_page_served(client):
    r = client.get('/founders')
    assert r.status_code == 200 and b'Founder Contacts' in r.data


def test_list_and_filters(client):
    all_rows = client.get('/api/founders').get_json()
    assert all_rows['version'] == 'v1_2026-09-28' and all_rows['count'] == 5
    vis = client.get('/api/founders?hide_invalid=1&best_only=1').get_json()
    assert 'c3' not in [r['contact_id'] for r in vis['rows']]
    assert 'd4' in [r['contact_id'] for r in vis['rows']]        # not_found founders stay visible
    st = client.get('/api/founders?status=verified,publicly_found').get_json()
    assert [r['contact_id'] for r in st['rows']] == ['a1']
    q = client.get('/api/founders?q=venice').get_json()
    assert [r['contact_id'] for r in q['rows']] == ['b2']
    p = client.get('/api/founders?priority=P1_profile_no_email').get_json()
    assert [r['contact_id'] for r in p['rows']] == ['d4']


def test_review_roundtrip_never_changes_status(client):
    r = client.post('/api/founders/b2/review', json={'decision': 'approved', 'note': 'checked site'})
    assert r.status_code == 200
    saved = json.loads((client.base / 'manual_reviews.json').read_text(encoding='utf-8'))
    assert saved['b2']['decision'] == 'approved'
    row = [x for x in client.get('/api/founders').get_json()['rows'] if x['contact_id'] == 'b2'][0]
    assert row['review_status'] == 'approved' and row['verification_status'] == 'inferred'
    assert client.get('/api/founders?review=approved').get_json()['count'] == 1


def test_review_validation(client):
    assert client.post('/api/founders/b2/review', json={'decision': 'send'}).status_code == 400
    assert client.post('/api/founders/zzz/review', json={'decision': 'approved'}).status_code == 404


def test_csv_export_respects_filters_and_escapes_formulas(client):
    r = client.get('/api/founders/export.csv?status=needs_manual_review')
    assert r.status_code == 200 and r.mimetype == 'text/csv'
    text = r.data.decode('utf-8-sig')
    lines = text.strip().splitlines()
    assert lines[0].startswith('contact_id,priority,founder_name')
    assert len(lines) == 2
    assert "'=HYPERLINK" in text


def test_missing_export_is_explained(tmp_path):
    app = Flask(__name__)
    app.config['JOBHUNT_DIR'] = str(tmp_path)
    app.register_blueprint(founder_contacts_bp)
    body = app.test_client().get('/api/founders').get_json()
    assert body['version'] is None and 'enrich_founders.py' in body['message']


def test_latest_cannot_escape_export_root(client):
    (client.base / 'latest.json').write_text(json.dumps({'version_dir': '../../..'}), encoding='utf-8')
    assert client.get('/api/founders').get_json()['version'] is None


def test_registered_on_main_app():
    from backend.app import app
    rules = {r.rule for r in app.url_map.iter_rules()}
    assert {'/founders', '/api/founders', '/api/founders/export.csv'} <= rules
