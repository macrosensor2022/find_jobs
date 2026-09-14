"""Location groups (V2 §7).

V2's location strategy is to look past the six metros every tech job seeker
searches (Boston, NYC, SF, Seattle, Austin, LA) and into smaller markets where
an early-career posting gets far less attention.

The pre-V2 configuration was a flat ``TARGET_LOCATIONS`` list of states and
metros, plus ``EXCLUDED_STATES = ['CA', 'WA', 'OR']`` — a blanket exclusion of
three states applied to every search. This module replaces that with grouped,
per-state city lists so discovery can iterate them (§20) and the user can
multi-select them (§26).

Notes
-----
* Groups are **additive**, not restrictive. §7 is explicit: "Do not restrict
  results to these cities." ``NATIONWIDE`` covers everything else, and remote
  is handled separately by the remote preference.
* ``EXCLUDED_STATES`` is now empty by default. Excluding CA/WA/OR outright
  removed a large share of AI/ML and software postings — exactly the families
  V2 adds. It stays configurable for users who want it.
* City names are matched against the posting's location text by
  ``scrapers/location_utils.py``; nothing here asserts that an employer exists
  in a city.
"""

# ---------------------------------------------------------------------------
# Small / overlooked markets — the §7 target list
# ---------------------------------------------------------------------------
LOCATION_GROUPS = {
    'MAINE': {
        'label': 'Maine',
        'state': 'ME',
        'cities': ['Portland', 'Westbrook', 'Bangor', 'Augusta', 'Lewiston',
                   'South Portland', 'Scarborough'],
    },
    'NEW_HAMPSHIRE': {
        'label': 'New Hampshire',
        'state': 'NH',
        'cities': ['Manchester', 'Nashua', 'Concord', 'Portsmouth'],
    },
    'VERMONT': {
        'label': 'Vermont',
        'state': 'VT',
        'cities': ['Burlington', 'South Burlington', 'Montpelier'],
    },
    'WISCONSIN': {
        'label': 'Wisconsin',
        'state': 'WI',
        'cities': ['Green Bay', 'Appleton', 'Oshkosh', 'Milwaukee',
                   'Menomonee Falls', 'Madison', 'Waukesha'],
    },
    'IOWA': {
        'label': 'Iowa',
        'state': 'IA',
        'cities': ['Cedar Rapids', 'Des Moines', 'Oskaloosa', 'Davenport',
                   'Iowa City', 'Ames'],
    },
    'OHIO': {
        'label': 'Ohio',
        'state': 'OH',
        'cities': ['Toledo', 'Dayton', 'Akron', 'Cleveland', 'Columbus',
                   'Cincinnati', 'East Liberty', 'Wadsworth', 'Canton'],
    },
    'MICHIGAN': {
        'label': 'Michigan',
        'state': 'MI',
        'cities': ['Grand Rapids', 'Lansing', 'Kalamazoo', 'Detroit',
                   'Ann Arbor', 'Troy', 'Midland'],
    },
    'INDIANA': {
        'label': 'Indiana',
        'state': 'IN',
        'cities': ['Fort Wayne', 'Indianapolis', 'South Bend', 'Evansville',
                   'Columbus'],
    },
    'NEBRASKA': {
        'label': 'Nebraska',
        'state': 'NE',
        'cities': ['Omaha', 'Lincoln', 'Grand Island'],
    },
    'COLORADO': {
        'label': 'Colorado',
        'state': 'CO',
        'cities': ['Colorado Springs', 'Fort Collins', 'Denver', 'Boulder',
                   'Greeley'],
    },
    'ALABAMA': {
        'label': 'Alabama',
        'state': 'AL',
        'cities': ['Huntsville', 'Birmingham', 'Mobile', 'Montgomery'],
    },
    'TENNESSEE': {
        'label': 'Tennessee',
        'state': 'TN',
        'cities': ['Knoxville', 'Chattanooga', 'Nashville', 'Memphis',
                   'Franklin'],
    },
    'NORTH_CAROLINA': {
        'label': 'North Carolina',
        'state': 'NC',
        'cities': ['Raleigh', 'Greensboro', 'Wilmington', 'Charlotte',
                   'Durham', 'Winston-Salem'],
    },
    'OKLAHOMA': {
        'label': 'Oklahoma',
        'state': 'OK',
        'cities': ['Tulsa', 'Oklahoma City', 'Norman'],
    },
    'SOUTH_DAKOTA': {
        'label': 'South Dakota',
        'state': 'SD',
        'cities': ['Sioux Falls', 'Rapid City'],
    },
    'NORTH_DAKOTA': {
        'label': 'North Dakota',
        'state': 'ND',
        'cities': ['Fargo', 'Bismarck', 'Grand Forks'],
    },
    'PENNSYLVANIA': {
        'label': 'Pennsylvania',
        'state': 'PA',
        'cities': ['Pittsburgh', 'Harrisburg', 'Allentown', 'Philadelphia',
                   'Erie', 'Lancaster'],
    },
    'KANSAS': {
        'label': 'Kansas',
        'state': 'KS',
        'cities': ['Wichita', 'Overland Park', 'Topeka'],
    },
    'MISSOURI': {
        'label': 'Missouri',
        'state': 'MO',
        'cities': ['Kansas City', 'St. Louis', 'Springfield', 'Columbia'],
    },
    'MINNESOTA': {
        'label': 'Minnesota',
        'state': 'MN',
        'cities': ['Minneapolis', 'St. Paul', 'Rochester', 'Duluth'],
    },
    'NEW_YORK_UPSTATE': {
        'label': 'Upstate New York',
        'state': 'NY',
        'cities': ['Rochester', 'Buffalo', 'Syracuse', 'Albany', 'Ithaca'],
    },
    'VIRGINIA': {
        'label': 'Virginia',
        'state': 'VA',
        'cities': ['Richmond', 'Arlington', 'Norfolk', 'Roanoke',
                   'Newport News'],
    },
}

