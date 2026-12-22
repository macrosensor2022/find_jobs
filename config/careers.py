"""Career-family taxonomy (V2 §3, §4, §21).

Why this file exists
--------------------
The application was built as a single-lane Data Engineering filter. Three
layers enforced that lane: a data-only ``ROLE_TIERS`` list, a data-only anchor
set in ``services/role_classifier.py``, and a ``ROLE_AVOID`` blocklist that
contained the literal strings ``software engineer``, ``backend engineer``,
``full stack``, ``devops engineer`` and ``site reliability``.

Measured against the live scoring engine, that meant a fresh
``Software Engineer I`` posting was marked ineligible and dropped *before
storage*, and the ``ats`` source rejected 133 of 190 discovered postings as
ineligible per run. Widening the lane is the single highest-leverage change in
V2, and this module is where the widening is configured.

Design rules
------------
* **Recognition is not exact matching.** ``titles`` are recognition phrases
  fed to the classifier's containment + token-overlap logic, not an
  allow-list. "Data Platform Analyst II" still lands in a family.
* **Off-target is about the profile, not about seniority.** A front-end or
  mobile role is off-target because the candidate has no evidence for it. A
  ``Senior`` data engineer role is not off-target — it is the wrong *level*,
  and level is handled separately by ``services/experience.py`` and
  ``SENIORITY_REJECT``. Conflating the two is what put "software engineer" on
  a blocklist.
* **``fit_priority`` ranks, it does not gate.** All seven families are real
  targets (§29). Priority expresses how much direct evidence the candidate's
  background provides, so ranking can prefer a Data Engineer role over a
  Cloud role without making the Cloud role invisible.
* **Everything here is configuration.** Titles, signals, query variants and
  priorities are data, editable without touching classifier code (§3, §26).
"""

# ---------------------------------------------------------------------------
# The seven families (V2 §3)
# ---------------------------------------------------------------------------
# fit_priority:
#   1 — direct, documented experience (SQL/T-SQL/SSIS/ETL/BI/data quality)
#   2 — real but lighter evidence (Python/Java/AWS/FastAPI, NLP/ML/LLM/RAG
#       coursework and project work); a realistic early-career target, ranked
#       just below the lanes with production evidence
#
# `signals` are responsibility/technology phrases used to classify from the
# *description* (§4) and to detect hidden roles (§5) when the title gives
# nothing away.

