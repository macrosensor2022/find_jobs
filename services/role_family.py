"""Career-family classification and hidden-role detection (V2 §4, §5).

What changed in V2
------------------
This module used to hold eight families that were all data-flavoured
(``DATA_ENGINEERING``, ``ANALYTICS_BI``, ``CLOUD_DATA``, ``DATA_AUTOMATION``,
``AI_DATA``, ``DATABASE_SQL``, ``DATA_QUALITY``, ``OTHER``). There was no
Software Engineering family at all, AI and ML were collapsed into one, and
``CLOUD_DATA`` meant cloud *data* work rather than Cloud/Infrastructure.

It now classifies into the seven families defined in ``config/careers.py``,
and returns a **secondary** family as well as a primary one (§4), because a
posting titled "Software Engineer — AI Platform" is genuinely both.

Rules
-----
* **Classification uses the description, not only the title** (§4). The title
  is the strongest single signal, but responsibilities decide the secondary
  family and drive hidden-role detection.
* **Signals come from the job's own text** — never inferred from the employer.
* **Hidden roles are explained, not asserted** (§5). Every hidden-role result
  carries the concrete signals that produced it.
* **Legacy family values keep resolving.** Stored rows written before V2 are
  mapped through ``LEGACY_FAMILY_ALIASES`` so nothing in the database becomes
  unreadable.
"""

import re

from config import careers
from services.text_utils import clean_html, word_present


def clean_text(text):
    return clean_html(text or '')


# The seven V2 families, plus OTHER for genuinely unclassifiable postings.
FAMILY_LABELS = dict(careers.FAMILY_LABELS)
FAMILY_LABELS['OTHER'] = 'Other'

#: Families as they were stored before V2 -> their closest V2 equivalent.
#: Kept so the ~366 rows already carrying a legacy value stay readable and
#: keep grouping sensibly on the Insights page.
LEGACY_FAMILY_ALIASES = {
    'CLOUD_DATA': 'DATA_ENGINEERING',        # was "Azure/AWS data engineer"
    'DATA_AUTOMATION': 'DATA_ENGINEERING',   # was ETL/workflow automation
    'AI_DATA': 'MACHINE_LEARNING',           # was DS + ML + AI + NLP combined
    'DATABASE_SQL': 'DATABASE_DATA_PLATFORM',
    'DATA_QUALITY': 'ANALYTICS_BI',
}


#: Words that name a technical discipline outright. A title containing one of
#: these advertises what the job is, so an ordinary search for that discipline
#: returns it.
#:
#: This is the general rule behind `title_is_obvious`. It replaced a purely
#: hand-maintained allowlist, which had drifted: 51 of the 121 taxonomy titles
#: were absent from it, so real postings like "AI Research Engineer" were
#: scored as hidden roles (92/100) despite naming their discipline in the
#: title.
_DISCIPLINE_TOKENS = {
    'data', 'software', 'ai', 'ml', 'machine', 'learning', 'cloud', 'devops',
    'database', 'sql', 'analytics', 'bi', 'intelligence', 'etl', 'elt',
    'infrastructure', 'platform', 'nlp', 'llm', 'deep', 'vision', 'sde',
    'sre', 'dba', 'mlops', 'dataops', 'ssis', 'azure', 'aws', 'pipeline',
    'warehouse', 'backend', 'fullstack', 'application', 'applications',
    'programmer', 'scientist', 'genai', 'generative', 'tableau', 'powerbi',
    'snowflake', 'databricks', 'spark', 'kubernetes', 'terraform',
}

#: Normalizations applied before tokenizing, so spelling variants of the same
#: discipline word are recognized.
_TITLE_NORMALIZE = (
    ('back-end', 'backend'), ('back end', 'backend'),
    ('full-stack', 'fullstack'), ('full stack', 'fullstack'),
    ('power bi', 'powerbi'), ('t-sql', 'sql'),
    ('ai/ml', 'ai ml'), ('data ops', 'dataops'),
)


