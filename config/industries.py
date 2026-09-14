"""Industry taxonomy (V2 §6).

V2's industry strategy is to deliberately search sectors that technology job
seekers overlook. The pre-V2 list had 24 entries and covered the big ones
(Manufacturing, Energy, Logistics, Aerospace), but was missing most of the
specific sectors §6 names — Medical Devices, Animal Health, Laboratory /
Diagnostics, Utilities, Rail, Ports, Maritime, Shipbuilding, Packaging,
Paper / Pulp, Metrology, Testing / Inspection, Higher-Ed Research, Waste
Management, Building Materials and Scientific Instrumentation.

Two rules carried over from the pre-V2 module and kept deliberately:

* **"Under the radar" means "outside the high-volume tech-sector default",
  never "low competition".** §6 is explicit about this. Competition is only
  ever reported from legitimate evidence, and otherwise UNKNOWN.
* **Signals are evidence, not classification by employer.** A phrase matched
  in the posting text or company name is recorded as the evidence for the
  industry, so the UI can show *why* a job was labelled.

Signal phrases are matched against the job title + description (and, as
corroboration only, the company name). More specific industries are checked
before broader ones — see ``MATCH_ORDER``.
"""

# ---------------------------------------------------------------------------
# Core industries — the high-volume sectors a normal tech search already hits
# ---------------------------------------------------------------------------
CORE = {
    'TECHNOLOGY': {
        'label': 'Technology / Software',
        # 'internet' was removed: it matched Allstate's "reimbursement to help
        # offset internet costs" and Stripe's "GDP of the internet" boilerplate,
        # classifying an insurer as Technology. 'saas' alone matched skills
        # lists ("hr, recruiter, consulting, assembly, saas, golang"), so it is
        # only trusted as part of a phrase describing the employer.
        'signals': ['software company', 'technology company', 'data center',
                    'saas product', 'saas platform', 'saas business',
                    'saas company', 'saas subscription', 'saas application',
                    'developer platform', 'cloud platform'],
        'company': ['software', 'cloud', 'digital', 'datadog', 'snowflake',
                    'databricks', 'amazon', 'microsoft', 'google', 'oracle'],
    },
    # Key kept as FINANCE (not FINANCIAL_SERVICES) because 28 stored rows
    # already carry it; the §6 wording lives in the label.
    'FINANCE': {
        'label': 'Financial Services / Banking',
        # Bare 'payments' matched Airbnb's "from trust to payments, and from
        # customer service to marketing" boilerplate. Payment *companies*
        # describe themselves more specifically, and Stripe still matches via
        # 'fintech'.
        'signals': ['bank', 'banking', 'financial services', 'investment',
                    'asset management', 'hedge fund', 'credit union',
                    'trading', 'payment processing', 'payments platform',
                    'payments company', 'payments infrastructure',
                    'wealth management', 'fintech',
                    'capital markets', 'lending'],
        'company': ['bank', 'capital', 'financial', 'fidelity', 'jpmorgan',
                    'goldman', 'investment', 'wells fargo', 'bofa'],
    },
    'HEALTHCARE': {
        'label': 'Healthcare / Medical',
        'signals': ['hospital', 'patient care', 'clinical care', 'health system',
                    'pharmaceutical', 'biotech', 'payer', 'provider network',
                    'ehr', 'electronic health record'],
        'company': ['health', 'medical', 'hospital', 'clinic', 'pharma',
                    'biogen', 'pfizer', 'unitedhealth', 'optum', 'aetna'],
    },
    'CONSULTING': {
        'label': 'Consulting',
        'signals': ['consulting', 'advisory services', 'client engagements',
                    'management consulting'],
        'company': ['consulting', 'deloitte', 'accenture', 'mckinsey', 'kpmg',
                    'pwc', 'bain'],
    },
    'RETAIL': {
        'label': 'Retail / Ecommerce',
        'signals': ['retail', 'e-commerce', 'ecommerce', 'merchandising',
                    'point of sale', 'store operations', 'omnichannel'],
        'company': ['retail', 'ecommerce', 'walmart', 'shopify', 'target'],
    },
    'INSURANCE': {
        'label': 'Insurance',
        'signals': ['insurance', 'underwriting', 'actuarial', 'reinsurance',
                    'claims processing', 'policyholder', 'property and casualty'],
        'company': ['insurance', 'liberty mutual', 'nationwide', 'allstate',
                    'progressive', 'travelers', 'geico'],
    },
    'TELECOMMUNICATIONS': {
        'label': 'Telecommunications',
        'signals': ['telecom', 'telecommunication', 'wireless carrier', '5g',
                    'broadband', 'fiber network'],
        'company': ['telecom', 'verizon', 'at&t', 'comcast', 't-mobile'],
    },
    'GOVERNMENT': {
        'label': 'Government / Public Sector',
        'signals': ['government', 'federal agency', 'public sector',
                    'municipal', 'state agency', 'civic technology'],
        'company': ['county', 'city of', 'state of', 'department of'],
    },
    # Key kept as EDUCATION for the same reason (6 stored rows).
    'EDUCATION': {
        'label': 'Higher Education / Research Technology',
        # 'campus' was removed: in new-grad postings it means campus
        # *recruiting*. It classified "Campus Data Engineer Intern" at Jump
        # Trading and "AI Research Scientist - Campus" at Two Sigma — both
        # hedge funds — as Education.
        'signals': ['university', 'higher education', 'academic research',
                    'research computing', 'research institute',
                    'laboratory research', 'grant-funded'],
        'company': ['university', 'college', 'institute', 'school of'],
    },
}