CAREER_FAMILIES = {
    'SOFTWARE_ENGINEERING': {
        'label': 'Software Engineering',
        'short': 'SWE',
        'fit_priority': 2,
        'titles': [
            'software engineer', 'software development engineer', 'sde',
            'software engineer i', 'associate software engineer',
            'junior software engineer', 'software developer',
            'application developer', 'backend engineer',
            'backend software engineer', 'back end engineer',
            'back-end engineer', 'full stack engineer',
            'fullstack engineer', 'full-stack engineer',
            'platform software engineer', 'early career software engineer',
            'new grad software engineer', 'software engineering',
            'applications engineer', 'programmer analyst',
            # Universities, health systems and state employers title the same
            # job this way ("Software Applications Developer I", Texas A&M).
            'applications developer', 'software applications developer',
            'applications programmer',
        ],
        'query_variants': [
            'Software Engineer', 'Software Engineer I', 'Software Developer',
            'Software Development Engineer', 'Backend Engineer',
            'Application Developer', 'Associate Software Engineer',
            'New Grad Software Engineer', 'Applications Developer',
            'Programmer Analyst',
        ],
        'signals': [
            'python', 'java', 'rest api', 'apis', 'microservices', 'git',
            'backend', 'object-oriented', 'unit test', 'ci/cd',
            'software development life cycle', 'sdlc', 'code review',
            'fastapi', 'flask', 'spring', 'docker',
        ],
    },
    'AI_ENGINEERING': {
        'label': 'AI Engineering',
        'short': 'AI',
        'fit_priority': 2,
        'titles': [
            'ai engineer', 'ai/ml engineer', 'ai ml engineer',
            'applied ai engineer', 'applied ai software engineer',
            'ai applications engineer', 'ai application developer',
            'ai platform engineer', 'generative ai engineer', 'genai engineer',
            'llm engineer', 'ai solutions engineer', 'ai engineer i',
            'early career ai engineer', 'ai software engineer',
            'ai developer', 'ai engineering', 'forward deployed ai',
            'associate ai engineer', 'junior ai engineer',
            'ai evaluation engineer', 'llm evaluation engineer',
        ],
        'query_variants': [
            'AI Engineer', 'Applied AI Engineer', 'AI/ML Engineer',
            'AI Software Engineer', 'Generative AI Engineer',
            'LLM Engineer', 'AI Platform Engineer', 'Associate AI Engineer',
        ],
        'signals': [
            'llm', 'large language model', 'generative ai', 'genai', 'rag',
            'retrieval augmented', 'retrieval-augmented', 'embeddings',
            'vector database', 'vector store', 'prompt engineering',
            'openai', 'langchain', 'transformer', 'fine-tuning', 'fine tuning',
            'semantic search',
        ],
    },
    'MACHINE_LEARNING': {
        'label': 'Machine Learning',
        'short': 'ML',
        'fit_priority': 2,
        'titles': [
            'machine learning engineer', 'ml engineer', 'ml software engineer',
            'machine learning engineer i', 'applied machine learning engineer',
            'nlp engineer', 'computer vision engineer',
            'deep learning engineer', 'ml platform engineer',
            'machine learning', 'applied scientist', 'research engineer',
            'data scientist', 'data science', 'decision scientist',
            'mlops engineer', 'junior machine learning engineer',
            'associate machine learning engineer',
        ],
        'query_variants': [
            'Machine Learning Engineer', 'ML Engineer',
            'Machine Learning Engineer I', 'NLP Engineer',
            'Applied Machine Learning Engineer', 'ML Platform Engineer',
            'Deep Learning Engineer',
        ],
        'signals': [
            'machine learning', 'deep learning', 'nlp',
            'natural language processing', 'computer vision', 'pytorch',
            'tensorflow', 'scikit-learn', 'sklearn', 'model training',
            'model deployment', 'feature engineering', 'mlops',
            'model inference', 'classification model', 'neural network',
        ],
    },
    'DATA_ENGINEERING': {
        'label': 'Data Engineering',
        'short': 'DE',
        'fit_priority': 1,
        'titles': [
            'data engineer', 'data engineer i', 'junior data engineer',
            'associate data engineer', 'etl developer',
            'data integration engineer', 'data integration developer',
            'data pipeline engineer', 'data platform engineer',
            'analytics engineer', 'analytics engineering', 'data engineering',
            'data warehouse engineer', 'dataops', 'data ops',
            'data operations engineer', 'ssis developer',
            'azure data engineer', 'cloud data engineer',
            'data infrastructure engineer', 'backend data engineer',
            'data quality engineer', 'data warehouse developer',
            'etl engineer',
        ],
        'query_variants': [
            'Data Engineer', 'Data Engineer I', 'Junior Data Engineer',
            'Data Integration Engineer', 'ETL Developer',
            'Data Platform Engineer', 'Analytics Engineer',
            'Associate Data Engineer', 'Data Quality Engineer',
            'Data Warehouse Developer',
        ],
        'signals': [
            'etl', 'elt', 'data pipeline', 'data pipelines', 'data warehouse',
            'data mart', 'ssis', 'airflow', 'dbt', 'data modeling',
            'data ingestion', 'batch processing', 'data integration',
            'star schema', 'dimensional model', 'snowflake', 'databricks',
            'spark', 'sql',
            # Carried over from the pre-V2 DATA_AUTOMATION family, which folded
            # into Data Engineering. Without these an "Automation Engineer"
            # posting describing Azure Functions orchestration classified as
            # generic Software Engineering.
            'orchestration', 'workflow orchestration', 'azure function',
            'azure functions', 'azure data factory', 'power automate',
            'azure automation', 'data workflow', 'data workflows',
        ],
    },
    'DATABASE_DATA_PLATFORM': {
        'label': 'Database / Data Platform',
        'short': 'DB',
        'fit_priority': 1,
        'titles': [
            'database engineer', 'database developer', 'database administrator',
            'junior database administrator', 'database analyst',
            'sql developer', 'database systems engineer', 'dba',
            'sql programmer', 'sql server developer', 't-sql developer',
            'database reliability engineer',
        ],
        'query_variants': [
            'Database Engineer', 'Database Developer', 'SQL Developer',
            'Database Administrator', 'Junior Database Administrator',
            'Database Analyst', 'Database Systems Engineer',
        ],
        'signals': [
            'sql', 'sql server', 't-sql', 'tsql', 'stored procedure',
            'stored procedures', 'query optimization', 'query tuning',
            'indexing', 'database design', 'postgresql', 'mysql', 'oracle',
            'ssms', 'database schema', 'replication', 'pl/sql',
        ],
    },
    'ANALYTICS_BI': {
        'label': 'Analytics / BI',
        'short': 'BI',
        'fit_priority': 1,
        'titles': [
            'data analyst', 'bi analyst', 'business intelligence analyst',
            'business intelligence engineer', 'bi engineer', 'bi developer',
            'business intelligence developer', 'reporting analyst',
            'operations data analyst', 'product data analyst',
            'business systems analyst', 'systems analyst',
            'data quality analyst', 'data governance analyst',
            'analytics analyst', 'data analytics', 'insights analyst',
            'operations analyst',
            'power bi developer', 'tableau developer', 'business analyst',
            # Higher-ed and research employers: the data work is the same,
            # the title is not one a "data analyst" search returns first.
            'research data analyst', 'institutional research analyst',
        ],
        'query_variants': [
            'Data Analyst', 'Business Intelligence Analyst', 'BI Analyst',
            'Reporting Analyst', 'Business Systems Analyst',
            'Data Quality Analyst', 'Analytics Engineer',
            'Business Intelligence Developer', 'Research Data Analyst',
            'Institutional Research Analyst',
        ],
        'signals': [
            'power bi', 'tableau', 'looker', 'dax', 'dashboard', 'dashboards',
            'reporting', 'kpi', 'data quality', 'data governance',
            'business intelligence', 'ad hoc analysis', 'ad-hoc analysis',
            'excel', 'stakeholder', 'metrics', 'self-service reporting',
        ],
    },
    'CLOUD_INFRASTRUCTURE': {
        'label': 'Cloud / Infrastructure',
        'short': 'Cloud',
        'fit_priority': 2,
        'titles': [
            'cloud engineer', 'cloud software engineer',
            'cloud infrastructure engineer', 'devops engineer',
            'platform engineer', 'infrastructure engineer',
            'systems engineer', 'cloud operations engineer',
            'site reliability engineer', 'sre', 'cloud developer',
            'cloud automation engineer', 'cloud support engineer',
            'devops', 'build engineer', 'release engineer',
        ],
        'query_variants': [
            'Cloud Engineer', 'DevOps Engineer', 'Platform Engineer',
            'Infrastructure Engineer', 'Site Reliability Engineer',
            'Cloud Infrastructure Engineer', 'Systems Engineer',
        ],
        'signals': [
            'aws', 'azure', 'gcp', 'terraform', 'kubernetes', 'docker',
            'ci/cd', 'jenkins', 'ansible', 'infrastructure as code',
            'cloudformation', 'ec2', 's3', 'lambda', 'monitoring',
            'observability', 'linux', 'bash',
        ],
    },
}