def _title_tokens(title):
    text = (title or '').lower()
    for old_form, new_form in _TITLE_NORMALIZE:
        text = text.replace(old_form, new_form)
    for char in '/,()-.':
        text = text.replace(char, ' ')
    return set(text.split())


def title_is_obvious(title):
    """Would an ordinary job seeker have searched this exact title?

    The single authority for "obvious" across the scoring engine — both the
    Hidden Role Score and the Discovery Score consume it, so they cannot
    disagree about the same posting.

    A title is obvious when it names its discipline, either by containing a
    known discipline word ("AI Research Engineer", "Cloud Operations
    Engineer") or by matching one of the explicit phrases below.

    Deliberately narrower than the family taxonomy: `Business Systems
    Analyst`, `Operations Analyst` and `Systems Engineer` are all real titles
    we recognise and search for, but a seeker looking for data or software
    work would not type them — which is exactly what makes them hidden roles
    (§5).
    """
    title_l = (title or '').lower()
    if any(token in title_l for token in _OBVIOUS_TITLE_TOKENS):
        return True
    return bool(_title_tokens(title_l) & _DISCIPLINE_TOKENS)


def canonical_family(family):
    """Resolve a stored or legacy family value to a current family key."""
    if not family:
        return None
    family = str(family).upper()
    return LEGACY_FAMILY_ALIASES.get(family, family)


def label_for(family):
    return FAMILY_LABELS.get(canonical_family(family), family or 'Other')


def expand_family_values(selected):
    """Every stored ``role_family`` value that maps to one of ``selected``.

    A SQL filter on ``Job.role_family`` has to match the *stored* strings, and
    ~366 rows still carry pre-V2 values (``AI_DATA``, ``DATABASE_SQL``,
    ``CLOUD_DATA``, ``DATA_AUTOMATION``, ``DATA_QUALITY``). Filtering on the
    current keys alone would silently hide all of them.
    """
    if not selected:
        return None
    wanted = {str(f).upper() for f in selected}
    values = set(wanted)
    for legacy, current in LEGACY_FAMILY_ALIASES.items():
        if current in wanted:
            values.add(legacy)
    return sorted(values)


# ---------------------------------------------------------------------------
# Title / signal matching
# ---------------------------------------------------------------------------
# Longest phrase first, so "backend software engineer" beats "software
# engineer" and "machine learning engineer" beats "machine learning".
_TITLE_PHRASES = careers.all_titles()


def _title_family(title_l):
    """First (longest) family title phrase present in the title.

    Token/phrase aware for the same reason as ``_signal_hits``: the taxonomy
    contains short titles (``sde``, ``sre``, ``dba``, ``data ops``) that a
    plain substring test would find inside unrelated words. Longest-first
    ordering is preserved, so the most specific family still wins.
    """
    for phrase, family in _TITLE_PHRASES:
        if word_present(phrase, title_l):
            return family, phrase
    return None, None


def _signal_hits(text):
    """``{family: [matched signal, ...]}`` from responsibilities/technologies.

    Matching is **token/phrase aware**, not substring. Plain ``s in text``
    matched short signals inside unrelated words and produced systematic false
    positives across 621 of 809 stored jobs: ``ssis`` matched "a**ssis**tant",
    ``aws`` matched "l**aws**", ``rag`` matched "ave**rag**e" and "sto**rag**e",
    ``git`` matched "di**git**al" (540 hits on its own). 183 jobs carried the
    wrong primary career family as a result — an "Human Resources
    Coordinator" classified as AI Engineering, a "Cleaning Assistant" as Data
    Engineering.

    ``word_present`` anchors on non-alphanumeric boundaries and is already the
    repo's answer to this bug class (``tests/test_scoring_engine`` has pinned
    "'ssis' must not match 'assistant'" for the skills extractor since before
    V2). Multi-word phrases keep working — it tolerates separator variants
    ("power bi" / "power-bi") and a trailing plural ("data pipeline" matches
    "data pipelines").
    """
    hits = {}
    for family in careers.families():
        matched = [s for s in careers.signals_for(family)
                   if word_present(s, text)]
        if matched:
            hits[family] = matched
    return hits


