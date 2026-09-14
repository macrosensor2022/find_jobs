"""Repair a `location_preferences` row that excludes states it also wants.

`PUT /api/preferences` writes whatever JSON it is handed, with no validation.
The stored row had ended up naming 27 states in both `preferred_states` and
`excluded_states` — every state the user had actually chosen, including MA,
NY, TX, OH, GA and CA. Because the exclusion check in
`location_pref.score_location` runs before the preferred check, each of those
states scored 15.0, which is under `LOCATION_BLOCK_MAX`, so the job was
flagged `location_blocked` and dropped by `briefing.realistic_filters`.

484 postings were hard-blocked out of every default view that way, 154 of
which pass every other realistic condition. The visible pool was 87 where it
should have been 241.

`location_pref.get_preferences` now resolves the contradiction in favour of
wanting the state, so the behaviour is already correct at read time. This
script fixes the *stored* row as well, because `/api/config/states` returns
it verbatim — otherwise the UI keeps showing 27 excluded states that the
scorer quietly ignores, which is its own kind of dishonesty.

Only entries that are also in `preferred_states` or `acceptable_states` are
removed. A genuine exclusion the user meant is left alone. Nothing else in
the row is touched, and no job record is modified.

    python scripts/repair_location_preferences.py --dry-run
    python scripts/repair_location_preferences.py
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.app import app  # noqa: E402
from backend.models import Preference, db  # noqa: E402

KEY = 'location_preferences'


def repair(payload):
    """Return ``(repaired_dict, removed_list)``. Pure; does not write."""
    wanted = {str(s).upper() for s in payload.get('preferred_states') or []}
    wanted |= {str(s).upper() for s in payload.get('acceptable_states') or []}
    excluded = list(payload.get('excluded_states') or [])
    removed = [s for s in excluded if str(s).upper() in wanted]
    out = dict(payload)
    out['excluded_states'] = [s for s in excluded
                              if str(s).upper() not in wanted]
    return out, removed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()

    with app.app_context():
        row = Preference.query.filter_by(key=KEY).first()
        if row is None:
            print(f'No {KEY} row stored; nothing to repair.')
            return 0

        payload = json.loads(row.value)
        fixed, removed = repair(payload)

        print('stored preferred_states :', payload.get('preferred_states'))
        print('stored acceptable_states:', payload.get('acceptable_states'))
        print('stored excluded_states  :', payload.get('excluded_states'))
        print()
        if not removed:
            print('No contradictory entries. Nothing to do.')
            return 0
        print(f'{len(removed)} state(s) listed as both wanted and excluded:')
        print('   ', ', '.join(sorted(removed)))
        print('excluded_states after repair:', fixed['excluded_states'])

        if args.dry_run:
            print('\n--dry-run: nothing written.')
            return 0

        row.value = json.dumps(fixed)
        db.session.commit()
        print('\nWritten. Rescore so the location_blocked flags are rebuilt:')
        print('    python scripts/rescore_all.py')
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