# Four title forms were added on 2026-09-10 after token-aware matching landed.
# They were previously reaching a family only through a substring bug (the
# github_newgrad stub description contains "SimplifyJobs GitHub", and the old
# `'git' in text` test matched it, classifying every such posting as Software
# Engineering). With the bug fixed, 20 legitimately-targetable postings —
# "Data Science Analyst", "Data Analytics Engineering", "Data and AI
# Engineering New Grad" and similar — had no matching title phrase at all.
# Adding the phrases restores that coverage without restoring the bug.

FAMILY_ORDER = (
    'DATA_ENGINEERING',
    'ANALYTICS_BI',
    'DATABASE_DATA_PLATFORM',
    'AI_ENGINEERING',
    'MACHINE_LEARNING',
    'SOFTWARE_ENGINEERING',
    'CLOUD_INFRASTRUCTURE',
)

FAMILY_LABELS = {key: cfg['label'] for key, cfg in CAREER_FAMILIES.items()}


#: Signals too generic to imply a technical role on their own.
#:
#: "Some reporting in excel" on an Office Coordinator posting matched two
#: signals ('reporting', 'excel') and was flagged as a hidden data role.
#: Hidden-role detection therefore requires two *substantive* signals, not
#: two signals of any kind — a false-positive Hidden Gem is worse than a
#: missed one, because the whole section loses credibility (§25).
WEAK_SIGNALS = {
    'excel', 'reporting', 'dashboard', 'dashboards', 'metrics', 'kpi',
    'stakeholder', 'git', 'apis', 'monitoring', 'code review', 'unit test',
    'backend', 'docker', 'linux',
}


