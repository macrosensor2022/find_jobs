import os
import sys
import tempfile

from dotenv import load_dotenv

from config import careers, industries, locations

load_dotenv()


def _under_test():
    """True when this process is a test run.

    Importing ``backend.app`` runs migrations, backfills and a background
    rescore against whatever ``DATABASE_URL`` resolves to. Without this guard
    the default is ``instance/jobs.db`` — so simply running the suite would
    migrate and rewrite the user's real job data. Setting ``DATABASE_URL``
    explicitly always wins, so this only affects the unset default.
    """
    if os.getenv('JOBTRACKER_TEST') == '1':
        return True
    if 'PYTEST_CURRENT_TEST' in os.environ:
        return True
    # `python -m unittest` / `python -m pytest` leave the runner's package name
    # on __main__. This is exact where argv[0] is not: on Windows/conda argv[0]
    # comes through as the literal string "python.exe -m unittest".
    main = sys.modules.get('__main__')
    if getattr(main, '__package__', None) in ('unittest', 'pytest', '_pytest'):
        return True

    entry = (sys.argv[0] or '').replace('\\', '/').lower()
    if os.path.basename(entry) in ('pytest', 'py.test', 'pytest.exe'):
        return True
    return any(
        token in entry for token in ('unittest', 'pytest', 'py.test', 'nose')
    )


def env_is_set(name):
    """True when this environment variable was explicitly provided.

    Config precedence across the app is:

        explicit environment variable  >  stored DB preference  >  code default

    Distinguishing "explicitly set to the default value" from "not set" is the
    whole point: without it, a preference row seeded once on first run silently
    overrode ``.env`` forever, so editing ``SCHEDULE_ENABLED`` did nothing.
    """
    return name in os.environ and os.environ[name].strip() != ''


UNDER_TEST = _under_test()
_DEFAULT_DB = (
    f"sqlite:///{os.path.join(tempfile.gettempdir(), 'jobtracker_test.db')}"
    if UNDER_TEST else 'sqlite:///jobs.db'
)