# ---------------------------------------------------------------------------
# Under-the-radar industries — §6's target list
# ---------------------------------------------------------------------------
UNDER_THE_RADAR = {
    'MANUFACTURING': {
        'label': 'Manufacturing',
        'signals': ['manufactur', 'factory', 'production floor', 'plant floor',
                    'assembly line', 'shop floor', 'discrete manufacturing',
                    'lean manufacturing', 'oem'],
        'company': ['manufactur', 'industries', 'caterpillar', 'deere',
                    'bosch', '3m'],
    },
    'INDUSTRIAL_TECHNOLOGY': {
        'label': 'Industrial Technology',
        'signals': ['industrial technology', 'industrial equipment',
                    'industrial systems', 'industrial iot', 'iiot',
                    'machine data', 'equipment telemetry'],
        'company': ['industrial', 'technologies inc'],
    },
    'INDUSTRIAL_AUTOMATION': {
        'label': 'Industrial Automation',
        'signals': ['industrial automation', 'plc', 'scada', 'hmi',
                    'control systems', 'robotics integration',
                    'programmable logic controller', 'motion control'],
        'company': ['automation', 'rockwell', 'honeywell', 'siemens'],
    },
    'MEDICAL_DEVICES': {
        'label': 'Medical Devices',
        'signals': ['medical device', 'medical devices', 'fda 510',
                    'iso 13485', 'implantable', 'surgical instrument',
                    'in vitro diagnostic', 'device manufacturing',
                    'regulated medical'],
        # 'medical' was moved to HEALTHCARE: "Olympic Medical Center" is a
        # hospital, and a hospital is not a device manufacturer. Device makers
        # are matched by name or by the regulatory signals above.
        'company': ['medtronic', 'stryker', 'boston scientific',
                    'baxter', 'becton'],
    },
    'HEALTHCARE_TECHNOLOGY': {
        'label': 'Healthcare Technology',
        'signals': ['healthcare technology', 'health tech', 'hl7', 'fhir',
                    'clinical data', 'claims data', 'healthcare analytics',
                    'health informatics', 'interoperability'],
        'company': ['health tech', 'epic systems', 'cerner', 'athenahealth'],
    },
    'ANIMAL_HEALTH': {
        'label': 'Animal Health / Veterinary Technology',
        'signals': ['animal health', 'veterinary', 'livestock', 'companion animal',
                    'animal diagnostics', 'poultry', 'swine', 'dairy herd',
                    'pet health'],
        'company': ['idexx', 'zoetis', 'elanco', 'veterinary', 'animal health'],
    },
    'LABORATORY_DIAGNOSTICS': {
        'label': 'Laboratory / Diagnostics',
        'signals': ['laboratory information', 'lims', 'clinical laboratory',
                    'diagnostics', 'assay', 'specimen', 'pathology',
                    'reference laboratory', 'sample tracking'],
        'company': ['labcorp', 'quest diagnostics', 'laboratories',
                    'diagnostics'],
    },
    'SCIENTIFIC_INSTRUMENTATION': {
        'label': 'Scientific Instrumentation',
        'signals': ['scientific instrument', 'analytical instrument',
                    'mass spectrometry', 'chromatography', 'spectroscopy',
                    'instrument software', 'microscopy'],
        'company': ['thermo fisher', 'agilent', 'waters corporation',
                    'perkinelmer', 'bruker', 'instruments'],
    },
    'METROLOGY': {
        'label': 'Calibration / Metrology',
        'signals': ['calibration', 'metrology', 'measurement uncertainty',
                    'gage', 'gauge calibration', 'dimensional measurement',
                    'traceability to nist'],
        'company': ['metrology', 'calibration', 'mitutoyo', 'fluke'],
    },
    'TESTING_INSPECTION': {
        'label': 'Testing / Inspection / Certification',
        'signals': ['testing inspection', 'inspection and certification',
                    'third-party testing', 'conformity assessment',
                    'nondestructive testing', 'product certification',
                    'accredited laboratory', 'audit and certification'],
        'company': ['bureau veritas', 'sgs', 'intertek', 'ul solutions',
                    'dekra', 'tuv'],
    },
    'ENVIRONMENTAL_TESTING': {
        'label': 'Environmental Testing',
        'signals': ['environmental testing', 'environmental laboratory',
                    'air quality monitoring', 'soil sampling',
                    'contaminant analysis', 'environmental compliance',
                    'emissions monitoring'],
        'company': ['environmental', 'eurofins', 'pace analytical'],
    },
    'ENERGY': {
        'label': 'Energy',
        'signals': ['energy sector', 'oil and gas', 'upstream', 'downstream',
                    'renewable energy', 'solar', 'wind farm', 'power generation',
                    'battery storage'],
        'company': ['energy', 'shell', 'chevron', 'exelon', 'nextera'],
    },
    'UTILITIES': {
        'label': 'Utilities',
        'signals': ['utility company', 'utilities', 'electric utility',
                    'gas utility', 'ratepayer', 'smart meter', 'ami data',
                    'outage management', 'transmission and distribution',
                    'public utility'],
        'company': ['utilities', 'edison', 'duke energy', 'dominion',
                    'consolidated edison', 'power company'],
    },
    'WATER': {
        'label': 'Water / Wastewater',
        'signals': ['wastewater', 'water treatment', 'drinking water',
                    'water utility', 'stormwater', 'water quality',
                    'sewer', 'water district'],
        'company': ['water', 'aqua', 'veolia'],
    },
    'WASTE_MANAGEMENT': {
        'label': 'Waste Management',
        'signals': ['waste management', 'solid waste', 'recycling',
                    'landfill', 'waste collection', 'materials recovery',
                    'hazardous waste'],
        'company': ['waste', 'republic services', 'casella'],
    },
    'LOGISTICS': {
        'label': 'Logistics',
        'signals': ['logistics', 'freight', 'less-than-truckload', 'ltl',
                    'last mile', 'warehouse management', 'wms',
                    'distribution center', 'fleet management',
                    'transportation management'],
        'company': ['logistics', 'ups', 'fedex', 'xpo', 'chr robinson'],
    },
    'SUPPLY_CHAIN': {
        'label': 'Supply Chain',
        'signals': ['supply chain', 'procurement', 'strategic sourcing',
                    'inventory planning', 'demand planning', 's&op',
                    'supplier management'],
        'company': ['supply chain'],
    },
    'TRANSPORTATION': {
        'label': 'Transportation',
        'signals': ['transportation', 'transit authority', 'public transit',
                    'trucking', 'fleet telematics', 'mobility services'],
        'company': ['transportation', 'transit', 'trucking'],
    },
    'RAIL': {
        'label': 'Rail',
        'signals': ['railroad', 'rail network', 'railway', 'locomotive',
                    'rail operations', 'positive train control',
                    'freight rail', 'rolling stock'],
        'company': ['railway', 'railroad', 'union pacific', 'csx',
                    'norfolk southern', 'wabtec'],
    },
    'PORTS_SHIPPING': {
        'label': 'Ports / Shipping',
        'signals': ['port authority', 'terminal operations', 'container terminal',
                    'stevedore', 'ocean freight', 'port operations',
                    'cargo handling'],
        'company': ['port of', 'port authority', 'maersk', 'shipping'],
    },
    'MARITIME': {
        'label': 'Maritime',
        'signals': ['maritime', 'vessel', 'marine operations', 'offshore',
                    'nautical', 'fleet vessel', 'marine systems'],
        'company': ['maritime', 'marine', 'crowley'],
    },
    'SHIPBUILDING': {
        'label': 'Shipbuilding',
        'signals': ['shipbuilding', 'shipyard', 'naval architecture',
                    'ship construction', 'submarine', 'naval vessel'],
        'company': ['shipbuilding', 'bath iron works', 'electric boat',
                    'huntington ingalls', 'newport news'],
    },
    'AEROSPACE': {
        'label': 'Aerospace',
        'signals': ['aerospace', 'avionics', 'aircraft', 'satellite',
                    'flight systems', 'propulsion', 'as9100', 'space systems'],
        'company': ['aerospace', 'boeing', 'lockheed', 'raytheon',
                    'northrop', 'collins aerospace', 'pratt'],
    },
    'DEFENSE': {
        'label': 'Defense',
        'signals': ['defense', 'defence', 'dod', 'department of defense',
                    'security clearance', 'itar', 'military systems',
                    'warfighter', 'mission systems'],
        'company': ['defense', 'leidos', 'booz allen', 'saic', 'general dynamics',
                    'l3harris', 'baesystems', 'bae systems'],
    },
    'AGRICULTURE': {
        'label': 'Agriculture / AgTech',
        'signals': ['agriculture', 'agtech', 'agronomy', 'crop science',
                    'precision agriculture', 'farm management', 'grain',
                    'seed production', 'irrigation'],
        'company': ['agriculture', 'agco', 'corteva', 'cargill', 'bayer crop',
                    'farm'],
    },
    'FOOD': {
        'label': 'Food Manufacturing',
        'signals': ['food manufacturing', 'food production', 'food processing',
                    'food safety', 'haccp', 'beverage production',
                    'dairy processing', 'cold chain', 'food and beverage'],
        'company': ['foods', 'kroger', 'pepsi', 'nestle', 'general mills',
                    'tyson', 'conagra'],
    },
    'CHEMICALS': {
        'label': 'Chemical Manufacturing',
        'signals': ['chemical manufacturing', 'specialty chemicals',
                    'petrochemical', 'polymer', 'coatings', 'resin',
                    'batch chemical', 'process chemistry'],
        'company': ['chemical', 'dow', 'basf', 'ppg', 'sherwin'],
    },
    'PACKAGING': {
        'label': 'Packaging',
        'signals': ['packaging', 'corrugated', 'flexible packaging',
                    'label printing', 'containerboard', 'folding carton',
                    'packaging line'],
        'company': ['packaging', 'sealed air', 'sonoco', 'ball corporation',
                    'crown holdings'],
    },
    'PAPER_PULP': {
        'label': 'Paper / Pulp',
        'signals': ['pulp and paper', 'paper mill', 'pulp mill', 'tissue mill',
                    'papermaking', 'kraft pulp', 'converting operations'],
        'company': ['paper', 'international paper', 'sappi', 'domtar',
                    'westrock', 'georgia-pacific'],
    },
    'BUILDING_MATERIALS': {
        'label': 'Building Materials',
        'signals': ['building materials', 'cement', 'concrete', 'aggregates',
                    'lumber', 'roofing', 'insulation', 'gypsum', 'masonry'],
        'company': ['building products', 'materials', 'martin marietta',
                    'vulcan materials', 'owens corning'],
    },
    'CONSTRUCTION': {
        'label': 'Construction Technology',
        'signals': ['construction', 'general contractor', 'jobsite',
                    'bim', 'building information modeling', 'preconstruction',
                    'civil infrastructure', 'construction management'],
        'company': ['construction', 'contractors', 'aecom', 'jacobs',
                    'turner construction'],
    },
    'BUILDING_FACILITIES': {
        'label': 'Building / Facilities Technology',
        'signals': ['facilities management', 'building automation',
                    'building management system', 'bms', 'hvac controls',
                    'smart building', 'energy management system',
                    'facility operations', 'cmms'],
        'company': ['facilities', 'johnson controls', 'trane', 'carrier',
                    'jll', 'cbre'],
    },
    'REAL_ESTATE': {
        'label': 'Real Estate',
        'signals': ['real estate', 'property management', 'commercial real estate',
                    'leasing', 'reit', 'multifamily'],
        'company': ['realty', 'properties', 'real estate'],
    },
    'MINERALS': {
        'label': 'Mining / Materials',
        'signals': ['mining', 'mineral processing', 'quarry', 'ore',
                    'metallurgy', 'smelting', 'extraction operations'],
        'company': ['mining', 'minerals', 'freeport', 'newmont'],
    },
    'ENVIRONMENTAL_SERVICES': {
        'label': 'Environmental Services',
        'signals': ['environmental services', 'remediation', 'sustainability reporting',
                    'esg reporting', 'carbon accounting', 'environmental consulting'],
        'company': ['environmental services', 'clean harbors'],
    },
}