def is_weak_signal(signal):
    return signal in WEAK_SIGNALS


# ---------------------------------------------------------------------------
# Off-target titles (§8) — about the *profile*, never about level
# ---------------------------------------------------------------------------
# These are roles the candidate has no evidence for and has not asked for.
# Deliberately NOT here any more: software engineer, backend engineer,
# full stack, devops engineer, site reliability, cloud engineer — all of them
# are V2 target families, and blocklisting them was the primary defect this
# module fixes.
#
# Seniority is handled by SENIORITY_REJECT, not here: a "Senior Data Engineer"
# is a target family at the wrong level, and must be penalised as a level
# problem so the reason shown to the user is accurate.
OFF_TARGET_TITLES = [
    # Front-end / design / UX — no evidence in the profile
    'frontend', 'front-end', 'front end', 'ui developer', 'ui engineer',
    'react developer', 'angular developer', 'vue developer', 'web designer',
    'ux designer', 'ux researcher', 'graphic designer', 'web developer',
    # Mobile / games
    'ios developer', 'android developer', 'mobile developer',
    'game developer', 'unity developer',
    # Platform-specific stacks the profile does not cover
    'salesforce developer', 'wordpress', 'sharepoint developer',
    'servicenow developer', 'sap developer', 'abap',
    'dynamics developer', 'workday developer', 'peoplesoft',
    # Customer-facing / commercial engineering
    'sales engineer', 'solutions engineer', 'solution engineer',
    'support engineer', 'field engineer', 'customer success',
    'implementation consultant', 'growth engineer',
    # Adjacent specialisms outside the seven families
    'security engineer', 'penetration test', 'network engineer',
    'qa tester', 'qa engineer', 'test engineer',
    # Non-software engineering disciplines that share the word "engineer"
    'mechanical engineer', 'electrical engineer', 'civil engineer',
    'chemical engineer', 'industrial engineer', 'process engineer',
    'manufacturing engineer', 'quality engineer', 'design engineer',
    'project engineer', 'field service',
]

# Level markers that disqualify or heavily penalise a posting (§8). These are
# matched against the title by services/role_classifier.detect_seniority and
# the experience gate — kept here so the policy is stated in one place.
SENIORITY_REJECT = [
    'senior', 'sr.', 'staff', 'principal', 'lead', 'architect',
    'manager', 'director', 'head of', 'vp', 'vice president', 'chief',
    'distinguished', 'fellow',
]

# Employment types that are never the target (§8).
EXCLUDED_EMPLOYMENT = ['internship', 'intern', 'co-op', 'coop', 'part-time',
                       'temporary', 'contract', 'seasonal']

# Early-career markers that positively signal the target level (§8).
EARLY_CAREER_MARKERS = [
    'new grad', 'new graduate', 'university grad', 'university graduate',
    'entry level', 'entry-level', 'junior', 'jr.', 'associate',
    'early career', 'early-career', 'graduate program', 'rotational',
    'campus', 'emerging talent', 'trainee', 'apprentice',
]


# ---------------------------------------------------------------------------
# Derived views used by settings / the classifier
# ---------------------------------------------------------------------------
def families():
    """Family keys in display/preference order."""
    return list(FAMILY_ORDER)


