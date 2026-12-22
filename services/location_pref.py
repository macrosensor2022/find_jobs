"""Location preference scoring driven by user-editable preferences.

Work authorization is the whole reason this dimension is strict. The user is
on OPT: a posting whose worksite is outside the US is not a harder
application, it is a different immigration system. So "is this in the US?"
has to be answered from the posting's own text, and answered in three states
-- yes, no, and **unknown** -- rather than guessed.

Three rules make that answer trustworthy:

1. **A US signal beats a foreign city name.** `Vancouver, WA` and `Dublin, OH`
   are real US worksites that the old bare city-name list rejected outright at
   5.0 while printing "Located outside the US (vancouver)" on the card. Any
   explicit US marker in the text -- a `, XX` state abbreviation, a spelled
   state, `United States`, `USA`, `US` -- settles it.
2. **Remote does not launder a country.** The previous rule was
   ``if non_us and remote_type != 'remote'``, so `Remote - Spain`,
   `Remote - Colombia` and `Remote in Canada` skipped the check entirely and
   scored 92.0 under the label "Remote (US)". Three of them reached APPLY NOW.
   A remote role in Spain is a role in Spain.
3. **"Remote" alone is not evidence of "Remote (US)".** With no country
   stated we say so in the reason instead of asserting one the posting never
   mentioned.
"""

import logging
import re

from config.settings import Config
from services.text_utils import normalize

logger = logging.getLogger(__name__)

_REMOTE_RE = re.compile(r'\b(remote|work from home|wfh|distributed|anywhere)\b', re.I)
_HYBRID_RE = re.compile(r'\bhybrid\b', re.I)
_ONSITE_RE = re.compile(r'\b(on[\s\-]?site|in[\s\-]?office|in[\s\-]?person)\b', re.I)
_RELOCATION_RE = re.compile(r'\brelocation\s+(assistance|support|package|provided|offered)\b', re.I)

#: USPS abbreviations, matched **case-sensitively and after a separator** so
#: that the lowercase English words `in`, `or`, `me`, `hi`, `ok`, `de`, `la`
#: and `pa` cannot pose as states, and so that India's `IN-Bengaluru` prefix
#: is not read as Indiana.
_US_STATE_ABBREVS = (
    'AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN '
    'MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA '
    'WV WI WY PR'
).split()

#: The trailing lookahead is what keeps India's `IN-Bengaluru` out: a real
#: state abbreviation ends a phrase (`Boston, MA`, `Austin, TX, Chicago, IL`),
#: it does not prefix a hyphenated city.
_US_ABBREV_RE = re.compile(
    r'(?:,|\s|^)\s*(?:' + '|'.join(_US_STATE_ABBREVS) + r')(?=$|[,;)./\s])')

#: Case-sensitive on purpose. `US` is the country in "Remote - US"; `us` is
#: the English pronoun, and a location field is short enough that the
#: uppercase form is the only trustworthy one.
_US_TOKEN_RE = re.compile(r'\b(?:US|U\.S\.?|USA|U\.S\.A\.)\b')

_US_NAME_RE = re.compile(
    r'\b(united states|u\.?s\.?a|usa|alabama|alaska|arizona|arkansas|'
    r'california|colorado|connecticut|delaware|district of columbia|florida|'
    r'hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|'
    r'maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|'
    r'nebraska|nevada|new hampshire|new jersey|new mexico|new york|'
    r'north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|'
    r'rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|'
    r'virginia|washington|west virginia|wisconsin|wyoming|puerto rico)\b',
    re.I,
)