# QA-only automation is not a data/software target lane for this profile. Kept
# from the pre-V2 module, where it stopped Selenium test-automation roles being
# scored as data-automation work.
_QA_ONLY_SIGNALS = [
    'test automation', 'selenium', 'test case', 'test cases', 'manual test',
    'regression test', 'regression testing', 'functional test', 'test plan',
    'test runner', 'automated testing', 'test framework', 'quality assurance',
]


def _is_qa_only(text, family_hits):
    """True when the only automation signal present is test automation."""
    if not any(word_present(q, text) for q in _QA_ONLY_SIGNALS):
        return False
    # Real engineering signals outside QA rescue it.
    substantive = set(family_hits) - {'OTHER'}
    return not substantive


# ---------------------------------------------------------------------------
# Hidden-role detection (§5)
# ---------------------------------------------------------------------------
# A title is "obvious" when a normal job search for that family would already
# have surfaced it. Hidden roles are the ones a normal search would miss.
_OBVIOUS_TITLE_TOKENS = (
    'data engineer', 'data engineering', 'analytics engineer', 'data analyst',
    'business intelligence', 'bi analyst', 'bi engineer', 'bi developer',
    'etl developer', 'sql developer', 'data scientist', 'ml engineer',
    'machine learning engineer', 'ai engineer', 'software engineer',
    'software developer', 'backend engineer', 'cloud engineer',
    'devops engineer', 'platform engineer', 'database engineer',
    'database developer', 'database administrator', 'data platform engineer',
    'data warehouse engineer', 'data quality', 'data governance',
    'data integration engineer', 'site reliability engineer',
    'infrastructure engineer', 'nlp engineer', 'llm engineer',
)

#: Minimum *substantive* responsibility signals before a non-obvious title
#: counts as a hidden role. Two is deliberate: one keyword is noise, while two
#: related signals is a real overlap.
#:
#: Generic office vocabulary is excluded (see ``careers.WEAK_SIGNALS``) — an
#: Office Coordinator posting saying "some reporting in excel" matched two
#: signals and was flagged as a hidden data role. A false-positive Hidden Gem
#: costs more than a missed one, because it discredits the whole section (§25).
HIDDEN_MIN_SIGNALS = 2