def label_for(family):
    return FAMILY_LABELS.get(family, family)


def titles_for(family):
    return list(CAREER_FAMILIES.get(family, {}).get('titles', []))


def signals_for(family):
    return list(CAREER_FAMILIES.get(family, {}).get('signals', []))


def fit_priority(family):
    """1 or 2. Ranking weight only — never a gate."""
    return CAREER_FAMILIES.get(family, {}).get('fit_priority', 2)


def all_titles():
    """Every recognition phrase, longest first.

    Longest-first matters: "backend software engineer" must win over
    "software engineer", and "machine learning engineer" over
    "machine learning", so the more specific family is chosen.
    """
    seen = {}
    for family in FAMILY_ORDER:
        for title in titles_for(family):
            seen.setdefault(title, family)
    return sorted(seen.items(), key=lambda kv: len(kv[0]), reverse=True)


def title_to_family():
    """``{recognition phrase: family}``, longest phrase first."""
    return dict(all_titles())


def role_tiers():
    """``{tier: [phrases]}`` in the shape ``Config.ROLE_TIERS`` expects.

    Tier is derived from ``fit_priority`` so every one of the seven families
    lands in a tier. Previously only data roles had tiers, which left SWE, AI,
    Cloud and Business-Systems titles with ``role_tier = NULL`` — and
    ``realistic_filters`` required a non-NULL tier, so they were invisible on
    both Today and the Jobs list even when they scored well.
    """
    tiers = {}
    for family in FAMILY_ORDER:
        tier = fit_priority(family)
        tiers.setdefault(tier, [])
        tiers[tier].extend(titles_for(family))
    return tiers


def query_variants(selected=None):
    """Search-query variants per family (§21).

    Returns ``{family: [query, ...]}`` restricted to ``selected`` when given.
    Exact-title search alone misses most postings, so each family carries
    several phrasings.
    """
    keys = selected or FAMILY_ORDER
    return {
        family: list(CAREER_FAMILIES[family]['query_variants'])
        for family in keys if family in CAREER_FAMILIES
    }


def all_query_variants(selected=None, interleave=True):
    """A flat, de-duplicated list of query variants.

    Ordered **family-major by default**: one variant from each family, then
    the next from each, and so on. Any caller that truncates the list — the
    scheduler used to take the first twelve — therefore still covers every
    family. Grouping by family instead meant a truncated slice contained only
    Data Engineering and Analytics terms, which is why Database and Cloud
    showed one job each in the whole pool.

    Pass ``interleave=False`` for the grouped order when you want a family's
    variants together.
    """
    grouped = query_variants(selected)
    out, seen = [], set()
    if not interleave:
        for variants in grouped.values():
            for variant in variants:
                if variant not in seen:
                    seen.add(variant)
                    out.append(variant)
        return out

    rows = list(grouped.values())
    for index in range(max((len(v) for v in rows), default=0)):
        for variants in rows:
            if index < len(variants):
                variant = variants[index]
                if variant not in seen:
                    seen.add(variant)
                    out.append(variant)
    return out


def anchor_tokens():
    """Discriminating tokens for the classifier's token-overlap matching.

    The previous anchor set was data-only, with the comment "Pure SWE/backend
    /growth titles without a data anchor never overlap-match". That is exactly
    why ``Cloud Engineer`` and ``Business Systems Analyst`` classified to
    ``None``. Built from the family titles so it can never drift out of sync
    with the taxonomy again.
    """
    stop = {
        'i', 'ii', 'iii', 'new', 'grad', 'graduate', 'junior', 'jr',
        'associate', 'entry', 'level', 'early', 'career', 'engineer',
        'developer', 'analyst', 'specialist', 'administrator', 'programmer',
        'and', 'of', 'the', 'or',
    }
    tokens = set()
    for family in FAMILY_ORDER:
        for title in titles_for(family):
            for token in title.replace('/', ' ').replace('-', ' ').split():
                token = token.strip('.')
                if token and token not in stop and len(token) > 1:
                    tokens.add(token)
    return tokens