# ---------------------------------------------------------------------------
# The established metros. Kept as their own group so the user can include or
# exclude them explicitly rather than having the choice hard-coded.
# ---------------------------------------------------------------------------
MAJOR_METROS = {
    'label': 'Major metros',
    'state': None,
    'cities': ['Boston', 'New York', 'San Francisco', 'Seattle', 'Austin',
               'Los Angeles', 'Chicago', 'Dallas', 'Houston', 'Atlanta',
               'Washington', 'Philadelphia', 'Denver', 'Phoenix',
               'San Diego', 'Hartford', 'Newark', 'Baltimore'],
}

NATIONWIDE = {
    'label': 'Nationwide (US)',
    'state': None,
    'cities': ['United States', 'USA', 'Remote'],
}

ALL_GROUPS = dict(LOCATION_GROUPS)
ALL_GROUPS['MAJOR_METROS'] = MAJOR_METROS
ALL_GROUPS['NATIONWIDE'] = NATIONWIDE

#: Groups enabled for discovery by default: every small market, plus
#: nationwide. Major metros are searched too (see `search_locations`), but the
#: small markets lead because that is the point of §7.
DEFAULT_GROUPS = list(LOCATION_GROUPS) + ['MAJOR_METROS', 'NATIONWIDE']

GROUP_LABELS = {key: cfg['label'] for key, cfg in ALL_GROUPS.items()}


def groups():
    return list(ALL_GROUPS)


def label_for(group):
    return GROUP_LABELS.get(group, group)


def cities_for(group):
    return list(ALL_GROUPS.get(group, {}).get('cities', []))


def state_for(group):
    return ALL_GROUPS.get(group, {}).get('state')


def states(selected=None):
    """Two-letter state codes for the selected groups."""
    out = []
    for group in (selected or DEFAULT_GROUPS):
        code = state_for(group)
        if code and code not in out:
            out.append(code)
    return out


def search_locations(selected=None, include_nationwide=True):
    """Flat "City, ST" strings for the discovery matrix (§20).

    Each city is qualified with its state so a search for "Columbus" does not
    silently mix Columbus OH with Columbus IN — both are in the §7 list.
    """
    out = []
    for group in (selected or DEFAULT_GROUPS):
        if group == 'NATIONWIDE':
            continue
        code = state_for(group)
        for city in cities_for(group):
            value = f'{city}, {code}' if code else city
            if value not in out:
                out.append(value)
    if include_nationwide:
        for value in cities_for('NATIONWIDE'):
            if value not in out:
                out.append(value)
    return out


def match_tokens(selected=None):
    """Every token a posting's location text may be matched against.

    Used by the keyword/location filters, which compare loosely — so bare city
    names, state names and state codes all need to be present.
    """
    out = []
    for group in (selected or DEFAULT_GROUPS):
        cfg = ALL_GROUPS.get(group, {})
        for token in ([cfg.get('label'), cfg.get('state')]
                      + list(cfg.get('cities', []))):
            if token and token not in out:
                out.append(token)
    return out