#: Countries and multi-country regions. These name a *jurisdiction*, so they
#: are decisive on their own. Georgia is absent on purpose -- in a job feed it
#: is the US state far more often than the country -- and Mexico carries a
#: lookbehind so that "New Mexico" stays in New Mexico.
_COUNTRY_RE = re.compile(
    r'\b(canada|(?<!new )mexico|united kingdom|u\.k\.|uk|england|scotland|'
    r'wales|northern ireland|ireland|france|germany|spain|portugal|italy|'
    r'netherlands|holland|belgium|luxembourg|switzerland|austria|poland|'
    r'czech republic|czechia|slovakia|slovenia|croatia|serbia|romania|'
    r'bulgaria|greece|sweden|norway|denmark|finland|iceland|estonia|latvia|'
    r'lithuania|ukraine|belarus|turkey|israel|india|pakistan|bangladesh|'
    r'sri lanka|nepal|china|japan|south korea|korea|taiwan|hong kong|macau|'
    r'singapore|malaysia|indonesia|thailand|vietnam|philippines|cambodia|'
    r'australia|new zealand|brazil|argentina|chile|colombia|peru|uruguay|'
    r'paraguay|bolivia|ecuador|venezuela|costa rica|panama|guatemala|'
    r'honduras|nicaragua|el salvador|dominican republic|jamaica|'
    r'south africa|nigeria|kenya|ghana|egypt|morocco|tunisia|ethiopia|'
    r'united arab emirates|u\.a\.e\.|uae|saudi arabia|qatar|kuwait|bahrain|'
    r'oman|jordan|lebanon|russia|kazakhstan|emea|apac|latam|anz)\b',
    re.I,
)

#: Cities that are overwhelmingly the foreign one in a job feed, but that do
#: have a US namesake. They only decide the question when nothing in the text
#: says US and the canonicalizer could not resolve a US state -- which is why
#: rule 1 above exists. Cities whose US namesake is the *larger* one
#: (Birmingham AL, Manchester NH, Cambridge MA, Portland ME, Richmond VA,
#: Waterloo IA) are deliberately absent: the country token covers the foreign
#: case without risking a real US posting.
_FOREIGN_CITY_RE = re.compile(
    r'\b(london|dublin|toronto|vancouver|montreal|ottawa|calgary|edmonton|'
    r'winnipeg|mississauga|bangalore|bengaluru|hyderabad|chennai|mumbai|'
    r'pune|noida|gurgaon|gurugram|kolkata|ahmedabad|new delhi|'
    r'singapore|tokyo|osaka|seoul|shanghai|beijing|shenzhen|taipei|'
    r'sydney|melbourne|brisbane|perth|auckland|wellington|'
    r'bucharest|warsaw|krakow|wroclaw|prague|budapest|sofia|belgrade|zagreb|'
    r'amsterdam|rotterdam|berlin|munich|hamburg|frankfurt|cologne|stuttgart|'
    r'paris|lyon|toulouse|marseille|madrid|barcelona|valencia|lisbon|porto|'
    r'milan|rome|turin|zurich|geneva|vienna|brussels|copenhagen|stockholm|'
    r'gothenburg|oslo|helsinki|tallinn|riga|vilnius|kyiv|kiev|istanbul|'
    r'tel aviv|jerusalem|haifa|dubai|abu dhabi|doha|riyadh|cairo|'
    r'nairobi|lagos|accra|johannesburg|cape town|'
    r'sao paulo|s\xe3o paulo|rio de janeiro|buenos aires|santiago|bogota|'
    r'bogot\xe1|lima|medellin|medell\xedn|guadalajara|monterrey|'
    r'mexico city|manila|jakarta|bangkok|kuala lumpur|ho chi minh|hanoi)\b',
    re.I,
)


def us_signal(location):
    """True when the text names a US state, `United States`, `USA` or `US`."""
    text = location or ''
    return bool(_US_NAME_RE.search(text) or _US_ABBREV_RE.search(text)
                or _US_TOKEN_RE.search(text))


def spelled_us_signal(location):
    """True when the text spells out a US state or the country itself.

    Stricter than :func:`us_signal`: a bare two-letter code does not count.
    Used where another signal already names a second country, so ", NH" in
    "Amsterdam, NH, nl" cannot outvote it.
    """
    text = location or ''
    return bool(_US_NAME_RE.search(text) or _US_TOKEN_RE.search(text))