class Config:
    # Left as a known development value when unset. `backend/app.py` warns at
    # startup so it cannot silently become a deployment's real secret.
    DEV_SECRET_KEY = 'dev-secret-key-change-in-production'
    SECRET_KEY = os.getenv('SECRET_KEY') or DEV_SECRET_KEY
    SQLALCHEMY_DATABASE_URI = os.getenv('DATABASE_URL', _DEFAULT_DB)
    TESTING_MODE = UNDER_TEST
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # SQLite under a background scrape + a live UI.
    #
    # `timeout` makes a writer wait for the lock instead of raising
    # "database is locked" immediately, which is what used to abort a long
    # rescore mid-run. `pool_pre_ping` drops connections a crashed thread left
    # behind, and `check_same_thread` lets the scrape thread use the pool.
    # WAL journal mode (set per-connection in backend/app.py) lets the UI keep
    # reading while the scrape writes.
    SQLITE_BUSY_TIMEOUT_SECONDS = float(os.getenv('SQLITE_BUSY_TIMEOUT_SECONDS', '30'))
    SQLALCHEMY_ENGINE_OPTIONS = {
        'connect_args': {
            'check_same_thread': False,
            'timeout': SQLITE_BUSY_TIMEOUT_SECONDS,
        },
        'pool_pre_ping': True,
    }
    PORT = int(os.getenv('PORT', 8080))
    
    # Default profile info (§4.1)
    DEFAULT_NAME = os.getenv('DEFAULT_NAME', 'Vinay Varshigan SJ')
    # LinkedIn export contact; school mail still used on some resumes
    DEFAULT_EMAIL = os.getenv('DEFAULT_EMAIL', 'varsvinay911@gmail.com')
    DEFAULT_GITHUB_URL = os.getenv('DEFAULT_GITHUB_URL', 'https://github.com/macrosensor2022')
    DEFAULT_LINKEDIN_URL = os.getenv(
        'DEFAULT_LINKEDIN_URL',
        'https://www.linkedin.com/in/vinaysj2003/',
    )
    # Seeded on first run only — the Profile page owns this afterwards
    # (invariant 8). Widened from the DE/Analytics/BI-only lane to the seven
    # V2 career families.
    DEFAULT_TARGET_ROLE = os.getenv(
        'DEFAULT_TARGET_ROLE',
        'Software / AI / ML / Data / Database / Analytics / Cloud Engineering '
        '— Full-Time Early Career',
    )
    # Synced from LinkedIn PDF export Profile (1).pdf — Aug 19, 2026
    PROFILE_SUMMARY = (
        "Data Engineering Co-op @ Bangor Savings Bank (Jul–Aug 2026, Bangor ME): "
        "T-SQL audit framework for SQL Server service accounts (Agent, SSISDB, credentials, "
        "proxies, roles, sessions); extended production data mart with DimTags via SQL Server + SSIS; "
        "ETL package updates, data-quality filters, Git/Azure DevOps production promotions; "
        "partnered with Data & Analytics / Reporting for BI-facing pipelines. "
        "MS CS @ Northeastern (Sep 2025–May 2027), Portland ME / Boston. "
        "RA – Steelcase conversational intelligence (Feb–May 2026, Roux Working Lab: AI/NLP, embeddings). "
        "GTA – Algorithms (Jan–Apr 2026). "
        "Prior: Data Science Intern @ Besant (Python, MySQL, Power BI, ETL, Fernet); "
        "Software Developer Intern @ Bluebase (Flask on AWS EC2, Nginx, Linux). "
        "Stack: Python | SQL | SQL Server | T-SQL | SSIS | Azure | Azure DevOps | AWS | "
        "ETL | Data Modeling | Power BI | AI/NLP | ML | Git. "
        "Top skills on LinkedIn: Microsoft 365 Copilot, SSMS, Azure DevOps."
    )

    GITHUB_PROFILE = os.getenv('GITHUB_PROFILE', 'https://github.com/macrosensor2022')
    RESUME_PATH = os.getenv('RESUME_PATH', '')
    
    # LinkedIn crawl seeds — TARGET_STATES metros (more locations, not harder paging).
    LINKEDIN_LOCATIONS = [
        "Portland, Maine",
        "Bangor, Maine",
        "Boston, Massachusetts",
        "Hartford, Connecticut",
        "Newark, New Jersey",
        "Dallas, Texas",
        "Austin, Texas",
        "Houston, Texas",
        "New York, New York",
        "Philadelphia, Pennsylvania",
        "Baltimore, Maryland",
        "Arlington, Virginia",
        "Washington, DC",
        "Charlotte, North Carolina",
        "Nashville, Tennessee",
        "Columbus, Ohio",
        "Minneapolis, Minnesota",
        "Phoenix, Arizona",
        "Salt Lake City, Utah",
        "Denver, Colorado",
        "United States",
        "Remote",
    ]
    LINKEDIN_JOB_TYPES = ['F']  # full-time only (no internship filter)

    # Seeking FT new-grad roles — drop co-op / internship titles in match + scrapers
    SEEKING_FULL_TIME_NEW_GRAD = True

    # Legacy alias used by older scrapers. The live ranking path uses
    # PREFERRED_STATES from user preferences (editable in the UI).
    TARGET_STATES = [
        'MA', 'ME', 'CT', 'NJ', 'TX', 'NY', 'PA', 'MD', 'VA', 'DC',
    ]
    # Empty by default. This used to be ['CA', 'WA', 'OR'], applied to every
    # search — which removed a large share of the AI/ML and software postings
    # that V2 adds as target families. Still configurable per user.
    EXCLUDED_STATES = [
        s.strip().upper() for s in os.getenv('EXCLUDED_STATES', '').split(',')
        if s.strip()
    ]

    METRO_FLAGS = {
        '25540': 'high_opportunity',  # Hartford CT
        '16740': 'high_opportunity',  # Charlotte NC
        '18140': 'high_opportunity',  # Columbus OH
        '19100': 'high_volume',       # Dallas–Fort Worth
        '14460': 'high_competition',  # Boston MA
    }
    DE_SOC_CODES = ['15-1243', '15-2051', '15-1211']

    # ATS-direct boards (Greenhouse / Lever / Ashby) — sponsor-dense employers.
    #
    # Every slug here must resolve to HTTP 200 on the platform's public API.
    # `python scripts/verify_ats_boards.py` checks them; `AtsBoardScraper`
    # reports any that break at run time instead of quietly returning zero.
    #
    # Removed 2026-09-10 after verifying all four platforms return 404 for
    # them (the employers have left public Greenhouse/Lever): shopify,
    # lever/netflix, fidelity, wayfair, chewy. No replacement slug was
    # invented for them.
    ATS_BOARDS = [
        {'platform': 'greenhouse', 'slug': 'toast', 'company': 'Toast', 'hint': 'Boston, MA'},
        {'platform': 'greenhouse', 'slug': 'hubspot', 'company': 'HubSpot', 'hint': 'Cambridge, MA'},
        {'platform': 'greenhouse', 'slug': 'cloudflare', 'company': 'Cloudflare', 'hint': 'Austin, TX'},
        {'platform': 'greenhouse', 'slug': 'twilio', 'company': 'Twilio', 'hint': 'Austin, TX'},
        {'platform': 'greenhouse', 'slug': 'datadog', 'company': 'Datadog', 'hint': 'New York, NY'},
        {'platform': 'greenhouse', 'slug': 'stripe', 'company': 'Stripe', 'hint': 'Remote'},
        {'platform': 'greenhouse', 'slug': 'airbnb', 'company': 'Airbnb', 'hint': 'Remote'},
        {'platform': 'greenhouse', 'slug': 'duolingo', 'company': 'Duolingo', 'hint': 'Pittsburgh, PA'},
        {'platform': 'ashby', 'slug': 'ramp', 'company': 'Ramp', 'hint': 'New York, NY'},
        # Lever boards — every slug below returned HTTP 200 with a non-empty
        # payload when checked on 2026-09-10. The previous only Lever entry
        # (netflix) had been a dead 404 for an unknown length of time, which
        # left the Lever adapter untested against live data.
        {'platform': 'lever', 'slug': 'palantir', 'company': 'Palantir Technologies', 'hint': 'Denver, CO'},
        {'platform': 'lever', 'slug': 'spotify', 'company': 'Spotify', 'hint': 'New York, NY'},
        {'platform': 'lever', 'slug': 'matchgroup', 'company': 'Match Group', 'hint': 'Dallas, TX'},
        # Common public boards in target metros (slugs verified via public API)
        {'platform': 'greenhouse', 'slug': 'indeed', 'company': 'Indeed', 'hint': 'Austin, TX'},
        {'platform': 'greenhouse', 'slug': 'dropbox', 'company': 'Dropbox', 'hint': 'Remote'},

        # ---- Phase 6: industry diversification -------------------------
        # Every slug below returned HTTP 200 with a non-empty payload when
        # probed on 2026-09-14, and was kept only after confirming the board
        # actually carries the lanes we were short on. Between them these 20
        # boards list 12 Database-flavoured and 128 Cloud/Infrastructure roles
        # -- the two families that showed a single job each pool-wide.
        #
        # They also widen industry coverage well beyond consumer tech:
        # logistics, supply chain, industrial automation, robotics, defense,
        # aerospace, healthcare technology, laboratory/biotech, utilities and
        # environmental.
        {'platform': 'greenhouse', 'slug': 'samsara', 'company': 'Samsara', 'hint': 'Industrial IoT / fleet operations'},
        {'platform': 'greenhouse', 'slug': 'flexport', 'company': 'Flexport', 'hint': 'Logistics / freight'},
        {'platform': 'greenhouse', 'slug': 'project44', 'company': 'project44', 'hint': 'Supply chain visibility'},
        {'platform': 'greenhouse', 'slug': 'fourkites', 'company': 'FourKites', 'hint': 'Supply chain / logistics'},
        {'platform': 'greenhouse', 'slug': 'nuro', 'company': 'Nuro', 'hint': 'Autonomous transportation'},
        {'platform': 'greenhouse', 'slug': 'astranis', 'company': 'Astranis', 'hint': 'Aerospace / satellites'},
        {'platform': 'greenhouse', 'slug': 'pathrobotics', 'company': 'Path Robotics', 'hint': 'Industrial automation / robotics'},
        {'platform': 'greenhouse', 'slug': 'vannevarlabs', 'company': 'Vannevar Labs', 'hint': 'Defense technology'},
        {'platform': 'greenhouse', 'slug': 'komodohealth', 'company': 'Komodo Health', 'hint': 'Healthcare technology'},
        {'platform': 'greenhouse', 'slug': 'ginkgobioworks', 'company': 'Ginkgo Bioworks', 'hint': 'Laboratory / biotech'},
        {'platform': 'lever', 'slug': 'shieldai', 'company': 'Shield AI', 'hint': 'Defense / aerospace'},
        {'platform': 'lever', 'slug': 'arcadia', 'company': 'Arcadia', 'hint': 'Utilities / energy data'},
        {'platform': 'ashby', 'slug': 'abridge', 'company': 'Abridge', 'hint': 'Healthcare technology'},
        {'platform': 'ashby', 'slug': 'sardine', 'company': 'Sardine', 'hint': 'Financial services / fraud'},
        {'platform': 'ashby', 'slug': 'watershed', 'company': 'Watershed', 'hint': 'Environmental / climate'},
        {'platform': 'ashby', 'slug': 'vanta', 'company': 'Vanta', 'hint': 'Security compliance'},
        {'platform': 'ashby', 'slug': 'cohere', 'company': 'Cohere', 'hint': 'AI research'},
        {'platform': 'ashby', 'slug': 'linear', 'company': 'Linear', 'hint': 'Developer tools'},
        {'platform': 'ashby', 'slug': 'openai', 'company': 'OpenAI', 'hint': 'AI research'},
        {'platform': 'ashby', 'slug': 'runway', 'company': 'Runway', 'hint': 'AI / media'},
    ]

    # Legacy location strings for post-filter (prefer TARGET_STATES)
    # ---- Locations (V2 §7) -----------------------------------------------
    # Grouped, per-state city lists live in `config/locations.py` so the
    # discovery matrix can iterate them (§20) and the user can multi-select
    # them (§26). The pre-V2 config was a flat list of states and metros.
    #
    # Groups are additive, never restrictive — §7: "Do not restrict results to
    # these cities." NATIONWIDE covers everything else.
    LOCATION_GROUPS = locations.ALL_GROUPS
    LOCATION_GROUP_LABELS = locations.GROUP_LABELS
    ENABLED_LOCATION_GROUPS = list(locations.DEFAULT_GROUPS)

    # Loose match tokens (city + state name + state code) for the keyword and
    # location filters, which compare posting location text.
    TARGET_LOCATIONS = locations.match_tokens()
    # "City, ST" strings for the discovery matrix.
    DISCOVERY_LOCATIONS = locations.search_locations()

    # ---- Search keywords (V2 §21) ----------------------------------------
    # Derived from the seven career families rather than hand-written. The old
    # list was 21 Data Engineering phrases with **no Database and no Cloud
    # terms at all**, which is why those two families showed one job each in
    # the entire pool — we were never asking for them.
    #
    # Ordered family-major, so even a truncated slice covers every family
    # instead of exhausting the first one. `services/discovery` rotates
    # through the full set across scheduled runs.
    SEARCH_KEYWORDS = careers.all_query_variants()

    # How many (term, location) pairs one scheduled run attempts.
    DISCOVERY_QUERY_BUDGET = int(os.getenv('DISCOVERY_QUERY_BUDGET', '24'))

    # How many postings one scheduled run may enrich from their employer ATS.
    # Bounded so a run stays predictable; the rest are picked up next time,
    # freshest first.
    ENRICHMENT_BUDGET_PER_RUN = int(os.getenv('ENRICHMENT_BUDGET_PER_RUN', '40'))

    # Kept for optional intern scrapes (github_intern) — not used in default FT scrape
    SEARCH_KEYWORDS_INTERN = [
        "Data Engineer Co-op",
        "Data Science Co-op",
        "Data Analyst Co-op",
        "Analytics Co-op",
        "BI Co-op",
        "Data Engineer Intern",
        "Data Science Intern",
        "Data Analyst Intern",
        "Machine Learning Intern",
        "AI Engineer Intern",
        "BI Intern",
        "Power BI Intern",
        "NLP Intern",
    ]
    
    # NUWorks credentials (set via environment variables for security)
    NUWORKS_USERNAME = os.getenv('NUWORKS_USERNAME', '')
    NUWORKS_PASSWORD = os.getenv('NUWORKS_PASSWORD', '')
    
    # Job sources
    JOB_SOURCES = {
        'nuworks': 'https://northeastern-csm.symplicity.com/students/',
        'linkedin': 'https://www.linkedin.com/jobs/',
        'remoteok': 'https://remoteok.com/',
        'indeed': 'https://www.indeed.com/',
        'themuse': 'https://www.themuse.com/',
        'adzuna': 'https://www.adzuna.com/',
        'jsearch': 'https://jsearch.p.rapidapi.com/',
    }
    
    # Adzuna API credentials (optional) — free ~1000 calls/month
    ADZUNA_APP_ID = os.getenv('ADZUNA_APP_ID', '')
    ADZUNA_APP_KEY = os.getenv('ADZUNA_APP_KEY', '')
    MAX_ADZUNA_CALLS = int(os.getenv('MAX_ADZUNA_CALLS', '20'))
    ADZUNA_COUNTRIES = ['us', 'in']
    ADZUNA_LOCATIONS_US = [
        'Boston, MA', 'Dallas, TX', 'Austin, TX', 'Hartford, CT',
        'Charlotte, NC', 'Remote',
    ]
    ADZUNA_LOCATIONS_IN = [
        'Bangalore', 'Hyderabad', 'Chennai', 'Mumbai', 'Pune', 'Remote',
    ]

    # JSearch (RapidAPI / OpenWeb Ninja) — free ~200 calls/month; use sparingly
    JSEARCH_API_KEY = os.getenv('JSEARCH_API_KEY', '')
    JSEARCH_HOST = os.getenv('JSEARCH_HOST', 'jsearch.p.rapidapi.com')
    JSEARCH_BASE_URL = os.getenv(
        'JSEARCH_BASE_URL',
        'https://jsearch.p.rapidapi.com/search',
    )
    MAX_JSEARCH_CALLS = int(os.getenv('MAX_JSEARCH_CALLS', '8'))
    JSEARCH_CORE_ROLES = [
        'Data Engineer',
        'Analytics Engineer',
        'ETL Developer',
        'Data Engineer Intern',
    ]
    JSEARCH_QUERIES = [
        'Data Engineer in Boston, MA, USA',
        'Data Engineer in Dallas, TX, USA',
        'Data Engineer Intern in United States',
        'Analytics Engineer in Austin, TX, USA',
        'Data Engineer in Bangalore, India',
        'Data Engineer in Hyderabad, India',
        'ETL Developer in Chennai, India',
        'Data Engineer Intern in India',
    ]

    # SimplifyJobs / Pitt CSC public GitHub listing feeds (no API key)
    GITHUB_SIMPLIFY_FEEDS = [
        {
            'kind': 'newgrad',
            'job_type': 'full-time',
            'url': (
                'https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/'
                'dev/.github/scripts/listings.json'
            ),
        },
        {
            'kind': 'intern',
            'job_type': 'internship',
            'url': (
                'https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/'
                'dev/.github/scripts/listings.json'
            ),
        },
    ]
    
    # ---- Profile matcher (§4.2, §4.3, §5.3) -------------------------------------
    # Weighted skill list built from the owner's experience and target lane.
    # HIGH = 15, MED = 8-10, role-level terms = 8-15, intern/co-op demoted to 5.
    _default_skills = {
        # HIGH — Bangor DE co-op + LinkedIn export (Aug 2026)
        'python': 15,
        'sql': 15,
        'sql server': 15,
        'mssql': 15,
        't-sql': 15,
        'tsql': 15,
        'ssis': 15,
        'ssisdb': 12,
        'sql server agent': 10,
        'azure devops': 12,
        'devops': 8,
        'mysql': 12,
        'etl': 15,
        'data pipeline': 15,
        'data pipelines': 15,
        'data mart': 14,
        'data modeling': 15,
        'data model': 12,
        'star schema': 15,
        'dimensional modeling': 15,
        'dimension': 8,
        'business intelligence': 15,
        'power bi': 15,
        'dashboard': 12,
        'dashboards': 12,
        'reporting': 10,
        'aws': 12,
        'ec2': 10,
        'cloud': 10,
        'ai': 12,
        'nlp': 12,
        'natural language processing': 12,
        'conversational ai': 12,
        'embeddings': 10,
        'llm': 12,
        'llms': 12,
        'machine learning': 12,
        'deep learning': 10,
        'data science': 12,
        'data engineer': 15,
        'data engineering': 15,
        'data analyst': 12,
        'data analysis': 10,
        'banking': 10,
        'financial services': 8,
        'fintech': 6,
        
        # MED — supporting skills (LinkedIn + resumes)
        'numpy': 8,
        'pandas': 10,
        'matplotlib': 6,
        'flask': 8,
        'java': 8,
        'c++': 6,
        'rest api': 8,
        'rest apis': 8,
        'api': 6,
        'postman': 6,
        'linux': 8,
        'nginx': 6,
        'gunicorn': 6,
        'performance tuning': 8,
        'index management': 8,
        'data cleaning': 8,
        'data preprocessing': 8,
        'data quality': 10,
        'cryptography': 6,
        'web development': 6,
        'web application': 6,
        'microsoft 365': 5,
        'copilot': 4,
        'ssms': 8,
        
        # Data tools
        'spark': 8,
        'hadoop': 6,
        'airflow': 8,
        'kafka': 8,
        'snowflake': 8,
        'dbt': 8,
        'postgresql': 8,
        'pymysql': 6,
        'mongodb': 6,
        'redis': 6,
        'database': 6,
        'tableau': 8,
        'jupyter': 5,
        'excel': 5,
        
        # Cloud & DevOps — Azure boosted for Bangor stack
        'azure': 14,
        'gcp': 8,
        'docker': 8,
        's3': 6,
        'glue': 6,
        'vpc': 5,
        'auto scaling': 5,
        'git': 8,
        'ci/cd': 10,
        
        # AI/ML frameworks
        'pytorch': 10,
        'tensorflow': 10,
        'scikit-learn': 8,
        'sklearn': 8,
        'transformer': 10,
        'bert': 10,
        'computer vision': 8,
        'langchain': 8,
        'dbscan': 6,
        'clustering': 6,
        'sentiment analysis': 8,
        
        # Role-level terms — full-time new-grad is the default (MS CS, May 2027)
        'full-time': 10,
        'full time': 10,
        'new grad': 12,
        'new graduate': 12,
        'entry level': 12,
        'entry-level': 12,
        'associate': 8,
        'early career': 10,
        'junior': 10,
        'engineer i': 8,
        'graduate': 8,
        
        # Intern/co-op — demoted; full-time new-grad is the default search.
        'intern': 2,
        'internship': 2,
        'co-op': 2,
        'coop': 2,
    }
    
    _env_skills = os.getenv('PROFILE_MATCHER_SKILLS')
    if _env_skills:
        import json
        try:
            PROFILE_MATCHER_SKILLS = json.loads(_env_skills)
        except json.JSONDecodeError:
            PROFILE_MATCHER_SKILLS = _default_skills
    else:
        PROFILE_MATCHER_SKILLS = _default_skills
    
    # Negative keywords (reduce match_score)
    _default_negative = {
        'senior': -8,
        'sr.': -8,
        'staff': -8,
        'principal': -10,
        'lead': -5,
        'manager': -6,
        '5+ years': -10,
        '7+ years': -15,
        '10+ years': -20,
        'director': -12,
        'vp': -12,
        'phd required': -8,
        'security clearance': -15,
        'us citizen only': -15,
        'us citizens only': -15,
    }
    
    _env_negative = os.getenv('PROFILE_MATCHER_NEGATIVE_KEYWORDS')
    if _env_negative:
        import json
        try:
            PROFILE_MATCHER_NEGATIVE_KEYWORDS = json.loads(_env_negative)
        except json.JSONDecodeError:
            PROFILE_MATCHER_NEGATIVE_KEYWORDS = _default_negative
    else:
        PROFILE_MATCHER_NEGATIVE_KEYWORDS = _default_negative
    
    PROFILE_MATCHER_MAX_SCORE = int(os.getenv('PROFILE_MATCHER_MAX_SCORE', 150))

    # Experience gate — Vinay has <1yr professional (intern + Bangor DE co-op).
    # Hard-drop postings requiring >= EXP_HARD_DROP_YEARS or senior titles.
    EXP_YEARS = float(os.getenv('EXP_YEARS', '0.75'))
    EXP_HARD_DROP_YEARS = float(os.getenv('EXP_HARD_DROP_YEARS', '3'))
    EXP_SOFT_PENALTY = int(os.getenv('EXP_SOFT_PENALTY', '12'))   # match_score points
    EXP_EARLY_CAREER_BOOST = int(os.getenv('EXP_EARLY_CAREER_BOOST', '15'))
    
    # ---- OPT-specific thresholds (§5.3, §5.4) -----------------------------------
    
    # match_score >= this → opt_field_related = True
    OPT_FIELD_MATCH_MIN = int(os.getenv('OPT_FIELD_MATCH_MIN', 40))
    
    # "Apply fast" freshness badge threshold (hours)
    FRESHNESS_FAST_HOURS = int(os.getenv('FRESHNESS_FAST_HOURS', 24))
    
    # ---- NUWorks: disabled from the normal workflow (code kept, isolated) ------
    #
    # ONE switch. There were briefly two — `NUWORKS_ENABLED`, checked by
    # `init_nuworks()` and the /api/nuworks routes, and `ENABLE_NUWORKS`, read
    # only by the source registry — so setting the documented one passed the
    # source-health check and still raised "NUWorks is disabled" at init.
    #
    # `NUWORKS_ENABLED` is authoritative and is what .env.example documents.
    # `ENABLE_NUWORKS` is accepted as an alias so the ENABLE_<SOURCE> spelling
    # used by the other ten sources keeps working, but everything reads this
    # single attribute.
    NUWORKS_ENABLED = os.getenv(
        'NUWORKS_ENABLED', os.getenv('ENABLE_NUWORKS', 'false')
    ).lower() == 'true'

    # ---- Candidate profile (authoritative; seeds the DB on first run) ----------
    # The authoritative candidate education record. `GRAD_DATE` below is
    # derived from it, so the expected graduation date exists in exactly one
    # place. It previously lived here as '2027-05-01', again as a literal in
    # backend/app.py, and as Dec 2027 in PROFILE_SUMMARY and the stored
    # profile — three sources, two answers.
    #
    # Confirmed by the user on 2026-09-10 as **May 2027**, matching the V2
    # spec (§2). PROFILE_SUMMARY and the stored profile row were corrected to
    # agree. This date drives the OPT timeline and the early-career experience
    # gate, so the three sources must never disagree again.
    EDUCATION = [
        {
            'degree': 'MS',
            'field': 'Computer Science',
            'school': 'Northeastern University',
            'gpa': 4.0,
            # Sep 2025 - May 2027. User-confirmed 2026-09-10.
            'end_date': '2027-05-15',
            'is_current': True,
        },
        {
            # Named by the user in the V2 spec (§2); previously unrecorded.
            'degree': 'B.E.',
            'field': 'Computer Science and Engineering',
            'school': 'Sri Venkateswara College of Engineering / Anna University',
            'gpa': None,
            'end_date': None,
            'is_current': False,
        },
    ]

    # ---- Work authorization (V2 §2, §16) ---------------------------------
    # Stated by the user, not inferred. These describe the *candidate*; a
    # job's sponsorship status is assessed separately from its own text by
    # services/sponsorship.py and is `unknown` without evidence.
    WORK_AUTHORIZATION = {
        'status': 'F-1',
        'country': 'US',
        'is_international_student': True,
        'opt_eligible': True,          # after graduation
        'stem_opt_eligible': True,     # MS CS is a STEM field
        'needs_future_sponsorship': True,
        'has_permanent_authorization': False,
    }

    # Structured from PROFILE_SUMMARY already stored in this file. Nothing invented.
    EXPERIENCE = [
        {
            'title': 'Data Engineering Co-op',
            'company': 'Bangor Savings Bank',
            'location': 'Bangor, ME',
            'start_date': '2026-07-01',
            'end_date': '2026-08-31',
            'employment_type': 'co-op',
            'description': (
                'T-SQL audit framework for SQL Server service accounts (Agent, SSISDB, '
                'credentials, proxies, roles, sessions); extended production data mart '
                'with DimTags via SQL Server + SSIS; ETL package updates, data-quality '
                'filters, Git/Azure DevOps production promotions; partnered with Data & '
                'Analytics / Reporting for BI-facing pipelines.'
            ),
            'skills_used': [
                'SQL Server', 'T-SQL', 'SSIS', 'Azure DevOps', 'ETL', 'Data Modeling',
            ],
        },
        {
            'title': 'Research Assistant – Conversational Intelligence',
            'company': 'Steelcase / Roux Working Lab',
            'location': 'Portland, ME',
            'start_date': '2026-02-01',
            'end_date': '2026-05-31',
            'employment_type': 'research',
            'description': 'Conversational intelligence research: AI/NLP, embeddings.',
            'skills_used': ['Python', 'NLP', 'Embeddings', 'Machine Learning'],
        },
        {
            'title': 'Graduate Teaching Assistant – Algorithms',
            'company': 'Northeastern University',
            'location': 'Boston, MA',
            'start_date': '2026-01-01',
            'end_date': '2026-04-30',
            'employment_type': 'part-time',
            'description': 'Graduate teaching assistant for Algorithms.',
            'skills_used': ['Python'],
        },
        {
            'title': 'Data Science Intern',
            'company': 'Besant',
            'location': None,
            'start_date': None,
            'end_date': None,
            'employment_type': 'internship',
            'description': 'Python, MySQL, Power BI, ETL, Fernet.',
            'skills_used': ['Python', 'MySQL', 'Power BI', 'ETL'],
        },
        {
            'title': 'Software Developer Intern',
            'company': 'Bluebase',
            'location': None,
            'start_date': None,
            'end_date': None,
            'employment_type': 'internship',
            'description': 'Flask on AWS EC2, Nginx, Linux.',
            'skills_used': ['Python', 'Flask', 'AWS', 'Linux'],
        },
    ]

    # Skills the candidate can actually claim. Category drives dimension scoring.
    @classmethod
    def grad_date(cls):
        """Expected graduation, derived from EDUCATION — the single source.

        Returns a ``datetime.date`` or ``None``. Used to seed a new profile;
        once a profile exists, the stored value is authoritative and the UI
        owns it.
        """
        from datetime import date as _date

        for entry in cls.EDUCATION:
            if entry.get('is_current') and entry.get('end_date'):
                try:
                    return _date.fromisoformat(entry['end_date'])
                except (TypeError, ValueError):
                    return None
        return None

    PROFILE_SKILLS = [
        ('Python', 'language', 5),
        ('SQL', 'language', 5),
        ('Java', 'language', 3),
        ('C', 'language', 2),
        ('C++', 'language', 2),
        ('T-SQL', 'language', 4),
        ('Azure', 'cloud', 5),
        ('Azure SQL', 'cloud', 4),
        ('Azure DevOps', 'devops', 4),
        ('AWS', 'cloud', 3),
        ('SQL Server', 'database', 5),
        ('SSIS', 'etl', 5),
        ('ETL', 'etl', 5),
        ('ELT', 'etl', 4),
        ('Data Engineering', 'domain', 5),
        ('Data Pipelines', 'domain', 5),
        ('Data Quality', 'domain', 4),
        ('Data Validation', 'domain', 4),
        ('Data Warehousing', 'domain', 4),
        ('Data Modeling', 'domain', 4),
        ('Spark', 'bigdata', 3),
        ('Hadoop', 'bigdata', 2),
        ('Databricks', 'bigdata', 2),
        ('Power BI', 'bi', 5),
        ('Machine Learning', 'ml', 3),
        ('NLP', 'ml', 3),
        ('Transformers', 'ml', 2),
        ('BERT', 'ml', 2),
        ('Embeddings', 'ml', 2),
        ('TensorFlow', 'ml', 2),
        ('PyTorch', 'ml', 2),
        ('Git', 'tooling', 4),
        ('GitHub', 'tooling', 3),
        ('Docker', 'devops', 3),
        ('Cloud Computing', 'cloud', 3),
        ('DevOps', 'devops', 3),
        # Named in the V2 spec (§2, §14) and previously absent, so postings
        # asking for them scored no skill match at all.
        ('Bash', 'language', 3),
        ('FastAPI', 'framework', 3),
        ('LLM', 'ml', 3),
        ('RAG', 'ml', 3),
        ('APIs', 'domain', 4),
        ('REST API', 'domain', 4),
        ('Data Integration', 'domain', 4),
        ('Linux', 'tooling', 3),
        ('CI/CD', 'devops', 3),
    ]

    # ---- Career families & role tiers (V2 §3) ---------------------------
    # The seven career families live in `config/careers.py`. ROLE_TIERS is
    # derived from them so every target family lands in a tier.
    #
    # Before V2 this was a hand-written data-only list, so SWE, AI, Cloud and
    # Business-Systems titles classified to `role_tier = NULL` — and
    # `briefing.realistic_filters` required a non-NULL tier, which made them
    # invisible on Today *and* on the Jobs list even when they scored well.
    CAREER_FAMILIES = careers.CAREER_FAMILIES
    CAREER_FAMILY_ORDER = careers.FAMILY_ORDER
    CAREER_FAMILY_LABELS = careers.FAMILY_LABELS

    # Families included in the default dashboard. All seven by default (§29);
    # editable per user as a multi-select (§26).
    ENABLED_CAREER_FAMILIES = list(careers.FAMILY_ORDER)

    ROLE_TIERS = careers.role_tiers()
    # Discriminating tokens for the classifier's token-overlap matching,
    # derived from the family titles so it cannot drift from the taxonomy.
    CAREER_ANCHOR_TOKENS = careers.anchor_tokens()

    # Titles that are a poor fit regardless of keyword overlap.
    #
    # This is about the *profile*, never about level. It no longer contains
    # 'software engineer', 'backend engineer', 'full stack', 'devops engineer'
    # or 'site reliability': those are V2 target families, and blocklisting
    # them made a fresh `Software Engineer I` posting ineligible before it was
    # ever stored. Level is handled by SENIORITY_REJECT + services/experience,
    # so an over-senior posting is reported as the wrong *level* rather than
    # the wrong role.
    ROLE_AVOID = careers.OFF_TARGET_TITLES
    SENIORITY_REJECT = careers.SENIORITY_REJECT
    EARLY_CAREER_MARKERS = careers.EARLY_CAREER_MARKERS
    EXCLUDED_EMPLOYMENT = careers.EXCLUDED_EMPLOYMENT

    ROLE_TIER_WEIGHT = {1: 100.0, 2: 85.0, 3: 60.0}
    ROLE_UNKNOWN_SCORE = float(os.getenv('ROLE_UNKNOWN_SCORE', '35'))

    # ---- Candidate match score weights (must sum to 1.0) ----------------------
    MATCH_WEIGHTS = {
        'skills': float(os.getenv('W_SKILLS', '0.30')),
        'responsibilities': float(os.getenv('W_RESPONSIBILITIES', '0.25')),
        'experience': float(os.getenv('W_EXPERIENCE', '0.15')),
        'education': float(os.getenv('W_EDUCATION', '0.10')),
        'role': float(os.getenv('W_ROLE', '0.10')),
        'location': float(os.getenv('W_LOCATION', '0.05')),
        'authorization': float(os.getenv('W_AUTHORIZATION', '0.05')),
    }

    # FINAL = CANDIDATE_MATCH_WEIGHT * match + OPPORTUNITY_WEIGHT * opportunity
    CANDIDATE_MATCH_WEIGHT = float(os.getenv('CANDIDATE_MATCH_WEIGHT', '0.70'))
    OPPORTUNITY_WEIGHT = float(os.getenv('OPPORTUNITY_WEIGHT', '0.30'))

    # Opportunity sub-weights (normalized internally)
    OPPORTUNITY_WEIGHTS = {
        'freshness': 0.25,
        'sponsorship': 0.20,
        'role_priority': 0.15,
        'company_preference': 0.10,
        'location': 0.10,
        'accessibility': 0.10,
        'experience_difficulty': 0.10,
    }

    # ---- Hidden Role Score weights (V2 §5, §15) --------------------------
    # A separate score from candidate match: "would I have missed this?".
    # Title mismatch leads because it is the definition of hidden; overlap is
    # the evidence it still fits. See services/hidden_role.py.
    HIDDEN_ROLE_WEIGHTS = {
        'title_mismatch': 0.35,
        'responsibility_overlap': 0.30,
        'transferable_skills': 0.20,
        'career_pathway': 0.15,
    }

    # ---- Discovery Score weights (V2 §15) --------------------------------
    # Reachability only — how hard the posting is to find. Deliberately has no
    # candidate-fit input, and never consults applicant or competition data.
    # See services/discovery_score.py.
    DISCOVERY_WEIGHTS = {
        'source_directness': 0.30,
        'title_obviousness': 0.25,
        'source_breadth': 0.20,
        'industry_obscurity': 0.15,
        'market_obscurity': 0.10,
    }

    # ---- Confidence-aware priority blend (V2 §15/§17 calibration) --------
    # 90% of stored postings have no usable description, which pins their
    # candidate-match score into a 53-58 band: the five text-dependent
    # dimensions hold 0.85 of the weight and all clamp to 50, leaving only
    # `role` and `location` live. 132 of 279 visible jobs scored exactly 58.
    #
    # Inflating those scores would fabricate confidence, so the match score is
    # left alone and the *ranking* adapts instead: where fit is unmeasurable,
    # weight moves onto signals that are known for every job — posting
    # freshness and discovery. Both blends sum to 1.0.
    #
    # `measured_weight` comes from services/matching (share of the match
    # weight that rested on something actually observed).
    PRIORITY_CONFIDENCE_MIN_WEIGHT = float(
        os.getenv('PRIORITY_CONFIDENCE_MIN_WEIGHT', '0.50')
    )
    PRIORITY_BLEND_CONFIDENT = {
        'match': 0.60, 'opportunity': 0.20, 'quality': 0.10,
        'freshness': 0.10, 'discovery': 0.00,
    }
    PRIORITY_BLEND_LOW_CONFIDENCE = {
        'match': 0.35, 'opportunity': 0.20, 'quality': 0.10,
        'freshness': 0.25, 'discovery': 0.10,
    }

    # ---- Priority bonuses for hidden / discovery -------------------------
    # Hidden Role and Discovery adjust the *priority* score (where to spend
    # application time) but never `final_score`, and never candidate match.
    #
    # PRIORITY_BONUS_MIN_MATCH is the guard that stops an obscure job with a
    # weak fit being promoted: below this candidate-match score neither bonus
    # applies at all. The caps keep both signals as nudges — they can reorder
    # comparable jobs, never rescue an unsuitable one.
    PRIORITY_BONUS_MIN_MATCH = float(os.getenv('PRIORITY_BONUS_MIN_MATCH', '55'))
    PRIORITY_HIDDEN_BONUS_MAX = float(os.getenv('PRIORITY_HIDDEN_BONUS_MAX', '6'))
    # Discovery moved from a standalone bonus into the low-confidence blend
    # above, where it does real work. Kept at 0 so any caller still passing it
    # cannot double-count reachability.
    PRIORITY_DISCOVERY_BONUS_MAX = float(os.getenv('PRIORITY_DISCOVERY_BONUS_MAX', '0'))

    # ---- Application priority bands (V2 §17) -----------------------------
    # Five bands. Pre-V2 there were four (APPLY NOW / APPLY / WATCH / SKIP);
    # `services/priority.LEGACY_ACTION_ALIASES` maps the stored values of the
    # two that were renamed so existing rows keep rendering.
    # Recalibrated against the live distribution. At 80/65/45/30 the bottom
    # two bands were unreachable (observed priority floor was 51), so three of
    # five bands carried every job.
    PRIORITY_BAND_APPLY_NOW = float(os.getenv('PRIORITY_BAND_APPLY_NOW', '80'))
    PRIORITY_BAND_HIGH = float(os.getenv('PRIORITY_BAND_HIGH', '68'))
    PRIORITY_BAND_REVIEW = float(os.getenv('PRIORITY_BAND_REVIEW', '56'))
    PRIORITY_BAND_LOW = float(os.getenv('PRIORITY_BAND_LOW', '46'))

    # ---- Location preferences (editable from the UI; these are seed defaults) --
    PREFERRED_STATES = ['MA', 'ME', 'CT', 'NJ', 'TX', 'NY', 'PA', 'MD', 'VA', 'DC']
    ACCEPTABLE_STATES = ['NH', 'RI', 'VT', 'DE', 'NC', 'OH', 'TN', 'MN', 'AZ', 'UT', 'CO', 'IL', 'GA']
    ALLOW_REMOTE_US = os.getenv('ALLOW_REMOTE_US', 'true').lower() == 'true'
    ALLOW_HYBRID = os.getenv('ALLOW_HYBRID', 'true').lower() == 'true'
    ALLOW_RELOCATION = os.getenv('ALLOW_RELOCATION', 'true').lower() == 'true'

    # ---- Freshness / expiry ---------------------------------------------------
    # Thresholds are hour ceilings; `bucket_for` returns the first bucket the
    # age is below. Strictly increasing so the mapping is unambiguous.
    FRESHNESS_BUCKETS = [
        (6, 'hot'),         # 0-6h
        (24, 'fresh'),      # 6-24h
        (72, 'recent'),     # 1-3 days
        (168, 'aging'),     # 3-7 days
        (336, 'old'),       # 7-14 days
        (None, 'stale'),    # 14+ days
    ]
    # ---- Job age policy -------------------------------------------------------
    # One consistent policy, measured against the *source posting date*
    # (`date_posted`) — never against scrape/rediscovery time. Jobs with an
    # unknown posting date are never auto-expired; they are labelled 'unknown'.
    #
    #   MAX_JOB_AGE_DAYS   — beyond this a stored posting is treated as expired
    #   TODAY_MAX_AGE_DAYS — Today only recommends postings younger than this
    #   WATCH_MAX_AGE_DAYS — still worth watching, but not a Today headline
    #   SCRAPE_MAX_AGE_DAYS — sources drop listings older than this at ingest
    MAX_JOB_AGE_DAYS = int(os.getenv('MAX_JOB_AGE_DAYS', '30'))
    TODAY_MAX_AGE_DAYS = int(os.getenv('TODAY_MAX_AGE_DAYS', '14'))
    WATCH_MAX_AGE_DAYS = int(os.getenv('WATCH_MAX_AGE_DAYS', '21'))
    SCRAPE_MAX_AGE_DAYS = int(os.getenv('SCRAPE_MAX_AGE_DAYS', '14'))

    # Which `job_type` values count as "a job I could realistically apply to".
    # The product answers "what full-time early-career roles should I apply to
    # today", and 178 of 904 stored postings are internships. They were only
    # staying out of the default views by accident — no filter named
    # `job_type`; they happened to fail on role tier or quality instead — and
    # 8 had reached a positive band. Internships are kept in the database and
    # stay reachable through
    # `/api/jobs?job_type=internship&show_hidden=true` — `show_hidden` is
    # needed because 173 of the 178 also carry the older pipeline's
    # `is_hidden` flag, which `/api/jobs` filters on by default.
    #
    # A NULL job_type passes: not knowing the type is not evidence that it is
    # an internship.
    REALISTIC_JOB_TYPES = [
        t.strip().lower()
        for t in os.getenv('REALISTIC_JOB_TYPES', 'full-time').split(',')
        if t.strip()
    ]

    # Kept as the historical name for MAX_JOB_AGE_DAYS so existing callers and
    # stored preferences keep working. Both always agree.
    JOB_EXPIRY_DAYS = MAX_JOB_AGE_DAYS
    VERIFY_STALE_AFTER_HOURS = int(os.getenv('VERIFY_STALE_AFTER_HOURS', '48'))
    VERIFY_TOP_N = int(os.getenv('VERIFY_TOP_N', '25'))

    # ---- Daily briefing ------------------------------------------------------
    DAILY_TOP_N = int(os.getenv('DAILY_TOP_N', '10'))
    # Today briefing: only Tier 1–2 by default (set 3 to include ML/AI stretch)
    # Tier ceiling for the Today briefing. All seven V2 families are tier 1
    # or 2, so this no longer excludes any lane — it was the setting that
    # silently kept every AI/ML role off Today, because under the pre-V2
    # data-only tiers those were the only tier-3 entries. Family inclusion is
    # the real control now (see ENABLED_CAREER_FAMILIES).
    BRIEFING_MAX_ROLE_TIER = int(os.getenv('BRIEFING_MAX_ROLE_TIER', '3'))
    STRONG_MATCH_MIN = int(os.getenv('STRONG_MATCH_MIN', '75'))
    EXCELLENT_MATCH_MIN = int(os.getenv('EXCELLENT_MATCH_MIN', '90'))

    # ---- Scheduler -----------------------------------------------------------
    SCHEDULE_ENABLED = os.getenv('SCHEDULE_ENABLED', 'true').lower() == 'true'
    # 'daily' -> SCHEDULE_HOUR:SCHEDULE_MINUTE; 'interval' -> every SCHEDULE_INTERVAL_HOURS
    SCHEDULE_MODE = os.getenv('SCHEDULE_MODE', 'interval')
    SCHEDULE_HOUR = int(os.getenv('SCHEDULE_HOUR', '7'))
    SCHEDULE_MINUTE = int(os.getenv('SCHEDULE_MINUTE', '0'))
    SCHEDULE_TIMEZONE = os.getenv('SCHEDULE_TIMEZONE', 'America/New_York')
    # Seven hours. Long enough that consecutive runs see genuinely different
    # listings (Foorilla's public window is ~9h, so the cycles overlap rather
    # than leave a gap), short enough that the dashboard is never more than
    # a third of a day behind the sources.
    SCHEDULE_INTERVAL_HOURS = float(os.getenv('SCHEDULE_INTERVAL_HOURS', '7'))

    # Run one discovery pass shortly after the app starts, so opening the site
    # after it has been down does not show yesterday's jobs until the next
    # interval elapses. Suppressed when a run already completed within
    # SCHEDULE_STARTUP_GRACE_HOURS, so restarting the dev server in a loop does
    # not re-scrape every time.
    SCHEDULE_RUN_ON_STARTUP = os.getenv(
        'SCHEDULE_RUN_ON_STARTUP', 'true').lower() == 'true'
    SCHEDULE_STARTUP_DELAY_SECONDS = int(
        os.getenv('SCHEDULE_STARTUP_DELAY_SECONDS', '20'))
    SCHEDULE_STARTUP_GRACE_HOURS = float(
        os.getenv('SCHEDULE_STARTUP_GRACE_HOURS', '7'))

    # Maps a stored `schedule` preference key to the environment variable that
    # overrides it. See `env_is_set` for the precedence rule.
    SCHEDULE_ENV_KEYS = {
        'enabled': 'SCHEDULE_ENABLED',
        'mode': 'SCHEDULE_MODE',
        'hour': 'SCHEDULE_HOUR',
        'minute': 'SCHEDULE_MINUTE',
        'interval_hours': 'SCHEDULE_INTERVAL_HOURS',
        'timezone': 'SCHEDULE_TIMEZONE',
    }

    #: Floor for the refresh interval, whatever a stored preference says. A
    #: zero or negative value would turn the scheduler into a busy loop, and
    #: anything under an hour re-fetches the same listings for nothing.
    SCHEDULE_MIN_INTERVAL_HOURS = float(
        os.getenv('SCHEDULE_MIN_INTERVAL_HOURS', '1'))

    @staticmethod
    def env_overrides(name):
        """True when `name` was explicitly set in the environment."""
        return env_is_set(name)

    # Sources used by the scheduled run (NUWorks + LinkedIn excluded).
    # `foorilla` leads because its public feed is ordered newest-first and only
    # reaches back about nine hours — it is the source most likely to carry a
    # posting nothing else has yet.
    DAILY_SOURCES = [
        'foorilla', 'github_newgrad', 'ats', 'adzuna', 'jsearch',
        'remoteok', 'themuse', 'remotive', 'arbeitnow',
    ]

    # ---- Source enablement ---------------------------------------------------
    # Explicit on/off switches. A source that is switched off, or that is
    # missing its credentials, is reported as DISABLED with a reason — it is
    # never reported as "succeeded with 0 jobs".
    ENABLE_GITHUB_NEWGRAD = os.getenv('ENABLE_GITHUB_NEWGRAD', 'true').lower() == 'true'
    ENABLE_GITHUB_INTERN = os.getenv('ENABLE_GITHUB_INTERN', 'false').lower() == 'true'
    ENABLE_ATS = os.getenv('ENABLE_ATS', 'true').lower() == 'true'
    ENABLE_REMOTEOK = os.getenv('ENABLE_REMOTEOK', 'true').lower() == 'true'
    ENABLE_THEMUSE = os.getenv('ENABLE_THEMUSE', 'true').lower() == 'true'
    ENABLE_REMOTIVE = os.getenv('ENABLE_REMOTIVE', 'true').lower() == 'true'
    ENABLE_ARBEITNOW = os.getenv('ENABLE_ARBEITNOW', 'true').lower() == 'true'
    ENABLE_ADZUNA = os.getenv('ENABLE_ADZUNA', 'true').lower() == 'true'
    ENABLE_JSEARCH = os.getenv('ENABLE_JSEARCH', 'true').lower() == 'true'
    ENABLE_LINKEDIN = os.getenv('ENABLE_LINKEDIN', 'false').lower() == 'true'
    ENABLE_FOORILLA = os.getenv('ENABLE_FOORILLA', 'true').lower() == 'true'
    # NUWorks uses NUWORKS_ENABLED (defined above) — one switch, not two.

    # ---- Foorilla ------------------------------------------------------------
    # Anonymous access to foorilla.com's public hiring pages. The documented
    # REST API and the CSV/JSON export both require a paid PRO+ API key, which
    # this project does not have; see scrapers/foorilla_scraper.py.
    #
    # Page 3 of the public feed is "Sign in to view more", so two pages (100
    # listings, roughly the last nine hours of intake) is the real ceiling, not
    # a self-imposed limit. FOORILLA_DETAIL_BUDGET bounds the follow-up fetches
    # that supply `Published:` dates — the only trustworthy posting date the
    # source offers.
    FOORILLA_MAX_PAGES = int(os.getenv('FOORILLA_MAX_PAGES', '2'))
    FOORILLA_DETAIL_BUDGET = int(os.getenv('FOORILLA_DETAIL_BUDGET', '40'))
    FOORILLA_REQUEST_DELAY = float(os.getenv('FOORILLA_REQUEST_DELAY', '1.0'))
    FOORILLA_TIMEOUT = int(os.getenv('FOORILLA_TIMEOUT', '30'))

    # Per-source metadata. `requires` lists Config attributes that must be
    # non-empty for the source to run; `enable_flag` is the on/off switch.
    SOURCE_REGISTRY = {
        'github_newgrad': {
            'label': 'GitHub New Grad',
            'kind': 'feed', 'enable_flag': 'ENABLE_GITHUB_NEWGRAD', 'requires': [],
        },
        'github_intern': {
            'label': 'GitHub Internships',
            'kind': 'feed', 'enable_flag': 'ENABLE_GITHUB_INTERN', 'requires': [],
        },
        'ats': {
            'label': 'Company ATS (Greenhouse / Lever / Ashby)',
            'kind': 'api', 'enable_flag': 'ENABLE_ATS', 'requires': [],
        },
        'remoteok': {
            'label': 'RemoteOK',
            'kind': 'api', 'enable_flag': 'ENABLE_REMOTEOK', 'requires': [],
        },
        'themuse': {
            'label': 'The Muse',
            'kind': 'api', 'enable_flag': 'ENABLE_THEMUSE', 'requires': [],
        },
        'remotive': {
            'label': 'Remotive',
            'kind': 'api', 'enable_flag': 'ENABLE_REMOTIVE', 'requires': [],
        },
        'arbeitnow': {
            'label': 'Arbeitnow',
            'kind': 'api', 'enable_flag': 'ENABLE_ARBEITNOW', 'requires': [],
        },
        'adzuna': {
            'label': 'Adzuna',
            'kind': 'api', 'enable_flag': 'ENABLE_ADZUNA',
            'requires': ['ADZUNA_APP_ID', 'ADZUNA_APP_KEY'],
            'signup_url': 'https://developer.adzuna.com/',
        },
        'jsearch': {
            'label': 'JSearch (RapidAPI)',
            'kind': 'api', 'enable_flag': 'ENABLE_JSEARCH',
            'requires': ['JSEARCH_API_KEY'],
            'signup_url': 'https://rapidapi.com/letscrape-6bRBa3QguO5/api/jsearch',
        },
        'linkedin': {
            'label': 'LinkedIn',
            'kind': 'web', 'enable_flag': 'ENABLE_LINKEDIN', 'requires': [],
        },
        'foorilla': {
            'label': 'Foorilla (public hiring feed)',
            'kind': 'web', 'enable_flag': 'ENABLE_FOORILLA', 'requires': [],
            'signup_url': 'https://foorilla.com/api/',
            # Anonymous access never shows the employer name and stops after
            # 100 listings. Recorded here so the Sources page can say so.
            'notes': 'Anonymous access: employer name redacted, 2 pages max. '
                     'The API and bulk export need a paid PRO+ key.',
        },
        'nuworks': {
            'label': 'NUWorks',
            'kind': 'web', 'enable_flag': 'NUWORKS_ENABLED',
            'requires': ['NUWORKS_USERNAME', 'NUWORKS_PASSWORD'],
        },
    }

    # Sources that ignore the keyword argument and always return one full feed,
    # using the keyword only to filter the response afterwards. The manager
    # fetches these ONCE per run and filters locally instead of re-downloading
    # the same payload for every keyword.
    #
    # Remotive is deliberately NOT here: it passes the keyword to the API as a
    # server-side `search` param, so one keyword-less call returns a genuinely
    # narrower result set rather than the same data.
    FULL_FEED_SOURCES = ['remoteok', 'arbeitnow', 'themuse']

    # Wall-clock budget per source, so one slow board cannot stall a whole run.
    SOURCE_TIME_BUDGET_SECONDS = int(os.getenv('SOURCE_TIME_BUDGET_SECONDS', '180'))

    # ---- Follow-ups ---------------------------------------------------------
    FOLLOWUP_DAYS = [int(d) for d in os.getenv('FOLLOWUP_DAYS', '7,14').split(',') if d.strip()]

    # ---- Company watchlist seed (evidence-based data filled in at runtime) ----
    WATCHLIST_COMPANIES = [
        'Capital One', 'Fidelity', 'Liberty Mutual', 'Optum',
        'JPMorgan Chase', 'Bank of America', 'Wells Fargo',
        'Amazon', 'Microsoft', 'Google', 'Deloitte', 'Accenture',
        'IBM', 'Oracle', 'Datadog', 'Snowflake', 'Databricks', 'Nationwide',
    ]

    # ---- External search launcher (NOT integrated sources) -------------------
    EXTERNAL_SEARCH_SITES = [
        {'name': 'LinkedIn', 'url': 'https://www.linkedin.com/jobs/search/?keywords={q}&location={loc}&f_TPR=r86400'},
        {'name': 'Indeed', 'url': 'https://www.indeed.com/jobs?q={q}&l={loc}&fromage=1'},
        {'name': 'Dice', 'url': 'https://www.dice.com/jobs?q={q}&location={loc}'},
        {'name': 'Built In', 'url': 'https://builtin.com/jobs?search={q}'},
        {'name': 'Wellfound', 'url': 'https://wellfound.com/jobs?query={q}'},
        {'name': 'Simplify', 'url': 'https://simplify.jobs/jobs?query={q}'},
    ]

    # Regex patterns to detect citizenship / clearance / no-sponsorship language.
    # Applied to title + description to set sponsorship_screen flag.
    SPONSORSHIP_SCREEN_PATTERNS = [
        r'must be a u\.?s\.? citizen',
        r'u\.?s\.? citizen(s)?\s+(only|required)',
        r'united states citizen(s)?\s+(only|required)',
        r'security clearance\s+required',
        r'active\s+security clearance',
        r'(ts|top secret)\s*[/\\]\s*(sci|ssbi)',
        r'not\s+(able|willing)\s+to\s+sponsor',
        r'will\s+not\s+sponsor',
        r'cannot\s+sponsor',
        r'without\s+(current\s+or\s+future\s+)?sponsorship',
        r'no\s+sponsorship',
        r'(require[sd]?)\s+(us|u\.s\.?)\s+work\s+authorization',
        r'must\s+be\s+authorized\s+to\s+work.*without.*sponsor',
        r'permanent\s+resident\s+or\s+citizen',
    ]

    # ---- Work-authorization classification -----------------------------------
    # Each entry: (pattern, reason). A match sets status RED and stores the
    # matched sentence as evidence. Never inferred from the employer name.
    AUTH_BLOCKING_PATTERNS = [
        (r'must be a u\.?s\.? citizen', 'US citizenship required'),
        (r'u\.?s\.? citizen(?:s|ship)?\s+(?:only|is required|required)', 'US citizenship required'),
        (r'united states citizen(?:s|ship)?\s+(?:only|required)', 'US citizenship required'),
        (r'(?:active\s+)?security clearance\s+(?:is\s+)?required', 'Security clearance required'),
        (r'active\s+(?:ts|top secret|secret)\s+clearance', 'Security clearance required'),
        (r'(?:ts|top secret)\s*[/\\]\s*(?:sci|ssbi)', 'Security clearance required'),
        (r'ability to obtain (?:a )?security clearance', 'Security clearance required'),
        (r'(?:we (?:are )?(?:do|will) not|cannot|unable to)\s+(?:be able to\s+)?sponsor', 'Employer states it will not sponsor'),
        (r'\b(?:do|does|will|can|could)\s*(?:not|n\'t)\s+sponsor\b', 'Employer states it will not sponsor'),
        (r'\b(?:do|does|will|can|could)\s*(?:not|n\'t)\s+(?:be able to\s+)?'
         r'(?:provide|offer|support|pursue|file|apply for)\b[^.]{0,80}?'
         r'(?:sponsorship|visa|immigration)', 'Employer states it will not sponsor'),
        (r'\b(?:is|are)\s+not\s+(?:currently\s+)?(?:providing|offering|sponsoring)'
         r'\b[^.]{0,60}(?:sponsorship|visa|immigration)', 'Employer states it will not sponsor'),
        (r'\b(?:unable|not able|not willing|unwilling)\s+to\s+'
         r'(?:sponsor|provide sponsorship|offer sponsorship)', 'Employer states it will not sponsor'),
        (r'(?:visa\s+|immigration[\s-]related\s+)?sponsorship\s+(?:is\s+|will\s+)?'
         r'not\s+(?:be\s+)?(?:available|offered|provided|possible|supported)',
         'No sponsorship available'),
        (r'no\s+(?:visa\s+|immigration\s+)?sponsorship\s+(?:is\s+)?'
         r'(?:available|provided|offered)', 'No sponsorship available'),
        (r'\bnot\s+eligible\s+for\b[^.]{0,50}(?:sponsorship|visa)',
         'Role stated as not eligible for sponsorship'),
        # In posting language "no sponsorship required/needed" is addressed at the
        # candidate: you must already be authorized without employer sponsorship.
        (r'\bno\s+(?:visa\s+)?sponsorship\s+(?:is\s+)?(?:required|needed)',
         'Requires authorization without sponsorship'),
        (r'\bno\s+(?:visa\s+)?sponsorship\b', 'No sponsorship available'),
        (r'\bwithout\s+sponsorship\b', 'Requires authorization without sponsorship'),
        (r'without\s+(?:the need for\s+)?(?:current or future\s+)?(?:visa\s+)?sponsorship', 'Requires authorization without sponsorship'),
        (r'do(?:es)? not (?:now or in the future )?require sponsorship', 'Requires authorization without sponsorship'),
        (r'(?:must|do|does|will|can)\s?not\s+(?:now or in the future\s+)?require\b[^.]{0,60}sponsorship', 'Requires authorization without sponsorship'),
        (r'not require sponsorship (?:now or in the future|to work)', 'Requires authorization without sponsorship'),
        (r'permanent resident(?:s)?\s+(?:or|and)\s+citizen(?:s)?\s+only', 'Citizen/PR only'),
        (r'green card holder(?:s)?\s+(?:or|and)\s+(?:u\.?s\.? )?citizen(?:s)?\s+only', 'Citizen/PR only'),
        (r'itar', 'ITAR / export-control restriction'),
        (r'(?:must be a )?(?:u\.?s\.? )?person(?:s)? as defined by (?:itar|export)', 'ITAR / export-control restriction'),
    ]

    # A match sets status GREEN with the matched sentence as evidence.
    AUTH_FRIENDLY_PATTERNS = [
        (r'(?:will|can|do)\s+sponsor', 'Employer states it sponsors'),
        (r'(?:visa|h-?1b|h1-?b)\s+sponsorship\s+(?:is\s+)?(?:available|offered|provided)', 'Sponsorship available'),
        (r'sponsor(?:ship)?\s+(?:for\s+)?(?:eligible\s+)?(?:candidates|applicants|employees)', 'Sponsorship offered'),
        (r'open to (?:candidates on\s+)?(?:f-?1|opt|stem opt|cpt)', 'Open to OPT/F-1'),
        (r'(?:e-?verify|e verify)\s+(?:employer|participant)', 'E-Verify employer (supports STEM OPT)'),
        (r'we\s+(?:provide|offer)\s+(?:visa\s+)?sponsorship', 'Sponsorship offered'),
        (r'cap[\s-]?exempt', 'H-1B cap-exempt employer'),
    ]

    # Phrases that indicate authorization is discussed but the outcome is unclear.
    AUTH_UNCLEAR_PATTERNS = [
        (r'must be (?:legally )?authorized to work', 'Requires work authorization; sponsorship not addressed'),
        (r'work authorization', 'Work authorization mentioned without detail'),
        (r'sponsorship', 'Sponsorship mentioned without a clear position'),
        (r'visa status', 'Visa status mentioned without detail'),
    ]

    # ---- Responsibility taxonomy (drives the responsibilities dimension) ------
    # Each bucket maps to phrases found in job descriptions that the candidate
    # can demonstrably do. Coverage of these buckets = responsibilities score.
    RESPONSIBILITY_BUCKETS = {
        'pipeline_build': [
            'build data pipeline', 'develop data pipeline', 'etl pipeline',
            'elt pipeline', 'data ingestion', 'batch processing', 'ingest data',
            'build etl', 'develop etl', 'data integration',
        ],
        'sql_development': [
            'write sql', 'complex sql', 'stored procedure', 'query optimization',
            'sql queries', 'tune queries', 't-sql', 'database queries',
        ],
        'warehouse_modeling': [
            'data warehouse', 'dimensional model', 'star schema', 'data model',
            'data mart', 'schema design', 'snowflake schema',
        ],
        'data_quality': [
            'data quality', 'data validation', 'data accuracy', 'reconciliation',
            'data integrity', 'unit test', 'data governance', 'data lineage',
        ],
        'reporting_bi': [
            'dashboard', 'power bi', 'tableau', 'reporting', 'visualization',
            'kpi', 'self-service analytics', 'looker',
        ],
        'analysis': [
            'ad hoc analysis', 'analyze data', 'insights', 'trend analysis',
            'root cause', 'business requirements', 'stakeholder',
        ],
        'cloud_platform': [
            'azure', 'aws', 'gcp', 'cloud platform', 'data factory',
            'synapse', 'databricks', 'snowflake', 's3', 'redshift',
        ],
        'automation_devops': [
            'automate', 'ci/cd', 'version control', 'git', 'docker',
            'orchestration', 'airflow', 'scheduling', 'monitoring',
        ],
        'ml_modeling': [
            'machine learning model', 'train model', 'feature engineering',
            'nlp', 'predictive model', 'deploy model',
        ],
        'documentation': [
            'document', 'documentation', 'runbook', 'best practices',
            'code review', 'collaborate with',
        ],
    }

    # How strongly the candidate can demonstrate each responsibility bucket
    # (0.0-1.0). Derived from real experience/projects, editable in settings.
    RESPONSIBILITY_COVERAGE = {
        'pipeline_build': 1.0,
        'sql_development': 1.0,
        'warehouse_modeling': 0.9,
        'data_quality': 1.0,
        'reporting_bi': 0.9,
        'analysis': 0.8,
        'cloud_platform': 0.85,
        'automation_devops': 0.7,
        'ml_modeling': 0.6,
        'documentation': 0.9,
    }

    # Candidate's highest completed/in-progress degree level
    CANDIDATE_DEGREE_LEVEL = os.getenv('CANDIDATE_DEGREE_LEVEL', 'masters')

    # Education requirement detection
    EDUCATION_PATTERNS = {
        'phd': [r'\bph\.?d\b', r'\bdoctorate\b'],
        'masters': [r"\bmaster'?s?\b", r'\bm\.?s\.?\b(?!\s*office)', r'\bmba\b', r'\bgraduate degree\b'],
        'bachelors': [r"\bbachelor'?s?\b", r'\bb\.?s\.?\b', r'\bb\.?a\.?\b', r'\bundergraduate degree\b'],
        'associates': [r"\bassociate'?s degree\b"],
    }

    # ---- Job quality thresholds ---------------------------------------------
    # Sources ranked by trustworthiness of the data they return.
    SOURCE_TRUST = {
        'greenhouse': 1.0, 'lever': 1.0, 'ashby': 1.0, 'smartrecruiters': 1.0,
        'ats': 1.0, 'workday': 0.95,
        'github_newgrad': 0.9, 'github_intern': 0.9,
        'themuse': 0.8, 'remotive': 0.75, 'remoteok': 0.75, 'arbeitnow': 0.7,
        'adzuna': 0.65, 'jsearch': 0.6,
        'linkedin': 0.5, 'nuworks': 0.5,
    }
    MIN_QUALITY_FOR_RANKING = float(os.getenv('MIN_QUALITY_FOR_RANKING', '40'))

    # Below this many characters a description cannot be assessed, so the
    # text-dependent match dimensions are scored as unknown rather than clean.
    MIN_DESCRIPTION_CHARS = int(os.getenv('MIN_DESCRIPTION_CHARS', '200'))

    # A location dimension at or below this score (non-US, excluded state) makes
    # a job unrealistic to apply to, no matter how well the skills line up.
    LOCATION_BLOCK_MAX = float(os.getenv('LOCATION_BLOCK_MAX', '20'))
    # A role dimension below this means the title is not one of my target roles.
    ROLE_BLOCK_MIN = float(os.getenv('ROLE_BLOCK_MIN', '40'))

    # =========================================================================
    # V3 — Industry Intelligence + Hiring Manager / Recruiter Intelligence
    # =========================================================================

    # ---- Industry taxonomy -------------------------------------------------
    # "core" == the user's conventional high-volume target industries.
    # "under-the-radar" == outside those, surfaced as a research signal (NOT a
    # claim of lower competition).
    # ---- Industry taxonomy (V2 §6) --------------------------------------
    # Defined in `config/industries.py`. The pre-V2 list had 24 entries and
    # was missing most of the sectors §6 specifically names — Medical Devices,
    # Animal Health, Laboratory/Diagnostics, Utilities, Rail, Ports, Maritime,
    # Shipbuilding, Packaging, Paper/Pulp, Metrology, Testing/Inspection,
    # Higher-Ed Research, Waste Management and Building Materials.
    #
    # "Under the radar" means *outside the default high-volume tech sectors*.
    # It is never a claim of low competition (§6).
    CORE_INDUSTRIES = industries.CORE_KEYS
    UNDER_THE_RADAR_INDUSTRIES = industries.UNDER_THE_RADAR_KEYS
    INDUSTRY_SIGNALS = industries.SIGNALS
    INDUSTRY_COMPANY_KEYWORDS = industries.COMPANY_KEYWORDS
    INDUSTRY_LABELS = industries.LABELS
    # Most specific first, so "medical device software" is MEDICAL_DEVICES
    # rather than TECHNOLOGY.
    INDUSTRY_MATCH_ORDER = industries.MATCH_ORDER
    DEFAULT_INDUSTRY = 'UNKNOWN'

    # Industry opportunity weights (aggregated across the live scored pool).
    INDUSTRY_OPPORTUNITY_WEIGHTS = {
        'matching_job_count': 0.30,
        'fresh_jobs': 0.20,
        'entry_level_jobs': 0.10,
        'target_role_family_jobs': 0.15,
        'url_verify_rate': 0.10,
        'authorization_evidence_rate': 0.10,
        'competition': 0.05,
    }
    INDUSTRY_OPPORTUNITY_MIN_JOBS = int(os.getenv('INDUSTRY_OPPORTUNITY_MIN_JOBS', '2'))

    # ---- Golden opportunity score (V3 §21) ---------------------------------
    # Combined "how valuable right now" score. Reuses existing sub-scores and is
    # a SIBLING signal to final_score — never overrides a poor match. Weights
    # are normalized inside score_golden.
    GOLDEN_SCORE_WEIGHTS = {
        'job_fit': 0.28,          # candidate_match_score
        'freshness': 0.18,        # freshness score
        'authorization': 0.16,    # sponsorship/authorization compat
        'job_quality': 0.14,      # job_quality_score
        'application_effort': 0.08,  # lower effort -> higher
        'industry_opportunity': 0.07,
        'contact_relevance': 0.05,
        'competition': 0.04,      # only when evidence exists
    }
    # Contact relevance sub-weights (evidence quality dominates).
    CONTACT_RELEVANCE_WEIGHTS = {
        'role_match': 0.30,
        'department_match': 0.20,
        'seniority': 0.15,
        'company_matches': 0.10,
        'role_family': 0.10,
        'evidence_quality': 0.15,
    }

    # ---- Contact discovery gating (selective, Part 13) --------------------
    CONTACT_TRIGGER_PRIORITY = float(os.getenv('CONTACT_TRIGGER_PRIORITY', '85'))
    CONTACT_REQUIRE_VERIFIED_URL = True      # only for verified apply URLs
    CONTACT_REQUIRE_STRONG_MATCH = float(os.getenv('CONTACT_REQUIRE_STRONG_MATCH', '75'))

    # Contact relevance thresholds
    CONTACT_RELEVANCE_HIGH = 80.0
    CONTACT_RELEVANCE_MEDIUM = 55.0
    CONTACT_RELEVANCE_LOW = 30.0

    # Confidence labels
    CONTACT_CONFIDENCE_HIGH = 'HIGH'
    CONTACT_CONFIDENCE_MEDIUM = 'MEDIUM'
    CONTACT_CONFIDENCE_LOW = 'LOW'
    CONTACT_CONFIDENCE_UNKNOWN = 'UNKNOWN'

    # Email states
    EMAIL_VERIFIED_PUBLIC = 'VERIFIED_PUBLIC'
    EMAIL_PUBLIC_UNVERIFIED = 'PUBLIC_UNVERIFIED'
    EMAIL_PATTERN_INFERRED = 'PATTERN_INFERRED'
    EMAIL_NOT_FOUND = 'NOT_FOUND'
    EMAIL_UNKNOWN = 'UNKNOWN'

    # Default outreach cadence (in days) for follow-up scheduling. Never auto-
    # sends, only builds a draft the user approves.
    OUTREACH_FOLLOWUP_DAYS = int(os.getenv('OUTREACH_FOLLOWUP_DAYS', '7'))

    # Friendliest recruiting-contact role labels, in discovery priority
    # order (hiring manager → technical recruiter → university recruiter → …).
    CONTACT_PRIORITY_TYPES = [
        'hiring_manager', 'engineering_manager', 'data_manager',
        'technical_recruiter', 'university_recruiter', 'talent_acquisition',
        'department_leader',
    ]

    # ---- V3 source_type labels (used by industry/contact evidence) --------
    SOURCE_TYPE_LABELS = {
        'curated_community_github': 'Curated community GitHub new-grad list',
    }