#: Phrases in which a signal does **not** mean its industry.
#:
#: Word-boundary matching fixed signals hitting inside other *words*
#: ("ore" in "more"). This fixes the next layer: a signal that is a real word
#: but appears in an unrelated *phrase*. Every entry below was found in the
#: stored pool, not imagined:
#:
#:   "data mining, statistical analysis"    -> not Mining / Materials
#:   "bank partnerships, employee discounts" -> not Financial Services
#:   "Goodwill Industries International"     -> a charity, not Manufacturing
#:
#: `services/industry` blanks these phrases out before testing the signal, so
#: a posting that *only* mentions the signal in a negative context falls
#: through to the next industry — or to UNKNOWN, which §3 prefers over an
#: unsupported label.
NEGATIVE_CONTEXTS = {
    # Observed at Toast: "apply a diverse set of expertise including data
    # mining, statistical analysis and machine learning". The other three are
    # the same idiom and are cheap insurance.
    'mining': ['data mining', 'text mining', 'process mining',
               'bitcoin mining', 'crypto mining'],
    # Observed at Acumentis Group: "employee benefits such as bank
    # partnerships, employee discounts".
    'bank': ['bank partnerships', 'blood bank', 'data bank', 'world bank'],
    # 'ore' needs no negative contexts: word_present already stops it matching
    # inside "more", "core", "before" and "store", which is how 79 postings
    # (Deloitte, TikTok, Yum! Brands) had landed in Mining / Materials.
}