def non_us_evidence(location, state=None):
    """The token proving this worksite is outside the US, or ``None``.

    A US signal anywhere in the text wins. Postings that list both -- Quora's
    "Remote in USA, Remote in Canada", Epic's "Canada, United Kingdom, United
    States" -- really are open to US applicants, so they are not rejected;
    :func:`score_location` records the other countries as a risk instead.
    """
    text = location or ''
    if not text.strip():
        return None
    if us_signal(text) or (state or '').upper() in _US_STATE_ABBREVS:
        return None
    country = _COUNTRY_RE.search(text)
    if country:
        return country.group(0)
    # Only now may a bare city name decide it: no US marker in the text, and
    # no US state resolved from it by the canonicalizer.
    if (state or '').upper() not in ('', 'REMOTE'):
        return None
    city = _FOREIGN_CITY_RE.search(text)
    return city.group(0) if city else None


def other_countries(location):
    """Countries named alongside a US signal, for an honest risk note."""
    return sorted({m.group(0).title()
                   for m in _COUNTRY_RE.finditer(location or '')})


def detect_remote_type(location, description=''):
    """remote | hybrid | onsite | unknown, based on stated text only."""
    text = f'{location or ""} {normalize(description)[:2000]}'
    if _HYBRID_RE.search(text):
        return 'hybrid'
    if _REMOTE_RE.search(location or ''):
        return 'remote'
    if _REMOTE_RE.search(text) and not _ONSITE_RE.search(text):
        return 'remote'
    if _ONSITE_RE.search(text):
        return 'onsite'
    return 'unknown'


def hub_metro(location):
    """The deprioritised hub metro named in ``location``, or None.

    Location text only: a description mentioning "our Chicago office" says
    nothing about this role's worksite.
    """
    text = (location or '').strip()
    for label, pattern in getattr(Config, 'DEPRIORITIZED_METROS', []) or []:
        if re.search(pattern, text, re.I):
            return label
    return None


def get_preferences(overrides=None):
    """Merge stored preference overrides on top of the config defaults.

    A state named as **both** wanted and excluded is resolved in favour of
    wanting it. `PUT /api/preferences` writes whatever JSON it is handed with
    no validation, and the stored row had ended up listing 27 states in both
    `preferred_states` and `excluded_states` — every state the user had
    actually chosen. Because the exclusion check in :func:`score_location`
    runs before the preferred check, each of those states scored 15.0, which
    is under `LOCATION_BLOCK_MAX`, so 484 postings were hard-blocked out of
    every default view: Massachusetts, New York, Texas, Ohio, Georgia and
    California among them.

    Resolving the contradiction the other way is the destructive reading, and
    it cannot be what someone meant by adding a state to their preferred
    list. Wanting a place is an explicit act; a stale exclusion is not.
    """
    prefs = {
        'preferred_states': list(Config.PREFERRED_STATES),
        'acceptable_states': list(Config.ACCEPTABLE_STATES),
        'allow_remote_us': Config.ALLOW_REMOTE_US,
        'allow_hybrid': Config.ALLOW_HYBRID,
        'allow_relocation': Config.ALLOW_RELOCATION,
        'excluded_states': list(getattr(Config, 'EXCLUDED_STATES', [])),
    }
    if overrides:
        for key, value in overrides.items():
            if key in prefs and value is not None:
                prefs[key] = value

    wanted = {str(s).upper() for s in prefs['preferred_states']}
    wanted |= {str(s).upper() for s in prefs['acceptable_states']}
    contradictory = [s for s in prefs['excluded_states']
                     if str(s).upper() in wanted]
    if contradictory:
        prefs['excluded_states'] = [s for s in prefs['excluded_states']
                                    if str(s).upper() not in wanted]
        logger.warning(
            'Location preferences list %d state(s) as both wanted and '
            'excluded (%s); treating them as wanted. Edit your location '
            'preferences to clear this.',
            len(contradictory), ', '.join(sorted(contradictory)))
    return prefs