def detect_hidden_role(title, text, family_hits):
    """Is this a role a normal search would have missed? (§5)

    Returns ``{hidden, signals, families, reason}``. The reason names the
    concrete overlap rather than asserting a conclusion, so the card can show
    *why* — which is the whole point of the feature.
    """
    title_l = (title or '').lower()
    # Delegate to the shared authority rather than re-deriving it here — this
    # inline check was the narrow allowlist-only version, so "AI Research
    # Engineer" was still treated as non-obvious after the rule was widened.
    obvious = title_is_obvious(title_l)

    # Signals across every family, de-duplicated and ordered for display.
    signals = []
    for family in careers.families():
        for signal in family_hits.get(family, []):
            if signal not in signals:
                signals.append(signal)

    substantive = [s for s in signals if not careers.is_weak_signal(s)]
    hidden = (not obvious) and len(substantive) >= HIDDEN_MIN_SIGNALS
    families_hit = [f for f in careers.families() if family_hits.get(f)]

    reason = None
    if hidden and families_hit:
        primary_label = careers.label_for(families_hit[0])
        # Lead with the substantive signals — they are the actual evidence.
        shown = ', '.join(substantive[:6])
        reason = (
            f'Title is not an obvious {primary_label} role, but the '
            f'responsibilities overlap with your background: {shown}. '
            'A normal title-based search would likely have missed this.'
        )
    return {
        'hidden': hidden,
        # `obvious` is the single authority for "would an ordinary job seeker
        # have typed this title into a search box". Both the Hidden Role Score
        # and the Discovery Score consume it rather than each deciding for
        # themselves — when they disagreed, "Business Systems Analyst" (the
        # flagship §5 example) came out as an obvious title and scored 0.
        'title_is_obvious': obvious,
        'signals': substantive if hidden else signals,
        'all_signals': signals,
        'families': families_hit,
        'reason': reason,
    }


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def classify_family(title='', description=''):
    """Classify a posting into primary (and secondary) career families.

    Returns a dict with the keys the pre-V2 pipeline already consumed —
    ``family``, ``label``, ``matched_phrase``, ``hidden_fit``,
    ``hidden_fit_reason``, ``reasons`` — plus the V2 additions
    ``secondary``, ``secondary_label``, ``families``, ``signals`` and
    ``hidden_signals``.

    Signal order:
      1. A family title phrase in the **title** (strongest single signal).
      2. Responsibility/technology signals in the **description**, which pick
         the secondary family and can supply the primary when the title is
         generic ("Technology Analyst", "Systems Analyst").
    """
    title_l = (title or '').lower()
    text = f'{title_l}. {clean_text(description).lower()}'

    family, matched = _title_family(title_l)
    family_hits = _signal_hits(text)

    method = 'title' if family else None

    # 2) Description fallback for a title that names no family. Ordered by
    #    number of matched signals, then by the configured family order so the
    #    result is deterministic for equal evidence.
    if not family and family_hits:
        family = max(
            family_hits,
            key=lambda f: (len(family_hits[f]), -careers.families().index(f)),
        )
        matched = family_hits[family][0]
        method = 'description'

    if family and _is_qa_only(text, family_hits):
        family, matched, method = 'OTHER', 'qa-only automation', 'qa_excluded'

    if not family:
        family, method = 'OTHER', 'unclassified'

    # ---- Secondary family (§4) -------------------------------------------
    # The strongest family other than the primary, requiring real evidence
    # (more than a single incidental keyword) so we do not label a posting
    # "also Cloud" because it says "aws" once.
    secondary = None
    candidates = {
        f: hits for f, hits in family_hits.items()
        if f != family and len(hits) >= 2
    }
    if candidates:
        secondary = max(
            candidates,
            key=lambda f: (len(candidates[f]), -careers.families().index(f)),
        )

    hidden = detect_hidden_role(title, text, family_hits)

    reasons = []
    if matched and method == 'title':
        reasons.append(f'Title matches {careers.label_for(family)}: "{matched}"')
    elif method == 'description':
        shown = ', '.join(family_hits.get(family, [])[:5])
        reasons.append(
            f'Responsibilities match {careers.label_for(family)}: {shown}'
        )
    elif method == 'qa_excluded':
        reasons.append('Test-automation role — outside your target families')
    else:
        reasons.append('Role family not confidently classifiable from title '
                       'or description')
    if secondary:
        shown = ', '.join(family_hits.get(secondary, [])[:4])
        reasons.append(
            f'Also overlaps {careers.label_for(secondary)}: {shown}'
        )

    return {
        'family': family,
        'label': label_for(family),
        'matched_phrase': matched,
        'method': method,
        'secondary': secondary,
        'secondary_label': label_for(secondary) if secondary else None,
        'families': [f for f in (family, secondary) if f and f != 'OTHER'],
        'signals': family_hits,
        # `hidden_fit` keeps its pre-V2 name and meaning so the stored column
        # and existing callers keep working; the score lives in Phase 4.
        'hidden_fit': hidden['hidden'],
        'hidden_fit_reason': hidden['reason'],
        'hidden_signals': hidden['signals'],
        'title_is_obvious': hidden['title_is_obvious'],
        'signal_counts': {f: len(v) for f, v in family_hits.items()},
        'reasons': reasons,
    }


def is_data_automation(family, description='', title_text=''):
    """Retained for the pre-V2 callers and tests.

    ``DATA_AUTOMATION`` is no longer a family of its own — it folded into
    ``DATA_ENGINEERING`` (see ``LEGACY_FAMILY_ALIASES``). This still answers
    the original question: is this data-flavoured automation rather than QA
    test automation?
    """
    text = f'{title_text or ""} {clean_text(description)}'.lower()
    resolved = canonical_family(family)
    if resolved not in ('DATA_ENGINEERING', 'DATA_AUTOMATION'):
        return False
    hits = _signal_hits(text)
    if _is_qa_only(text, hits):
        return False
    return bool(hits.get('DATA_ENGINEERING'))