#: Company-name phrases that must not imply their keyword's industry.
NEGATIVE_COMPANY_CONTEXTS = {
    # Observed: "Goodwill Industries International" is a charity.
    'industries': ['goodwill industries'],
}

ALL = {}
ALL.update(CORE)
ALL.update(UNDER_THE_RADAR)

#: Match order: most specific first, in three tiers.
#:
#: "First match wins", so a broad sector listed early swallows the specific one
#: that the user actually cares about. Three concrete cases this ordering
#: fixes: "medical device software" must be MEDICAL_DEVICES not TECHNOLOGY;
#: veterinary diagnostics must be ANIMAL_HEALTH not HEALTHCARE; and
#: "rolling stock telemetry for freight rail" must be RAIL, not LOGISTICS
#: (whose 'freight' signal also matches).
#:
#: Tier 2 — broad sectors that legitimately overlap several specific ones.
_BROAD_LAST = (
    'LOGISTICS', 'SUPPLY_CHAIN', 'TRANSPORTATION', 'MANUFACTURING',
    'INDUSTRIAL_TECHNOLOGY', 'CONSTRUCTION', 'ENERGY', 'REAL_ESTATE',
    'ENVIRONMENTAL_SERVICES',
)
#: Tier 3 — the high-volume sectors a normal tech search already covers.
_GENERIC_LAST = (
    'TECHNOLOGY', 'HEALTHCARE', 'FINANCE', 'RETAIL',
    'GOVERNMENT', 'CONSULTING', 'TELECOMMUNICATIONS',
)
_LATE = set(_BROAD_LAST) | set(_GENERIC_LAST)
MATCH_ORDER = (
    [key for key in UNDER_THE_RADAR if key not in _LATE]
    + [key for key in CORE if key not in _LATE]
    + [key for key in _BROAD_LAST if key in ALL]
    + [key for key in _GENERIC_LAST if key in ALL]
)

LABELS = {key: cfg['label'] for key, cfg in ALL.items()}
SIGNALS = {key: cfg.get('signals', []) for key, cfg in ALL.items()}
COMPANY_KEYWORDS = {key: cfg.get('company', []) for key, cfg in ALL.items()}

CORE_KEYS = list(CORE)
UNDER_THE_RADAR_KEYS = list(UNDER_THE_RADAR)


def label_for(industry):
    return LABELS.get(industry, industry)


def is_under_the_radar(industry):
    """Outside the default high-volume tech sectors.

    This is *not* a claim about competition — §6 is explicit that competition
    must never be asserted without evidence.
    """
    return industry in UNDER_THE_RADAR


def keys():
    return list(MATCH_ORDER)
