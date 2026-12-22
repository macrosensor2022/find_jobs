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
        'Data / Analytics / BI / Database / AI / ML / Backend Engineering '
        '— Full-Time Early Career & 2027 New Grad',
    )
    # Candidate-supplied profile, 2026-10-27. Replaces the LinkedIn-PDF summary
    # of 2026-08-19, which called the Bangor role a co-op and listed roles
    # (GTA, Bluebase) and tools (Azure, Spark) the candidate did not restate.
    PROFILE_SUMMARY = (
        "M.S. Computer Science, Northeastern University (Roux Institute), GPA 4.0, "
        "expected May 2027; B.E. Computer Science and Engineering, Anna University, "
        "June 2025. Based in Portland, ME; open to relocate anywhere in the US. "
        "F-1 student planning post-completion OPT then STEM OPT; earliest full-time "
        "start June 2027. "
        "Experience: Data Engineer Intern @ Bangor Savings Bank (Jul-Aug 2026: T-SQL "
        "security-audit framework, SQL Server/SSIS ETL, Git + Azure DevOps releases); "
        "Research Assistant, Applied AI Evaluation @ Roux Institute (Feb-Jun 2026: "
        "Python evaluation and data-quality tools); Founder & Technical Lead @ Synvix "
        "(May 2026-present); Data Scientist Intern @ Besant Technologies (Feb-Aug 2025). "
        "Strongest production tools: SQL/T-SQL, SQL Server, SSIS, Python, Git, Azure DevOps."
    )

    # Where the candidate lives now. Not a search restriction (see
    # PREFERRED_STATES); the Profile page shows it.
    CANDIDATE_LOCATION = os.getenv('CANDIDATE_LOCATION', 'Portland, Maine, United States')

    GITHUB_PROFILE = os.getenv('GITHUB_PROFILE', 'https://github.com/macrosensor2022')
    RESUME_PATH = os.getenv('RESUME_PATH', '')
    
    # LinkedIn crawl seeds — TARGET_STATES metros (more locations, not harder paging).
    # Priority markets first (candidate's 2026-10-27 strategy), then the
    # secondary list, then the saturated hubs — kept, not excluded.
    LINKEDIN_LOCATIONS = [
        "Charlotte, North Carolina",
        "Raleigh, North Carolina",
        "Durham, North Carolina",
        "Columbus, Ohio",
        "Cincinnati, Ohio",
        "Cleveland, Ohio",
        "Minneapolis, Minnesota",
        "Saint Paul, Minnesota",
        "Milwaukee, Wisconsin",
        "Madison, Wisconsin",
        "Pittsburgh, Pennsylvania",
        "Indianapolis, Indiana",
        "St. Louis, Missouri",
        "Kansas City, Missouri",
        "Atlanta, Georgia",
        "Detroit, Michigan",
        "Ann Arbor, Michigan",
        "Grand Rapids, Michigan",
        "Bentonville, Arkansas",
        "Fayetteville, Arkansas",
        "Portland, Maine",
        "New York, New York",
        "Boston, Massachusetts",
        "Chicago, Illinois",
        "Dallas, Texas",
        "Austin, Texas",
        "United States",
        "Remote",
    ]
    LINKEDIN_JOB_TYPES = ['F']  # full-time only (no internship filter)

    # Seeking FT new-grad roles — drop co-op / internship titles in match + scrapers
    SEEKING_FULL_TIME_NEW_GRAD = True

    # Legacy alias used by older scrapers. The live ranking path uses
    # PREFERRED_STATES from user preferences (editable in the UI).
    TARGET_STATES = [
        'NC', 'OH', 'MN', 'WI', 'PA', 'IN', 'MO', 'GA', 'MI', 'AR', 'ME',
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
        # careers.hubspot.com embeds `for=hubspotjobs`; the old `hubspot` board 404s.
        {'platform': 'greenhouse', 'slug': 'hubspotjobs', 'company': 'HubSpot', 'hint': 'Cambridge, MA'},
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

        # ---- Early-career (2027 new grad) employers ----------------------
        # Each slug returned HTTP 200 with a non-empty payload when probed on
        # 2026-11-04, and was kept because its board lists explicit early-
        # career / new-grad / 2027 roles or several non-senior data roles.
        {'platform': 'greenhouse', 'slug': 'databricks', 'company': 'Databricks', 'hint': 'Data platform'},
        {'platform': 'greenhouse', 'slug': 'affirm', 'company': 'Affirm', 'hint': 'Financial services'},
        {'platform': 'greenhouse', 'slug': 'lyft', 'company': 'Lyft', 'hint': 'Transportation'},
        {'platform': 'greenhouse', 'slug': 'pinterest', 'company': 'Pinterest', 'hint': 'Consumer tech'},
        {'platform': 'greenhouse', 'slug': 'mongodb', 'company': 'MongoDB', 'hint': 'Database'},
        {'platform': 'greenhouse', 'slug': 'scaleai', 'company': 'Scale AI', 'hint': 'AI data'},
        {'platform': 'greenhouse', 'slug': 'roblox', 'company': 'Roblox', 'hint': 'Gaming'},
        {'platform': 'greenhouse', 'slug': 'jumptrading', 'company': 'Jump Trading', 'hint': 'Trading'},
        {'platform': 'greenhouse', 'slug': 'imc', 'company': 'IMC Trading', 'hint': 'Trading'},
        {'platform': 'greenhouse', 'slug': 'point72', 'company': 'Point72', 'hint': 'Asset management'},
        {'platform': 'greenhouse', 'slug': 'verkada', 'company': 'Verkada', 'hint': 'Security hardware'},
        {'platform': 'greenhouse', 'slug': 'figma', 'company': 'Figma', 'hint': 'Design tools'},
        {'platform': 'greenhouse', 'slug': 'coinbase', 'company': 'Coinbase', 'hint': 'Financial services'},
        {'platform': 'greenhouse', 'slug': 'brex', 'company': 'Brex', 'hint': 'Financial services'},
        {'platform': 'greenhouse', 'slug': 'drweng', 'company': 'DRW', 'hint': 'Trading'},
        {'platform': 'greenhouse', 'slug': 'aqr', 'company': 'AQR Capital Management', 'hint': 'Asset management'},
        {'platform': 'greenhouse', 'slug': 'anthropic', 'company': 'Anthropic', 'hint': 'AI research'},
        {'platform': 'greenhouse', 'slug': 'block', 'company': 'Block', 'hint': 'Financial services'},
        {'platform': 'greenhouse', 'slug': 'relativity', 'company': 'Relativity Space', 'hint': 'Aerospace'},
        {'platform': 'greenhouse', 'slug': 'sigmacomputing', 'company': 'Sigma Computing', 'hint': 'Analytics / BI'},
        {'platform': 'greenhouse', 'slug': 'doordashusa', 'company': 'DoorDash', 'hint': 'Logistics / marketplace'},
        {'platform': 'greenhouse', 'slug': 'oscar', 'company': 'Oscar Health', 'hint': 'Health insurance'},
        {'platform': 'greenhouse', 'slug': 'robinhood', 'company': 'Robinhood', 'hint': 'Financial services'},
        {'platform': 'lever', 'slug': 'veeva', 'company': 'Veeva Systems', 'hint': 'Life sciences software'},
        {'platform': 'lever', 'slug': 'zoox', 'company': 'Zoox', 'hint': 'Autonomous transportation'},
        {'platform': 'ashby', 'slug': 'snowflake', 'company': 'Snowflake', 'hint': 'Data platform'},
        {'platform': 'ashby', 'slug': 'notion', 'company': 'Notion', 'hint': 'Productivity software'},
    ]

    # ---- Workday employer career sites ----------------------------------------
    # Universities, health systems, banks, insurers and manufacturers in the
    # priority markets post on Workday, not on the startup ATSs above. Each
    # (host, site) pair was confirmed on 2026-10-28 to answer the public CXS
    # search that the career site itself calls (`POST /wday/cxs/{tenant}/
    # {site}/jobs`, no login; robots.txt allows the site paths). 34 other
    # guessed tenants answered 422/404 and were left out rather than guessed
    # at (AGENTS.md #30). Fetched by the `ats` source.
    WORKDAY_BOARDS = [
        # Universities
        {'host': 'psu.wd1.myworkdayjobs.com', 'site': 'PSU_Staff', 'company': 'Penn State University'},
        {'host': 'osu.wd1.myworkdayjobs.com', 'site': 'OSUCareers', 'company': 'The Ohio State University'},
        {'host': 'cmu.wd115.myworkdayjobs.com', 'site': 'CMU', 'company': 'Carnegie Mellon University'},
        {'host': 'wustl.wd1.myworkdayjobs.com', 'site': 'External', 'company': 'Washington University in St. Louis'},
        {'host': 'tamus.wd1.myworkdayjobs.com', 'site': 'System-wide_External', 'company': 'Texas A&M University System'},
        {'host': 'rochester.wd5.myworkdayjobs.com', 'site': 'UR_Staff', 'company': 'University of Rochester'},
        # Health systems and insurers
        {'host': 'highmarkhealth.wd1.myworkdayjobs.com', 'site': 'highmark', 'company': 'Highmark Health'},
        {'host': 'cardinalhealth.wd1.myworkdayjobs.com', 'site': 'EXT', 'company': 'Cardinal Health'},
        {'host': 'elevancehealth.wd1.myworkdayjobs.com', 'site': 'ANT', 'company': 'Elevance Health'},
        {'host': 'centene.wd5.myworkdayjobs.com', 'site': 'Centene_External', 'company': 'Centene'},
        {'host': 'nationwide.wd1.myworkdayjobs.com', 'site': 'Nationwide_Career', 'company': 'Nationwide'},
        {'host': 'aoins.wd5.myworkdayjobs.com', 'site': 'AutoOwners', 'company': 'Auto-Owners Insurance'},
        # Banks
        {'host': 'usbank.wd1.myworkdayjobs.com', 'site': 'US_Bank_Careers', 'company': 'U.S. Bank'},
        {'host': 'pnc.wd5.myworkdayjobs.com', 'site': 'External', 'company': 'PNC'},
        {'host': 'truist.wd1.myworkdayjobs.com', 'site': 'Careers', 'company': 'Truist'},
        # Manufacturers, retail and engineering
        {'host': 'mpc.wd1.myworkdayjobs.com', 'site': 'MPCCareers', 'company': 'Marathon Petroleum'},
        {'host': 'tti.wd1.myworkdayjobs.com', 'site': 'Milwaukee', 'company': 'Milwaukee Tool'},
        {'host': 'tysonfoods.wd5.myworkdayjobs.com', 'site': 'TSN', 'company': 'Tyson Foods'},
        {'host': 'medtronic.wd1.myworkdayjobs.com', 'site': 'MedtronicCareers', 'company': 'Medtronic'},
        {'host': 'target.wd5.myworkdayjobs.com', 'site': 'targetcareers', 'company': 'Target'},
        {'host': 'generalmotors.wd5.myworkdayjobs.com', 'site': 'Careers_GM', 'company': 'General Motors'},
        {'host': 'stryker.wd1.myworkdayjobs.com', 'site': 'StrykerCareers', 'company': 'Stryker'},
        {'host': 'homedepot.wd5.myworkdayjobs.com', 'site': 'CareerDepot', 'company': 'The Home Depot'},
        {'host': 'hntb.wd5.myworkdayjobs.com', 'site': 'hntb_careers', 'company': 'HNTB'},
        {'host': 'redhat.wd5.myworkdayjobs.com', 'site': 'jobs', 'company': 'Red Hat'},
        # Added 2026-11-04: each (host, site) answered the public CXS search
        # with HTTP 200 and live postings. Guessed tenants that answered
        # 401/404/422 (Dell, Liberty Mutual, Boston Scientific, Walmart, Morgan
        # Stanley, BNY, Northrop Grumman, Wayfair, Vertex, MassMutual, BMS,
        # Progressive) were left out rather than guessed at (#30).
        {'host': 'capitalone.wd12.myworkdayjobs.com', 'site': 'Capital_One', 'company': 'Capital One'},
        {'host': 'salesforce.wd12.myworkdayjobs.com', 'site': 'External_Career_Site', 'company': 'Salesforce'},
        {'host': 'nvidia.wd5.myworkdayjobs.com', 'site': 'NVIDIAExternalCareerSite', 'company': 'NVIDIA'},
        {'host': 'adobe.wd5.myworkdayjobs.com', 'site': 'external_experienced', 'company': 'Adobe'},
        {'host': 'intel.wd1.myworkdayjobs.com', 'site': 'External', 'company': 'Intel'},
        {'host': 'mastercard.wd1.myworkdayjobs.com', 'site': 'CorporateCareers', 'company': 'Mastercard'},
        {'host': 'fmr.wd1.myworkdayjobs.com', 'site': 'FidelityCareers', 'company': 'Fidelity Investments'},
        {'host': 'statestreet.wd1.myworkdayjobs.com', 'site': 'Global', 'company': 'State Street'},
        {'host': 'travelers.wd5.myworkdayjobs.com', 'site': 'External', 'company': 'The Travelers Companies'},
        {'host': 'mmc.wd1.myworkdayjobs.com', 'site': 'mmc', 'company': 'Marsh McLennan'},
        {'host': '3m.wd1.myworkdayjobs.com', 'site': 'Search', 'company': '3M'},
        {'host': 'bah.wd1.myworkdayjobs.com', 'site': 'BAH_Jobs', 'company': 'Booz Allen'},
        {'host': 'leidos.wd5.myworkdayjobs.com', 'site': 'External', 'company': 'Leidos'},
        {'host': 'thermofisher.wd5.myworkdayjobs.com', 'site': 'ThermoFisherCareers', 'company': 'Thermo Fisher Scientific'},
        {'host': 'keybank.wd5.myworkdayjobs.com', 'site': 'External_Career_Site', 'company': 'KeyBank'},
        {'host': 'wellington.wd5.myworkdayjobs.com', 'site': 'External', 'company': 'Wellington Management'},
        {'host': 'cvshealth.wd1.myworkdayjobs.com', 'site': 'CVS_Health_Careers', 'company': 'CVS Health'},
        {'host': 'pfizer.wd1.myworkdayjobs.com', 'site': 'PfizerCareers', 'company': 'Pfizer'},
        {'host': 'jj.wd5.myworkdayjobs.com', 'site': 'JJ', 'company': 'Johnson & Johnson'},
        {'host': 'blackrock.wd1.myworkdayjobs.com', 'site': 'BlackRock_Professional', 'company': 'BlackRock'},
        {'host': 'humana.wd5.myworkdayjobs.com', 'site': 'Humana_External_Career_Site', 'company': 'Humana'},
        {'host': 'cigna.wd5.myworkdayjobs.com', 'site': 'cignacareers', 'company': 'Cigna'},
        {'host': 'usaa.wd1.myworkdayjobs.com', 'site': 'USAAJOBSWD', 'company': 'USAA'},
        {'host': 'allstate.wd5.myworkdayjobs.com', 'site': 'allstate_careers', 'company': 'Allstate'},
        {'host': 'gevernova.wd5.myworkdayjobs.com', 'site': 'Vernova_ExternalSite', 'company': 'GE Vernova'},
    ]
    # One search request per term per site (first page only). Workday's search
    # is fuzzy, so terms are phrases and every result still has to pass the
    # title classifier.
    WORKDAY_SEARCH_TERMS = [
        t.strip() for t in os.getenv(
            'WORKDAY_SEARCH_TERMS',
            'data engineer,data analyst,database,business intelligence,'
            'analytics,software engineer,software developer,machine learning,'
            'new grad,early career',
        ).split(',') if t.strip()
    ]
    WORKDAY_PAGE_SIZE = int(os.getenv('WORKDAY_PAGE_SIZE', '20'))
    # Detail reads (the only source of a real posting date and the canonical
    # posting URL) are budgeted per site and per run. A posting already stored
    # needs none: its rediscovery only moves `last_seen`.
    WORKDAY_DETAIL_BUDGET_PER_BOARD = int(os.getenv('WORKDAY_DETAIL_BUDGET_PER_BOARD', '12'))
    WORKDAY_DETAIL_BUDGET = int(os.getenv('WORKDAY_DETAIL_BUDGET', '400'))
    WORKDAY_REQUEST_PAUSE_SECONDS = float(os.getenv('WORKDAY_REQUEST_PAUSE_SECONDS', '0.3'))
    # Employer boards are independent hosts and are read concurrently. One
    # Workday tenant is always read by a single worker, serially, with the
    # pause above, so per-host pacing is unchanged; these bound how many
    # boards / tenants are in flight at once.
    ATS_FETCH_CONCURRENCY = int(os.getenv('ATS_FETCH_CONCURRENCY', '6'))
    WORKDAY_TENANT_CONCURRENCY = int(os.getenv('WORKDAY_TENANT_CONCURRENCY', '8'))
    # Timeouts, dropped connections, 429 and 5xx are retried this many times
    # (linear backoff) before a board is reported unreachable.
    ATS_FETCH_RETRIES = int(os.getenv('ATS_FETCH_RETRIES', '1'))
    ATS_RETRY_BACKOFF_SECONDS = float(os.getenv(
        'ATS_RETRY_BACKOFF_SECONDS', '0' if UNDER_TEST else '2'))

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
    # U.S. only: the search is for a U.S. full-time new-grad role (May 2027
    # graduation). India searches were removed 2026-12-14; with them, 8 of
    # every 20 Adzuna calls went to listings that could never qualify.
    ADZUNA_COUNTRIES = ['us']
    ADZUNA_LOCATIONS_US = [
        'Boston, MA', 'Dallas, TX', 'Austin, TX', 'Hartford, CT',
        'Charlotte, NC', 'Remote',
    ]
    ADZUNA_LOCATIONS_IN = []

    # JSearch (RapidAPI / OpenWeb Ninja) — free ~200 calls/month; use sparingly
    JSEARCH_API_KEY = os.getenv('JSEARCH_API_KEY', '')
    JSEARCH_HOST = os.getenv('JSEARCH_HOST', 'jsearch.p.rapidapi.com')
    # JSearch v5 serves job search at /search-v2; /search returns 404
    # (checked 2026-12-14 against the RapidAPI dashboard's working request).
    JSEARCH_BASE_URL = os.getenv(
        'JSEARCH_BASE_URL',
        'https://jsearch.p.rapidapi.com/search-v2',
    )
    # `all` is what the dashboard's working request sends; the ingest age
    # filter (SCRAPE_MAX_AGE_DAYS) still drops old postings by date_posted.
    JSEARCH_DATE_POSTED = os.getenv('JSEARCH_DATE_POSTED', 'all')
    MAX_JSEARCH_CALLS = int(os.getenv('MAX_JSEARCH_CALLS', '8'))
    JSEARCH_CORE_ROLES = [
        'Data Engineer',
        'Analytics Engineer',
        'ETL Developer',
    ]
    # U.S. full-time, entry level / new grad only (2026-12-14): the India and
    # internship queries were removed. One call per query, so the list length
    # is the per-run cost at MAX_JSEARCH_CALLS >= len(JSEARCH_QUERIES).
    JSEARCH_QUERIES = [
        'Entry level Data Engineer in United States',
        'New grad Data Engineer 2027 in United States',
        'Associate Data Engineer in United States',
        'Data Engineer in Boston, MA, USA',
        'Data Engineer in Dallas, TX, USA',
        'Analytics Engineer in Austin, TX, USA',
        'Entry level Analytics Engineer in United States',
        'Entry level Data Analyst in United States',
    ]

    # Adzuna searches a fixed list, not the run's discovery terms, so the
    # persisted rotation cursor (services/api_quota) walks a stable space of
    # term x location pairs and a 1-call run still covers new ground.
    ADZUNA_KEYWORDS = [
        'Data Engineer', 'Analytics Engineer', 'Data Analyst',
        'ETL Developer', 'Junior Data Engineer', 'Associate Data Engineer',
    ]

    # ---- Persistent API quotas (services/api_quota.py) ----------------------
    # Unset limits mean "not configured", which blocks every request rather
    # than allowing unlimited use. `required` lists the limits a provider must
    # have before it may send anything.
    @staticmethod
    def _quota_int(name):
        raw = (os.getenv(name) or '').strip()
        return int(raw) if raw else None

    API_QUOTAS = {
        'adzuna': {
            'required': ('total',),
            'total': _quota_int.__func__('ADZUNA_QUOTA_TOTAL'),
            'daily': _quota_int.__func__('ADZUNA_QUOTA_DAILY'),
            'cycle': _quota_int.__func__('ADZUNA_QUOTA_CYCLE'),
            'reset_day': _quota_int.__func__('ADZUNA_QUOTA_RESET_DAY'),
            'used_before': _quota_int.__func__('ADZUNA_QUOTA_USED_BEFORE') or 0,
            'manual_run_calls': _quota_int.__func__('ADZUNA_MANUAL_RUN_CALLS') or 1,
        },
        'jsearch': {
            'required': ('daily', 'cycle', 'reset_day'),
            'total': _quota_int.__func__('JSEARCH_QUOTA_TOTAL'),
            'daily': _quota_int.__func__('JSEARCH_QUOTA_DAILY'),
            'cycle': _quota_int.__func__('JSEARCH_QUOTA_CYCLE'),
            'reset_day': _quota_int.__func__('JSEARCH_QUOTA_RESET_DAY'),
            'used_before': _quota_int.__func__('JSEARCH_QUOTA_USED_BEFORE') or 0,
            'manual_run_calls': _quota_int.__func__('JSEARCH_MANUAL_RUN_CALLS') or 1,
        },
    }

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
            'school': 'Northeastern University, Roux Institute',
            'gpa': 4.0,
            # Expected May 2027 (restated by the user 2026-10-27). Only the
            # month is known; the day is a placeholder kept from 2026-09-10.
            'end_date': '2027-05-15',
            'is_current': True,
        },
        {
            'degree': 'B.E.',
            'field': 'Computer Science and Engineering',
            'school': 'Anna University',
            'gpa': None,
            # Completed June 2025; month precision only.
            'end_date': '2025-06-30',
            'is_current': False,
        },
    ]

    # ---- Work authorization (V2 §2, §16) ---------------------------------
    # Stated by the user, not inferred. These describe the *candidate*; a
    # job's sponsorship status is assessed separately from its own text by
    # services/sponsorship.py and is `unknown` without evidence.
    #
    # The plan is post-completion OPT, then the STEM OPT extension.
    # `stem_opt_eligible` records an *expectation*, not an approval. The
    # candidate is never a citizen or permanent resident, and no role is
    # assumed to need no sponsorship.
    WORK_AUTHORIZATION = {
        'status': 'F-1',
        'country': 'US',
        'is_international_student': True,
        'is_us_citizen': False,
        'is_permanent_resident': False,
        'opt_eligible': True,          # post-completion OPT, after graduation
        'stem_opt_eligible': True,     # expected; MS CS is a STEM field
        'needs_future_sponsorship': True,
        'has_permanent_authorization': False,
    }

    # Earliest full-time start, subject to work authorization and the
    # employer's own start-date rules. A stated start before this is a hard
    # failure in services/eligibility.assess_timing; a graduation window is
    # still compared with the graduation date above.
    EARLIEST_START_DATE = os.getenv('EARLIEST_START_DATE', '2027-06-01')

    # Verified professional experience, as the user stated it on 2026-10-27.
    # Bullets are the user's own wording. The earlier GTA (Algorithms) and
    # Bluebase entries were not restated and are no longer seeded. Month-only
    # dates use the first / last day of the month.
    EXPERIENCE = [
        {
            'title': 'Founder and Technical Lead',
            'company': 'Synvix',
            'location': 'Remote',
            'start_date': '2026-05-01',
            'end_date': None,
            'is_current': True,
            'employment_type': 'founder',
            'description': (
                'Led a 3-person team from requirements through launch of a platform '
                'supporting hundreds of users. Designed backend and database '
                'integration for submissions and dynamic content. Reviewed '
                'AI-assisted code changes and contributed to the web front end.'
            ),
            'skills_used': ['AI-assisted coding'],
        },
        {
            'title': 'Data Engineer Intern',
            'company': 'Bangor Savings Bank',
            'location': 'Bangor, ME',
            'start_date': '2026-07-01',
            'end_date': '2026-08-31',
            'is_current': False,
            'employment_type': 'internship',
            'description': (
                'Built a reusable T-SQL security-audit framework across 3 environments, '
                'reducing review time from 3 hours to 20 minutes per server; the team '
                'adopted it for continued use. Extended SQL Server/SSIS ETL pipelines '
                'and shipped 3 production releases using Git and Azure DevOps. '
                'Reconciled outputs against source totals to catch discrepancies before '
                'reporting. Delivered a data model used by 3 business dashboards.'
            ),
            'skills_used': [
                'T-SQL', 'SQL', 'SQL Server', 'SSIS', 'ETL', 'Data Pipelines', 'Git',
                'Azure DevOps', 'Reconciliation', 'Data Modeling',
            ],
        },
        {
            'title': 'Research Assistant, Applied AI Evaluation',
            'company': 'Northeastern University, Roux Institute',
            'location': 'Portland, ME',
            'start_date': '2026-02-01',
            'end_date': '2026-06-30',
            'is_current': False,
            'employment_type': 'research',
            'description': (
                'Built Python evaluation and data-quality tools for a '
                'Steelcase-partnered document assistant. Processed a 220,000-row '
                'dataset and identified 14 categories of data defects affecting '
                'downstream analysis. Evaluated 200 assistant sessions and traced 85% '
                'of observed failures to retrieval. Created 8 reusable tools, including '
                'a monitoring dashboard, and presented findings to the Data and '
                'Analytics Director.'
            ),
            'skills_used': [
                'Python', 'Data Quality', 'Data Validation', 'LLM Evaluation',
                'Dashboarding',
            ],
        },
        {
            'title': 'Data Scientist Intern (Full-Time)',
            'company': 'Besant Technologies',
            'location': 'Chennai, India',
            'start_date': '2025-02-01',
            'end_date': '2025-08-31',
            'is_current': False,
            'employment_type': 'internship',
            'description': (
                'Automated recurring Python data validation. Improved report latency '
                'through schema redesign and database indexing. (No numeric '
                'improvement is verified; do not state one.)'
            ),
            'skills_used': ['Python', 'Data Validation', 'Relational Databases'],
        },
    ]

    # Completed projects. A planned or in-progress project gets status
    # 'in_progress' and is never presented as finished work.
    PROJECTS = [
        {
            'name': 'JobTracker',
            'status': 'completed',
            'url': 'https://github.com/macrosensor2022/find_jobs',
            'description': (
                'Multi-source pipeline that ingests job listings from ATS APIs and '
                'websites, normalizes and deduplicates records, and serves results '
                'through a Flask API. Includes scheduling, monitoring, and tests.'
            ),
            'tech_stack': ['Python', 'Flask', 'SQL', 'REST API', 'Testing'],
        },
        {
            'name': 'Meesho Reseller Growth and Alert Monitoring',
            'status': 'completed',
            'url': None,
            'description': (
                'Analyzed 900 orders across 24 resellers, 5 categories, and 4 regions '
                'using SQL joins, CTEs, aggregations, and LAG window functions. Built an '
                'auditable rules engine using a 15% change and 30K GMV threshold to '
                'generate 7 category alerts.'
            ),
            'tech_stack': ['Python', 'SQL', 'SQLite', 'pandas', 'Data Analysis'],
        },
        {
            'name': 'Kriegsspiel',
            'status': 'completed',
            'url': 'https://github.com/hibernatingnerd/kriegsspiel',
            'description': (
                'LLM agent with schema validation, fallback handling, and an audit log '
                'of model calls. Placed 2nd among 350 teams at SCSP Hackathon 2026.'
            ),
            'tech_stack': ['Python', 'Anthropic API', 'Pydantic', 'LLM'],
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

    # (name, category, proficiency 1-5). This list scores every job — rescore
    # and scrape pass no DB skills — so it must not overstate. Rebuilt
    # 2026-10-27 from the user's own list; 5 is reserved for the tools the
    # user named as their strongest *production* tools. Dropped as not
    # claimed: Azure (was 5), Azure SQL, Spark, Hadoop, Databricks, C, C++,
    # TensorFlow, PyTorch, BERT, Transformers, NLP, Machine Learning, Data
    # Warehousing, Bash. See NOT_CLAIMED_SKILLS.
    PROFILE_SKILLS = [
        # Strongest demonstrated production tools
        ('SQL', 'language', 5),
        ('T-SQL', 'language', 5),
        ('SQL Server', 'database', 5),
        ('SSIS', 'etl', 5),
        ('Python', 'language', 5),
        ('Git', 'tooling', 4),
        ('Azure DevOps', 'devops', 4),
        # Used professionally (named in the experience bullets)
        ('ETL', 'etl', 4),
        ('Data Pipelines', 'domain', 4),
        ('Data Validation', 'domain', 4),
        ('Data Quality', 'domain', 4),
        ('Reconciliation', 'domain', 4),
        ('Data Modeling', 'domain', 3),
        ('Relational Databases', 'database', 4),
        ('LLM Evaluation', 'ml', 3),
        ('Dashboarding', 'bi', 3),
        ('AI-assisted coding', 'tooling', 3),
        # Used in completed projects
        ('Flask', 'framework', 3),
        ('REST API', 'domain', 3),
        ('SQLite', 'database', 3),
        ('pandas', 'language', 3),
        ('LLM', 'ml', 3),
        ('Testing', 'tooling', 3),
        ('Data Analysis', 'domain', 3),
        # Listed by the user; where they were used was not stated
        ('Java', 'language', 3),
        ('JavaScript', 'language', 2),
        ('NumPy', 'language', 3),
        ('MySQL', 'database', 3),
        ('PostgreSQL', 'database', 3),
        ('ELT', 'etl', 3),
        ('FastAPI', 'framework', 3),
        ('Power BI', 'bi', 3),
        ('DAX', 'bi', 2),
        ('Reporting', 'bi', 3),
        ('AWS', 'cloud', 2),            # "AWS exposure"
        ('CI/CD', 'devops', 3),
        ('Docker', 'devops', 3),
        ('Linux', 'tooling', 3),
        ('Documentation', 'tooling', 3),
        ('RAG', 'ml', 3),
        ('Embeddings', 'ml', 3),
        ('Prompt Engineering', 'ml', 3),
        ('Agent Workflows', 'ml', 3),
        ('scikit-learn', 'ml', 2),
    ]

    # Where each skill is evidenced: 'professional' (named in an EXPERIENCE
    # entry), 'project' (in a completed PROJECTS entry); anything else is
    # 'stated' — listed by the user without saying where it was used. Resume
    # tailoring must never present a 'project' or 'stated' skill as
    # professional experience.
    PROFILE_SKILL_EVIDENCE = {
        **{name: 'professional' for name in (
            'SQL', 'T-SQL', 'SQL Server', 'SSIS', 'Python', 'Git', 'Azure DevOps',
            'ETL', 'Data Pipelines', 'Data Validation', 'Data Quality',
            'Reconciliation', 'Data Modeling', 'Relational Databases',
            'LLM Evaluation', 'Dashboarding', 'AI-assisted coding',
        )},
        **{name: 'project' for name in (
            'Flask', 'REST API', 'SQLite', 'pandas', 'LLM', 'Testing', 'Data Analysis',
        )},
    }

    # The user has said these are NOT professional experience. Never added to
    # PROFILE_SKILLS until the user confirms hands-on work; a posting that
    # requires them shows them as a gap.
    NOT_CLAIMED_SKILLS = [
        'Spark', 'PySpark', 'Microsoft Fabric', 'Azure AI Foundry', 'Databricks',
        'dbt', 'Airflow', 'Kafka', 'Flink', 'Snowflake', 'SAP',
        'Oracle E-Business Suite', 'JD Edwards', 'PeopleSoft', 'Dynamics',
        'Healthcare / PHI data', 'Regulated-data compliance',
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
    # Candidate strategy, restated 2026-10-28: nine priority markets are
    # preferred; home (ME, near Portland) and AR (named 2026-10-27) stay
    # acceptable. Every other state still scores, just lower: de-emphasised,
    # never excluded.
    # AR moved into the preferred list when the user restated it on 2026-11-30.
    PREFERRED_STATES = ['NC', 'OH', 'MN', 'WI', 'PA', 'IN', 'MO', 'GA', 'MI', 'AR']
    ACCEPTABLE_STATES = ['ME']
    # Saturated hub metros, scored below an ordinary non-preferred state
    # unless the role is remote. State scoring alone treated Austin like
    # Houston and Manhattan like Rochester. Matched on the location text,
    # never on the description; (label, pattern).
    DEPRIORITIZED_METROS = [
        ('New York City', r'\bnew\s+york\s+city\b|\bnyc\b|\bmanhattan\b|\bbrooklyn\b'
                          r'|^\s*new\s+york\s*(?:,\s*(?:ny|new\s+york))?\s*(?:,|$)'),
        ('Boston', r'\bboston\b|\bcambridge,\s*(?:ma|massachusetts)\b'),
        ('San Francisco', r'\bsan\s+francisco\b|^\s*sf\s*(?:,|$)|\bbay\s+area\b'),
        ('Seattle', r'\bseattle\b|\bbellevue,\s*(?:wa|washington)\b|\bredmond,\s*(?:wa|washington)\b'),
        ('Austin', r'\baustin\s*(?:,\s*(?:tx|texas)\b|$)'),
        ('Dallas', r'\bdallas\b|\bfort\s+worth\b|\bplano,\s*(?:tx|texas)\b|\birving,\s*(?:tx|texas)\b'),
        ('Chicago', r'\bchicago\b'),
        ('Los Angeles', r'\blos\s+angeles\b|\bsanta\s+monica\b|\bculver\s+city\b'),
    ]
    DEPRIORITIZED_METRO_SCORE = 30.0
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
    # A timeout / connection error / 5xx is retried this many times, with a
    # linear backoff, before a link is reported unreachable.
    VERIFY_TRANSIENT_RETRIES = int(os.getenv('VERIFY_TRANSIENT_RETRIES', '1'))
    VERIFY_RETRY_BACKOFF_SECONDS = float(os.getenv(
        'VERIFY_RETRY_BACKOFF_SECONDS', '0' if UNDER_TEST else '1.5'))
    # Links are checked concurrently (bounded); results are written by the
    # caller's thread so the DB session is never shared.
    VERIFY_CONCURRENCY = int(os.getenv('VERIFY_CONCURRENCY', '6'))
    # Apply destinations checked per Today load, in the background, best shortlist
    # cards first (services/apply_link). The page renders from stored results.
    APPLY_LINK_CHECK_BUDGET = int(os.getenv('APPLY_LINK_CHECK_BUDGET', '15'))
    # Link checks run *during* a refresh for jobs the run just stored that the
    # shortlist would place (best class first), so a qualifying posting can
    # be on Today, verified, before slow sources finish. Bounded per run; the
    # post-run verifier picks up the rest and skips fresh checks.
    VERIFY_INRUN_BUDGET = int(os.getenv('VERIFY_INRUN_BUDGET', '40'))
    VERIFY_INRUN_GRACE_SECONDS = float(os.getenv('VERIFY_INRUN_GRACE_SECONDS', '20'))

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
    # Kept out of scheduled and "Refresh jobs now" runs (comma-separated);
    # still runnable from the manual source picker. For metered APIs whose
    # call budget has not been decided yet.
    SCHEDULE_EXCLUDED_SOURCES = [
        s.strip() for s in os.getenv('SCHEDULE_EXCLUDED_SOURCES', '').split(',')
        if s.strip()
    ]

    DAILY_SOURCES = [
        'foorilla', 'github_newgrad', 'ats', 'freehire', 'adzuna', 'jsearch',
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
    ENABLE_FREEHIRE = os.getenv('ENABLE_FREEHIRE', 'true').lower() == 'true'
    # NUWorks uses NUWORKS_ENABLED (defined above) — one switch, not two.

    # ---- Foorilla ------------------------------------------------------------
    # Anonymous access to foorilla.com's public hiring pages. The documented
    # REST API and the CSV/JSON export both require a paid PRO+ API key, which
    # this project does not have; see scrapers/foorilla_scraper.py.
    #
    # Page 2 of the public feed is now "Continue browsing with PRO" (checked
    # 2026-12-14; it used to be page 3), so one page of 50 listings is the
    # real ceiling, not a self-imposed limit. FOORILLA_DETAIL_BUDGET bounds the follow-up fetches
    # that supply `Published:` dates — the only trustworthy posting date the
    # source offers.
    FOORILLA_MAX_PAGES = int(os.getenv('FOORILLA_MAX_PAGES', '1'))
    FOORILLA_DETAIL_BUDGET = int(os.getenv('FOORILLA_DETAIL_BUDGET', '40'))
    FOORILLA_REQUEST_DELAY = float(os.getenv('FOORILLA_REQUEST_DELAY', '1.0'))
    FOORILLA_TIMEOUT = int(os.getenv('FOORILLA_TIMEOUT', '30'))

    # ---- Freehire ------------------------------------------------------------
    # Keyless public search API (https://freehire.me/docs/api), used as a
    # discovery source; see scrapers/freehire_scraper.py. The docs mention a
    # per-minute rate limit without publishing a number, so volume is kept
    # small: one request per discovery term (seven per scheduled run), one
    # page each, a pause between them, and bounded retries on 429/5xx only.
    # There is deliberately no response cache: page views read the database,
    # and a cache in front of "Refresh jobs now" would make it a refresh that
    # does not fetch (AGENTS.md #31).
    FREEHIRE_BASE_URL = os.getenv('FREEHIRE_BASE_URL', 'https://freehire.me/api/v1')
    FREEHIRE_TIMEOUT = float(os.getenv('FREEHIRE_TIMEOUT', '20'))
    FREEHIRE_MAX_RETRIES = int(os.getenv('FREEHIRE_MAX_RETRIES', '2'))
    FREEHIRE_BACKOFF_SECONDS = float(os.getenv('FREEHIRE_BACKOFF_SECONDS', '2'))
    FREEHIRE_MAX_BACKOFF_SECONDS = float(os.getenv('FREEHIRE_MAX_BACKOFF_SECONDS', '30'))
    FREEHIRE_REQUEST_DELAY = float(os.getenv('FREEHIRE_REQUEST_DELAY', '1.0'))
    FREEHIRE_PAGE_SIZE = int(os.getenv('FREEHIRE_PAGE_SIZE', '50'))
    FREEHIRE_MAX_QUERIES = int(os.getenv('FREEHIRE_MAX_QUERIES', '8'))
    # A discovery run fetches every API source concurrently. A source still
    # running this long after the run started is reported `failed` (timed
    # out); what it returned before then is kept, and no other source waits.
    SOURCE_FETCH_DEADLINE_SECONDS = float(os.getenv('SOURCE_FETCH_DEADLINE_SECONDS', '900'))

    # --- Actionable shortlist (services/shortlist.py) ----------------------
    # User brief, 2026-11-25. The shortlist is a read model: it orders the
    # screened pool with these weights and never writes a score, band or
    # verdict back. The five components, in the user's own split.
    SHORTLIST_WEIGHTS = {
        'duties': 0.40,         # role duties and skills
        'timing': 0.25,         # graduation / start-date fit and seniority
        'authorization': 0.20,  # work-authorization evidence
        'freshness': 0.10,      # posting freshness and application status
        'preference': 0.05,     # location and industry preferences
    }
    SHORTLIST_SIZE = int(os.getenv('SHORTLIST_SIZE', '10'))
    # Search the last 24 hours first, then widen to 72 hours and 7 days.
    SHORTLIST_WINDOWS_HOURS = (24, 72, 168)
    SHORTLIST_MIN_SCORE = float(os.getenv('SHORTLIST_MIN_SCORE', '55'))
    SHORTLIST_STRONG_SCORE = float(os.getenv('SHORTLIST_STRONG_SCORE', '70'))
    # "New find" = first seen by us within this many hours.
    SHORTLIST_NEW_FIND_HOURS = int(os.getenv('SHORTLIST_NEW_FIND_HOURS', '72'))
    # Older postings with an explicit 2027 graduation/start window stay
    # visible in their own section for this long after we first saw them.
    SHORTLIST_COHORT_LOOKBACK_DAYS = int(os.getenv('SHORTLIST_COHORT_LOOKBACK_DAYS', '120'))
    # Title priority groups. A and B are target titles; C titles qualify only
    # when the posting's duties show substantial SQL / Python / pipeline /
    # reporting work (SHORTLIST_DUTY_MIN distinct duty signals).
    # Restated by the user 2026-11-30: A is the priority list (Data Engineer,
    # Analytics Engineer, Data Quality Engineer, BI Engineer, Database
    # Engineer, Data Analyst); B is the adjacent data lane; C (software,
    # backend, AI) qualifies only with substantial data / AI-infrastructure /
    # platform duties (SHORTLIST_DUTY_MIN_C signals).
    SHORTLIST_TITLE_GROUPS = {
        'A': ['data engineer', 'analytics engineer', 'data quality engineer', 'bi engineer',
              'business intelligence engineer', 'database engineer', 'data analyst',
              'etl developer', 'etl engineer', 'data integration engineer',
              'data integration developer', 'data warehouse developer',
              'data warehouse engineer', 'data platform engineer'],
        'B': ['ai data engineer', 'bi developer', 'business intelligence developer',
              'power bi developer', 'data warehouse analyst', 'reporting analyst',
              'data quality analyst', 'data validation analyst', 'sql developer',
              'database developer', 'database administrator', 'dba',
              'business intelligence analyst', 'bi analyst', 'analytics analyst'],
        'C': ['software engineer', 'software developer', 'backend engineer',
              'back end engineer', 'back-end engineer', 'backend developer',
              'ai engineer', 'ml engineer', 'machine learning engineer',
              'platform engineer', 'infrastructure engineer',
              'research data analyst', 'research programmer', 'research analyst',
              'game analytics', 'telemetry analyst', 'systems analyst',
              'business systems analyst', 'reporting specialist'],
    }
    SHORTLIST_DUTY_SIGNALS = [
        'sql', 't-sql', 'sql server', 'python', 'etl', 'elt', 'ssis', 'data pipeline',
        'data pipelines', 'data warehouse', 'data warehousing', 'data model', 'data modeling',
        'stored procedure', 'power bi', 'dax', 'reporting', 'dashboard',
        'data quality', 'data validation', 'relational database', 'fastapi',
        'data platform', 'data infrastructure', 'ai infrastructure', 'ml infrastructure',
        'ml platform', 'platform engineering', 'rest api', 'rest apis', 'backend api',
        'backend apis', 'airflow', 'spark', 'kafka', 'feature store', 'vector database',
    ]
    SHORTLIST_DUTY_MIN = int(os.getenv('SHORTLIST_DUTY_MIN', '2'))
    SHORTLIST_DUTY_MIN_C = int(os.getenv('SHORTLIST_DUTY_MIN_C', '3'))
    # The skills the user matches on (2026-11-30), with the wording postings
    # use for each. "Why it matched" names the ones a posting asks for.
    SHORTLIST_CORE_SKILLS = {
        'Python': ['python'],
        'SQL / T-SQL': ['sql', 't-sql', 'tsql'],
        'SQL Server': ['sql server', 'mssql', 'ms sql'],
        'SSIS / ETL': ['ssis', 'etl', 'elt', 'data pipeline', 'data pipelines'],
        'Data validation': ['data validation', 'data quality', 'data integrity'],
        'Relational modeling': ['data modeling', 'data model', 'relational database',
                                'relational modeling', 'dimensional modeling', 'schema design'],
        'Power BI': ['power bi', 'powerbi', 'dax'],
        'Backend APIs': ['rest api', 'rest apis', 'restful', 'fastapi', 'flask', 'backend api',
                         'backend apis', 'api development'],
    }
    # An early-career lead needs this many core skills (or a match-skills
    # score of 70) and no stated requirement above SHORTLIST_EARLY_MAX_YEARS.
    SHORTLIST_STRONG_SKILLS = int(os.getenv('SHORTLIST_STRONG_SKILLS', '3'))
    SHORTLIST_EARLY_MAX_YEARS = float(os.getenv('SHORTLIST_EARLY_MAX_YEARS', '2'))
    # How many material changes are kept per job (services/changes).
    JOB_CHANGE_HISTORY_LIMIT = int(os.getenv('JOB_CHANGE_HISTORY_LIMIT', '20'))
    # Early-career evidence in a title or posting.
    SHORTLIST_EARLY_CAREER_SIGNALS = [
        'new grad', 'new graduate', 'new college grad', 'new college graduate',
        'university graduate', 'university grad', 'recent graduate', 'early career',
        'entry level', 'entry-level', 'associate', 'junior', 'graduate development',
        'rotational program', 'rotation program', 'engineer i', 'analyst i',
        'developer i', '0-2 years', '0 - 2 years', '2027',
    ]
    # A small location preference, restated 2026-11-30: NC, OH, MN, WI, PA,
    # IN, MO, GA, MI and AR when fit is similar. U.S. remote ranks just below
    # them; anything else in the US is neutral, never penalised or hidden.
    SHORTLIST_PREFERRED_LOCATIONS = [
        r',\s*(?:nc|oh|mn|wi|pa|in|mo|ga|mi|ar)\b',
        r'\b(?:north carolina|ohio|minnesota|wisconsin|pennsylvania|indiana|missouri|'
        r'georgia|michigan|arkansas)\b',
        r'\bcharlotte\b', r'\braleigh\b', r'\bdurham\b', r'\bchapel hill\b', r'\bcary,\s*nc\b',
        r'\bdetroit\b', r'\bann arbor\b', r'\bdearborn\b', r'\bcolumbus,\s*oh', r'\bcincinnati\b',
        r'\bcleveland\b', r'\bminneapolis\b', r'\bst\.?\s*paul\b', r'\bmilwaukee\b',
        r'\bmadison,\s*wi', r'\bpittsburgh\b', r'\bindianapolis\b', r'\bst\.?\s*louis\b',
        r'\bkansas city\b', r'\batlanta\b', r'\bbentonville\b', r'\blittle rock\b',
    ]
    # Interest industries (a minor signal). Gaming and automotive have no
    # industry code, so they are matched on the employer / posting text.
    SHORTLIST_INTEREST_INDUSTRIES = ['FINANCE', 'INSURANCE', 'HEALTHCARE',
                                     'HEALTHCARE_TECHNOLOGY', 'RETAIL', 'TECHNOLOGY']
    SHORTLIST_INTEREST_KEYWORDS = ['video game', 'video games', 'game studio', 'gaming',
                                   'automotive', 'electric vehicle', 'vehicle manufacturer']
    # Request bound on when Freehire first recorded a listing. Never a
    # posting date; matches SCRAPE_MAX_AGE_DAYS by default.
    FREEHIRE_OPEN_WITHIN_DAYS = int(os.getenv('FREEHIRE_OPEN_WITHIN_DAYS', '14'))
    # Freehire also relays other job boards (Adzuna, Himalayas, WhatJobs...),
    # whose links are not employer application URLs. Off by default.
    FREEHIRE_INCLUDE_AGGREGATOR_COPIES = os.getenv(
        'FREEHIRE_INCLUDE_AGGREGATOR_COPIES', 'false').lower() == 'true'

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
            # Checked 2026-12-14: every /api/public/* path 404s and the
            # developer docs redirect to /about. The 403s the runs recorded
            # were Cloudflare's bot challenge in front of that 404. Remove
            # this once the API answers again.
            'unavailable': 'Public API retired by The Muse (/api/public/jobs '
                           'returns 404; developer docs removed)',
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
            'notes': 'Anonymous access: employer name redacted, 1 page (50 listings) max. '
                     'The API and bulk export need a paid PRO+ key.',
        },
        'freehire': {
            'label': 'Freehire (open job index)',
            'kind': 'api', 'enable_flag': 'ENABLE_FREEHIRE', 'requires': [],
            'signup_url': 'https://freehire.me/docs/api',
            'notes': 'Keyless public API, used for discovery only. Search '
                     'returns a description preview; the full text and the '
                     'apply-link check come from the employer ATS.',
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

    # Substrings of an application URL that mark it as a job-board or relay
    # page rather than the employer's own application. Such a link can be
    # live and still not be where you apply, so services/eligibility holds
    # the job at REVIEW and Apply stays disabled.
    RELAY_APPLY_URL_MARKERS = (
        'foorilla.com', 'adzuna.', 'remoteok.com', 'themuse.com',
        'remotive.com', 'arbeitnow.', 'linkedin.com/jobs', 'indeed.com',
        '/jobgether/', 'jobgether.com',
        # Seen as apply hosts in the stored pool (2026-11-25): job boards
        # (Arbeitnow also serves .ch / .co.uk) and a recruiting agency's ATS.
        'dice.com', 'builtin.com', 'startup.jobs', 'ziprecruiter.com',
        'glassdoor.com', 'app.loxo.co',
        # Freehire's own redirect, stored when its API gives no employer URL.
        'freehire.me/api/v1/go/',
    )
    # Links the checker never fetches: a relay's click-through redirect
    # counts as an application on the relay's side, and its answer would be
    # about the relay, not the employer's posting.
    UNCHECKED_LINK_PATTERNS = (r'^https://freehire\.me/api/v1/go/',)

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
        # Structured fields: "Sponsorship Available: No" (UAMS, stored
        # 2026-10-09), "Visa Sponsorship: No". A plain statement, not an
        # unclear one — it used to fall through to the YELLOW `sponsorship`
        # catch-all.
        (r'\bsponsorship(?:\s+(?:available|offered|provided|possible))?\s*[:?\-\u2013]\s*(?:no|none)\b',
         'Employer states sponsorship is not available'),
        # The article is optional: "CANDIDATE MUST BE US Citizen" (Highmark,
        # stored 2026-10-14) slipped past `must be a u.s. citizen`. The
        # lookahead keeps "must be a U.S. citizen or authorized to work" out:
        # that sentence admits non-citizens, so it is an unclear statement
        # (AUTH_UNCLEAR_PATTERNS), never a requirement.
        (r'\bmust\s+be\s+(?:an?\s+)?(?:u\.?s\.?|united\s+states)\s+citizens?\b'
         r'(?!\s*,?\s*(?:or|and/or)\s+(?:be\s+)?(?:otherwise\s+)?(?:legally\s+)?'
         r'(?:authorized|eligible|able|permitted|have|has|possess|hold)\b)',
         'US citizenship required'),
        # "U.S. Citizenship status is required" (Sierra Nevada Corp.) — the
        # optional "status" is the only difference from the plain form.
        (r'u\.?s\.? citizen(?:s|ship)?\s+(?:status\s+)?(?:only|is required|required)', 'US citizenship required'),
        (r'united states citizen(?:s|ship)?\s+(?:only|required)', 'US citizenship required'),
        (r'(?:active\s+)?security clearance\s+(?:is\s+)?required', 'Security clearance required'),
        (r'active\s+(?:ts|top secret|secret)\s+clearance', 'Security clearance required'),
        (r'(?:needs?|requires?)\s+an?\s+active\s+(?:u\.?s\.?\s+)?(?:government\s+)?security clearance',
         'Security clearance required'),
        (r'(?:ts|top secret)\s*[/\\]\s*(?:sci|ssbi)', 'Security clearance required'),
        # Also "...obtain and maintain a Secret U.S. Security Clearance".
        (r'ability to obtain (?:and maintain )?(?:an? )?(?:(?:secret|top secret|ts)\s+)?'
         r'(?:u\.?s\.?\s+)?(?:government\s+)?security clearance', 'Security clearance required'),
        (r'(?:we (?:are )?(?:do|will) not|cannot|unable to)\s+(?:be able to\s+)?sponsor', 'Employer states it will not sponsor'),
        (r'\b(?:do|does|will|can|could)\s*(?:not|n\'t)\s+sponsor\b', 'Employer states it will not sponsor'),
        (r'\b(?:do|does|will|can|could)\s*(?:not|n\'t)\s+(?:be able to\s+)?'
         r'(?:provide|offer|support|pursue|file|apply for)\b[^.]{0,80}?'
         r'(?:sponsorship|visa|immigration)', 'Employer states it will not sponsor'),
        (r'\b(?:is|are)\s+not\s+(?:currently\s+)?(?:providing|offering|sponsoring)'
         r'\b[^.]{0,60}(?:sponsorship|visa|immigration)', 'Employer states it will not sponsor'),
        # A qualifier may sit before "sponsorship": "unable to provide visa
        # sponsorship" (AssetMark, Pima County, stored 2026-10-14) fell through
        # to the YELLOW `sponsorship` catch-all.
        (r'\b(?:unable|not able|not willing|unwilling)\s+to\s+'
         r'(?:sponsor|(?:provide|offer)\s+(?:(?:visa|h-?1b|immigration|employment|work)\s+)?sponsorship)',
         'Employer states it will not sponsor'),
        # An optional aside, in parentheses -- "Sponsorship (including H-1B,
        # OPT/CPT, EAD) is not available" (LabCorp) -- or between commas --
        # "visa sponsorship, including future sponsorship for OPT holders, is
        # not available" (Global Payments, stored 2026-10-09).
        (r'(?:visa\s+|immigration[\s-]related\s+)?sponsorship'
         r'(?:\s+\([^)]{0,100}\)|\s*,[^,.;()]{0,100},)?\s+(?:is\s+|will\s+)?'
         r'not\s+(?:be\s+)?(?:available|offered|provided|possible|supported)',
         'No sponsorship available'),
        (r'no\s+(?:visa\s+|immigration\s+)?sponsorship\s+(?:is\s+)?'
         r'(?:available|provided|offered)', 'No sponsorship available'),
        (r'\bnot\s+eligible\s+for\b[^.]{0,50}(?:sponsorship|visa)',
         'Role stated as not eligible for sponsorship'),
        # "Not eligible for immigration/work authorization support now or in
        # the future" (Tyson Foods, 2026-10-28) names neither "sponsorship"
        # nor "visa", so it fell through to the YELLOW "work authorization"
        # catch-all.
        (r'\bnot\s+eligible\s+for\b[^.]{0,30}(?:immigration|work\s+authori[sz]ation)'
         r'[^.]{0,30}\bsupport\b',
         'Role stated as not eligible for immigration support'),
        # "We are unable to consider applicants who require visa sponsorship
        # or OPT extensions at any point" (University of Maine System).
        (r'\b(?:unable\s+to|cannot|can\s*not|will\s+not|do\s+not|not\s+able\s+to)\s+consider\s+'
         r'(?:applicants|candidates|individuals)\s+who\s+(?:will\s+|currently\s+|now\s+)?'
         r'(?:require|need)\b[^.]{0,40}?(?:sponsorship|visa|immigration)',
         'Employer will not consider candidates who need sponsorship'),
        # "Please do not apply for this role if at any time (now or in the
        # future) you will need immigration support (i.e., H-1B, TN, STEM OPT
        # Training Plans)" (CSAA Insurance).
        (r'\bdo\s+not\s+apply\b[^.]{0,100}?\b(?:need|require)s?\s+'
         r'(?:visa\s+|immigration\s+|employment\s+)?(?:support|sponsorship)',
         'Employer asks candidates who need sponsorship not to apply'),
        # In posting language "no sponsorship required/needed" is addressed at the
        # candidate: you must already be authorized without employer sponsorship.
        (r'\bno\s+(?:visa\s+)?sponsorship\s+(?:is\s+)?(?:required|needed)',
         'Requires authorization without sponsorship'),
        (r'\bno\s+(?:visa\s+)?sponsorship(?:\s+(?:now\s+)?or\s+(?:in\s+the\s+)?future)?\b', 'No sponsorship available'),
        (r'\bwithout\s+sponsorship\b', 'Requires authorization without sponsorship'),
        # "...live and work in the country ... without visa support or
        # sponsorship" (Cisco, 2026-10-28).
        (r'\bwithout\s+(?:visa\s+|immigration\s+)?support\s+or\s+sponsorship\b',
         'Requires authorization without sponsorship'),
        (r'without\s+(?:the need for\s+)?(?:current or future\s+)?(?:visa\s+)?sponsorship', 'Requires authorization without sponsorship'),
        # "authorized to work without requiring sponsorship now or in the future"
        (r'without\s+(?:requiring|needing|the\s+need\s+(?:for|of))\s+(?:(?:current|now)\s+or\s+'
         r'(?:in\s+the\s+)?future\s+)?(?:visa\s+|employer\s+|immigration\s+)?sponsorship',
         'Requires authorization without sponsorship'),
        # The scope can sit between "need" and "for": "without need now or in
        # the future for sponsorship for employment-based visa status"
        # (University of Tennessee, 2026-10-20).
        (r'\bwithout\s+(?:the\s+|any\s+)?need\b[^.]{0,40}?\bfor\s+(?:[\w-]+\s+){0,2}?sponsorship',
         'Requires authorization without sponsorship'),
        # "We are unable to support current or future work authorization."
        # The subject is required: "applicants who do not provide work
        # authorization documents" is about the applicant, not a refusal.
        (r'\b(?:we|the\s+company|the\s+employer|this\s+(?:role|position))\s+(?:(?:do|does|will|can|could|are)\s*'
         r'(?:not|n\'t)|cannot|(?:are\s+|is\s+)?unable\s+to)\s+(?:be\s+able\s+to\s+)?(?:provide|offer|support|sponsor)\b'
         r'[^.]{0,60}?(?:work|employment)\s+authori[sz]ation',
         'Employer will not support current or future work authorization'),
        (r'do(?:es)? not (?:now or in the future )?require sponsorship', 'Requires authorization without sponsorship'),
        (r'(?:must|do|does|will|can)\s?not\s+(?:now or in the future\s+)?require\b[^.]{0,60}sponsorship', 'Requires authorization without sponsorship'),
        (r'not require sponsorship (?:now or in the future|to work)', 'Requires authorization without sponsorship'),
        (r'permanent resident(?:s)?\s+(?:or|and)\s+citizen(?:s)?\s+only', 'Citizen/PR only'),
        (r'green card holder(?:s)?\s+(?:or|and)\s+(?:u\.?s\.? )?citizen(?:s)?\s+only', 'Citizen/PR only'),
        # Word-bounded: a bare `itar` matched "mil*itar*y", so every EEO
        # statement mentioning "protected veteran and military status" read as
        # an export-control restriction (AGENTS.md #17, same bug class).
        (r'\bitar\b', 'ITAR / export-control restriction'),
        (r'(?:must be a )?(?:u\.?s\.? )?person(?:s)? as defined by (?:itar|export)', 'ITAR / export-control restriction'),
        # A requirement, not an unclear mention: OPT is time-limited
        # authorization, so "unrestricted" excludes it unless the employer
        # says otherwise. It used to sit in AUTH_UNCLEAR_PATTERNS *after* the
        # generic "work authorization" rule, which always matched first, so
        # Medtronic's "Roles below the Principal level require candidates to
        # possess unrestricted U.S. work authorization at the time of hire and
        # for the duration of employment" read as "mentioned without detail"
        # (2026-11-30). A soft refusal: REVIEW, a restricted lead, or -- scoped
        # to the duration of employment (AUTH_DURATION_SCOPE_PATTERN) -- a
        # quoted shortlist conflict.
        (r'\bunrestricted\s+(?:(?:u\.?s\.?|united\s+states)\s+)?(?:work|employment)\s+'
         r'(?:authori[sz]ation|eligibility)'
         r'|\bauthori[sz]ed\s+to\s+work\b[^.]{0,60}?\bwithout\s+(?:any\s+)?restrictions?\b',
         'Requires unrestricted US work authorization'),
    ]

    # A match sets status GREEN with the matched sentence as evidence.
    AUTH_FRIENDLY_PATTERNS = [
        (r'(?:will|can|do)\s+sponsor', 'Employer states it sponsors'),
        (r'(?:visa|h-?1b|h1-?b)\s+sponsorship\s+(?:is\s+)?(?:available|offered|provided)', 'Sponsorship available'),
        (r'sponsor(?:ship)?\s+(?:for\s+)?(?:eligible\s+)?(?:candidates|applicants|employees)', 'Sponsorship offered'),
        (r'open to (?:candidates on\s+)?(?:f-?1|opt|stem opt|cpt)\b', 'Open to OPT/F-1'),
        (r'\bsponsorship(?:\s+(?:available|offered|provided))?\s*[:?\-\u2013]\s*yes\b',
         'Employer states sponsorship is available'),
        (r'we\s+(?:provide|offer)\s+(?:visa\s+)?sponsorship', 'Sponsorship offered'),
        # "Visa Sponsorships (100% paid by the company) i.e., New H-1B, H-1B
        # Transfer, O-1, and Green Card" in a benefits list (KISS). Read as
        # "Sponsorship mentioned without a clear position" before.
        (r'\bvisa\s+sponsorships?\b(?:[^.]|\b(?:i\.e|e\.g)\.){0,80}?\b(?:new\s+)?h-?1b\b',
         'Posting lists visa sponsorship (H-1B) among its benefits'),
    ]

    # Phrases that indicate authorization is discussed but the outcome is unclear.
    AUTH_UNCLEAR_PATTERNS = [
        # An employer characteristic, not a statement that this role
        # sponsors (it used to read as GREEN).
        (r'cap[\s-]?exempt', 'H-1B cap-exempt employer stated; sponsorship for this role not stated'),
        (r'must be (?:legally )?authorized to work', 'Requires work authorization; sponsorship not addressed'),
        # The counterpart of the citizenship lookahead in AUTH_BLOCKING_PATTERNS:
        # "must be a U.S. citizen or authorized to work" admits non-citizens.
        (r'(?:u\.?s\.?|united\s+states)\s+citizens?\s*,?\s*(?:or|and/or)\s+(?:be\s+)?(?:otherwise\s+)?'
         r'(?:legally\s+)?(?:authorized|eligible|permitted)',
         'Citizenship or other work authorization accepted; sponsorship not addressed'),
        (r'work authorization', 'Work authorization mentioned without detail'),
        (r'sponsorship', 'Sponsorship mentioned without a clear position'),
        (r'visa status', 'Visa status mentioned without detail'),
        # LSEG, stored 2026-10-09: "Ideal candidates will have the rights to
        # work in the US without restrictions". Stated, but as a preference,
        # so YELLOW with an accurate reason instead of "not mentioned".
        (r'rights? to work in the (?:u\.?s\.?|united states)[^.]{0,40}?without restrictions?',
         'Asks for unrestricted US work authorization; sponsorship not addressed'),
    ]

    # Which AUTH_BLOCKING_PATTERNS rule the candidate out on their own. The
    # rest — "we do not sponsor", "Sponsorship Available: No", "no
    # sponsorship required" — refuse sponsorship without saying how OPT is
    # treated, and post-completion OPT needs no employer sponsorship, so
    # services/sponsorship reports them as YELLOW (manual review), not RED.
    # User rule, 2026-10-27.
    AUTH_HARD_BLOCK_REASONS = frozenset({
        'US citizenship required',
        'Security clearance required',
        'Citizen/PR only',
        'ITAR / export-control restriction',
    })
    # A refusal scoped to the future ("now or in the future", "current or
    # future", "future sponsorship") is also hard: the candidate's profile
    # (WORK_AUTHORIZATION.needs_future_sponsorship) answers that question
    # "yes", so the requirement itself excludes them once OPT ends.
    AUTH_FUTURE_SCOPE_PATTERN = (
        r'\b(?:now|current(?:ly)?|today)\s+or\s+(?:in\s+the\s+|at\s+any\s+(?:point|time)\s+in\s+the\s+)?future\b'
        r'|\bfuture\s+(?:visa\s+|immigration\s+|employment\s+|work\s+)?sponsorship\b'
        r'|\bat\s+any\s+(?:point|time)\s+in\s+the\s+future\b'
        # "...who require visa sponsorship or OPT extensions at any point"
        # (University of Maine System): ever, so the future is included.
        r'|\b(?:require|need)s?\b[^.]{0,60}\bat\s+any\s+(?:point|time)\b'
    )
    # Unrestricted authorization "at the time of hire and for the duration of
    # employment" (Medtronic) rules out an OPT start for the whole job. It
    # stays a soft refusal here -- a hard block would hide the row -- and the
    # shortlist shows it as a quoted conflict (`unrestricted_authorization`),
    # never on the main list.
    AUTH_DURATION_SCOPE_PATTERN = (
        r'\bfor\s+the\s+(?:entire\s+|full\s+|whole\s+)?duration\s+of\s+'
        r'(?:your\s+|their\s+|the\s+)?employment\b'
    )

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
        # Same as the unknown-source default: Freehire is a relay, and adding
        # it must not lift quality above what any unlisted source gets.
        'freehire': 0.6,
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