def score_location(location, description='', state=None, is_remote=None,
                   preferences=None):
    """Score the location dimension 0-100 with a stated reason."""
    prefs = get_preferences(preferences)
    loc_text = location or ''
    remote_type = detect_remote_type(loc_text, description)
    if is_remote and remote_type == 'unknown':
        remote_type = 'remote'

    reasons, risks = [], []

    if not loc_text.strip() and remote_type == 'unknown':
        return {
            'score': 50.0, 'remote_type': 'unknown', 'state': state,
            'us_eligible': None, 'reasons': [],
            'risks': ['Location not stated in the posting'],
        }

    # Rule 2: remote does not launder a country. A remote role in Spain is a
    # role in Spain, and printing "Remote (US)" on its card was a fabricated
    # claim about the one attribute an OPT candidate cannot work around.
    non_us = non_us_evidence(loc_text, state=state)
    if non_us:
        return {
            'score': 5.0, 'remote_type': remote_type, 'state': state,
            'us_eligible': False, 'reasons': [],
            'risks': ['Worksite is outside the US (%s) - a different '
                      'work-authorization system' % non_us],
        }

    stated_us = us_signal(loc_text)
    foreign_mentions = other_countries(loc_text)
    if stated_us and foreign_mentions:
        risks.append('Also listed outside the US (%s) - confirm the US '
                     'worksite before applying'
                     % ', '.join(foreign_mentions))
    state_u = (state or '').upper()
    if state_u in [s.upper() for s in prefs['excluded_states']]:
        return {
            'score': 15.0, 'remote_type': remote_type, 'state': state_u,
            'us_eligible': True, 'reasons': [],
            'risks': [f'{state_u} is on your excluded-states list'],
        }

    score = None
    if state_u and state_u in [s.upper() for s in prefs['preferred_states']]:
        score = 100.0
        reasons.append(f'{state_u} is a preferred state')
    elif state_u in ('REMOTE',) or remote_type == 'remote':
        if prefs['allow_remote_us']:
            score = 92.0
            reasons.append('Remote (US)' if stated_us else
                           'Remote - no country stated in the posting')
        else:
            score = 40.0
            risks.append('Remote role, but remote is disabled in your preferences')
    elif state_u and state_u in [s.upper() for s in prefs['acceptable_states']]:
        score = 70.0
        reasons.append(f'{state_u} is an acceptable state')
    elif state_u:
        score = 40.0
        risks.append(f'{state_u} is outside your preferred states')
    else:
        score = 50.0
        risks.append('Could not determine the state from the location text')

    # A preferred state or a remote role is never pulled down by a hub name
    # elsewhere in a multi-location string.
    preferred_hit = bool(state_u) and state_u in [s.upper() for s in prefs['preferred_states']]
    hub = None if (preferred_hit or remote_type == 'remote') else hub_metro(loc_text)
    if hub:
        score = min(score, Config.DEPRIORITIZED_METRO_SCORE)
        risks.append(f'{hub} is a saturated hub market - deprioritised unless the role is remote')

    if remote_type == 'hybrid':
        if prefs['allow_hybrid']:
            reasons.append('Hybrid schedule')
        else:
            score = min(score, 45.0)
            risks.append('Hybrid role, but hybrid is disabled in your preferences')

    if prefs['allow_relocation'] and _RELOCATION_RE.search(normalize(description)):
        score = min(100.0, score + 8.0)
        reasons.append('Relocation assistance mentioned')

    return {
        'score': round(score, 1),
        'remote_type': remote_type,
        'state': state_u or None,
        # Tri-state on purpose: True when the posting says US, False when it
        # names somewhere else, None when it simply never said. `None` must
        # not be read as either answer.
        'us_eligible': True if (stated_us or state_u not in ('', 'REMOTE'))
                       else None,
        'reasons': reasons,
        'risks': risks,
    }
