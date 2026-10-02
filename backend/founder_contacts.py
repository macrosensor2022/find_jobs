"""Founder contacts view - reads the JobHunt founder-enrichment exports.

The data is produced by ``D:\\JobHunt\\tools\\enrich_founders.py`` into
``<JOBHUNT_DIR>/data/founder_enrichment/v<N>_<date>/``; ``latest.json`` names the
current version. This blueprint only *reads* those exports, plus it owns one
small file of human decisions, ``manual_reviews.json``, which the JobHunt
exporter also reads so a review survives the next enrichment run.

Nothing here sends email. Addresses are shown for the user to act on by hand.
"""
import csv
import io
import json
import os
import threading
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, request, send_from_directory

founder_contacts_bp = Blueprint('founder_contacts', __name__)

DEFAULT_JOBHUNT_DIR = r'D:\JobHunt'
REVIEW_DECISIONS = ('approved', 'rejected', 'pending')
STATUSES = ('verified', 'publicly_found', 'inferred', 'needs_manual_review', 'invalid', 'not_found')
CSV_FIELDS = [
    'contact_id', 'priority', 'founder_name', 'founder_title', 'company_name', 'company_domain',
    'domain_status', 'email', 'email_type', 'verification_status', 'match_confidence',
    'discovery_source', 'source_url', 'discovery_method', 'structural_match', 'is_best_for_founder',
    'decision_reasons', 'evidence_summary', 'linkedin', 'funding_amount', 'funding_round',
    'funding_date', 'verification_date', 'last_checked', 'review_status', 'review_note',
]
_review_lock = threading.Lock()


def _enrich_dir() -> Path:
    root = (current_app.config.get('JOBHUNT_DIR') or os.environ.get('JOBHUNT_DIR')
            or DEFAULT_JOBHUNT_DIR)
    return Path(root) / 'data' / 'founder_enrichment'


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _version_dir():
    base = _enrich_dir()
    latest = _read_json(base / 'latest.json', {})
    name = latest.get('version_dir')
    if not name:
        return None
    d = (base / name).resolve()
    # latest.json is data, not code: never let it point outside the export root.
    if base.resolve() not in d.parents:
        return None
    return d if d.is_dir() else None


def _reviews() -> dict:
    return _read_json(_enrich_dir() / 'manual_reviews.json', {})


def _rows():
    vd = _version_dir()
    if vd is None:
        return None, []
    data = _read_json(vd / 'founder_contacts.json', {'contacts': []})
    reviews = _reviews()
    rows = []
    for r in data.get('contacts', []):
        rv = reviews.get(r.get('contact_id')) or {}
        r = dict(r)
        if rv:
            r['review_status'] = rv.get('decision', r.get('review_status', ''))
            r['review_note'] = rv.get('note', '')
            r['reviewed_at'] = rv.get('reviewed_at', '')
        rows.append(r)
    return vd.name, rows


def _filtered(rows, args):
    status = [s for s in (args.get('status') or '').split(',') if s]
    etype = args.get('email_type') or ''
    priority = args.get('priority') or ''
    review = args.get('review') or ''
    q = (args.get('q') or '').strip().lower()
    best_only = args.get('best_only') in ('1', 'true')
    hide_invalid = args.get('hide_invalid') in ('1', 'true')
    out = []
    for r in rows:
        if status and r.get('verification_status') not in status:
            continue
        if hide_invalid and r.get('verification_status') == 'invalid':
            continue
        if etype and r.get('email_type') != etype:
            continue
        if priority and r.get('priority') != priority:
            continue
        if review and (r.get('review_status') or '') != review:
            continue
        if best_only and not (r.get('is_best_for_founder') or not r.get('email')):
            continue
        if q and q not in ' '.join(str(r.get(k, '')) for k in
                                   ('founder_name', 'company_name', 'email', 'company_domain')).lower():
            continue
        out.append(r)
    order = {s: i for i, s in enumerate(STATUSES)}
    pr = {'P0_shortlist': 0, 'P1_profile_no_email': 1, 'P2_no_contact': 2, 'P3_recheck_existing': 3}
    out.sort(key=lambda r: (pr.get(r.get('priority'), 9), order.get(r.get('verification_status'), 9),
                            -(r.get('match_confidence') or 0), r.get('company_name', '')))
    return out


@founder_contacts_bp.route('/founders')
def founders_page():
    return send_from_directory(current_app.template_folder, 'founders.html')


@founder_contacts_bp.route('/api/founders', methods=['GET'])
def list_founders():
    version, rows = _rows()
    if version is None:
        return jsonify({'version': None, 'count': 0, 'rows': [],
                        'message': 'No founder enrichment export found. Run '
                                   'python tools/enrich_founders.py --full in the JobHunt folder.'})
    out = _filtered(rows, request.args)
    return jsonify({'version': version, 'count': len(out), 'total': len(rows), 'rows': out})


@founder_contacts_bp.route('/api/founders/summary', methods=['GET'])
def founders_summary():
    vd = _version_dir()
    if vd is None:
        return jsonify({'version': None})
    rep = _read_json(vd / 'report.json', {})
    reviews = _reviews()
    rep['manual_reviews'] = {d: sum(1 for v in reviews.values() if v.get('decision') == d)
                             for d in REVIEW_DECISIONS}
    rep['version'] = vd.name
    return jsonify(rep)


@founder_contacts_bp.route('/api/founders/<contact_id>/review', methods=['POST'])
def review_founder(contact_id):
    body = request.get_json(silent=True) or {}
    decision = body.get('decision')
    if decision not in REVIEW_DECISIONS:
        return jsonify({'error': f'decision must be one of {REVIEW_DECISIONS}'}), 400
    note = str(body.get('note') or '')[:1000]
    _, rows = _rows()
    if not any(r.get('contact_id') == contact_id for r in rows):
        return jsonify({'error': 'unknown contact_id'}), 404
    path = _enrich_dir() / 'manual_reviews.json'
    with _review_lock:
        reviews = _read_json(path, {})
        reviews[contact_id] = {'decision': decision, 'note': note,
                               'reviewed_at': datetime.now().isoformat(timespec='seconds')}
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(reviews, indent=1), encoding='utf-8')
        os.replace(tmp, path)
    # A review records a human judgement; it never changes verification_status.
    return jsonify({'contact_id': contact_id, **reviews[contact_id]})


@founder_contacts_bp.route('/api/founders/export.csv', methods=['GET'])
def export_founders_csv():
    version, rows = _rows()
    out = _filtered(rows, request.args)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction='ignore')
    w.writeheader()
    for r in out:
        r = dict(r)
        if isinstance(r.get('decision_reasons'), list):
            r['decision_reasons'] = ' | '.join(r['decision_reasons'])
        # Spreadsheet formula injection: scraped text must not start a formula.
        for k, v in r.items():
            if isinstance(v, str) and v[:1] in ('=', '+', '-', '@'):
                r[k] = "'" + v
        w.writerow(r)
    name = f"founder_contacts_{version or 'none'}.csv"
    return Response('\ufeff' + buf.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename="{name}"'})
