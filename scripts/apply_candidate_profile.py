"""Replace the stored candidate profile with the facts in ``config/settings.py``.

The profile is owned by the Profile page (AGENTS.md #8): startup seeding only
fills empty tables, so restating the profile in config changes nothing that
is already stored. This script is the explicit, user-requested way to push a
restated profile into the database. It never runs on its own.

    python scripts/apply_candidate_profile.py           # show what would change
    python scripts/apply_candidate_profile.py --apply   # write it
    python scripts/apply_candidate_profile.py --locations-only [--apply]

What it writes:
  * education, experience and projects — replaced by Config.EDUCATION /
    EXPERIENCE / PROJECTS;
  * skills — Config.PROFILE_SKILLS upserted with their evidence level; any
    stored skill not in that list is deactivated (kept, not deleted);
  * the user profile's target role, graduation date and current location;
  * the preferred / acceptable states of the location preference (every
    other key of that preference is left as it is).

Name, email, links and resume path are never touched. ``--locations-only``
writes nothing but the preferred / acceptable states.
"""

import argparse
import json
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _day(value):
    return date.fromisoformat(value) if value else None


def _apply_profile_tables(changes, Config, db, models):
    (ProfileEducation, ProfileExperience, ProfileProject,
     ProfileSkill, UserProfile) = models

    old = [f'{e.title} @ {e.company}' for e in ProfileExperience.query.all()]
    new = [f"{e['title']} @ {e['company']}" for e in Config.EXPERIENCE]
    changes.append(('experience', old, new))
    ProfileExperience.query.delete()
    for e in Config.EXPERIENCE:
        db.session.add(ProfileExperience(
            title=e['title'], company=e.get('company'), location=e.get('location'),
            start_date=_day(e.get('start_date')), end_date=_day(e.get('end_date')),
            is_current=e.get('is_current', False),
            employment_type=e.get('employment_type'),
            description=e.get('description'),
            skills_used=json.dumps(e.get('skills_used') or []),
        ))

    old = [f'{e.degree} {e.field} @ {e.school} ({e.end_date})'
           for e in ProfileEducation.query.all()]
    new = [f"{e['degree']} {e['field']} @ {e['school']} ({e.get('end_date')})"
           for e in Config.EDUCATION]
    changes.append(('education', old, new))
    ProfileEducation.query.delete()
    for e in Config.EDUCATION:
        db.session.add(ProfileEducation(
            degree=e.get('degree'), field=e.get('field'), school=e.get('school'),
            gpa=e.get('gpa'), end_date=_day(e.get('end_date')),
            is_current=e.get('is_current', False),
        ))

    old = [p.name for p in ProfileProject.query.all()]
    new = [f"{p['name']} ({p['status']})" for p in Config.PROJECTS]
    changes.append(('projects', old, new))
    ProfileProject.query.delete()
    for p in Config.PROJECTS:
        db.session.add(ProfileProject(
            name=p['name'], description=p.get('description'),
            tech_stack=json.dumps(p.get('tech_stack') or []),
            url=p.get('url'), status=p.get('status', 'completed'),
        ))

    evidence = Config.PROFILE_SKILL_EVIDENCE
    wanted = {name.lower(): (name, cat, prof) for name, cat, prof in Config.PROFILE_SKILLS}
    stored = {s.name.lower(): s for s in ProfileSkill.query.all()}
    deactivated = sorted(s.name for k, s in stored.items()
                         if k not in wanted and s.is_active)
    changes.append(('skills deactivated', deactivated, []))
    changes.append(('skills added', [],
                    sorted(n for k, (n, _, _) in wanted.items() if k not in stored)))
    for key, row in stored.items():
        if key not in wanted:
            row.is_active = False
    for key, (name, cat, prof) in wanted.items():
        row = stored.get(key) or ProfileSkill(name=name)
        row.name, row.category, row.proficiency = name, cat, prof
        row.evidence = evidence.get(name, 'stated')
        row.is_active = True
        db.session.add(row)

    profile = UserProfile.query.first() or UserProfile(name=Config.DEFAULT_NAME)
    before = (profile.target_role, profile.grad_date, profile.current_location)
    profile.target_role = Config.DEFAULT_TARGET_ROLE
    profile.grad_date = Config.grad_date()
    profile.current_location = Config.CANDIDATE_LOCATION
    db.session.add(profile)
    changes.append(('profile', [str(v) for v in before],
                    [profile.target_role, str(profile.grad_date),
                     profile.current_location]))


def _apply_location_states(changes, Config, db, Preference):
    pref = Preference.query.filter_by(key='location_preferences').first()
    value = (pref.parsed if pref and isinstance(pref.parsed, dict) else {})
    changes.append(('location states',
                    [f"preferred={value.get('preferred_states')}",
                     f"acceptable={value.get('acceptable_states')}"],
                    [f'preferred={Config.PREFERRED_STATES}',
                     f'acceptable={Config.ACCEPTABLE_STATES}']))
    value.update(preferred_states=list(Config.PREFERRED_STATES),
                 acceptable_states=list(Config.ACCEPTABLE_STATES))
    if not pref:
        pref = Preference(key='location_preferences')
        db.session.add(pref)
    pref.value = json.dumps(value)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--apply', action='store_true', help='write the changes')
    parser.add_argument('--locations-only', action='store_true',
                        help='only update the preferred / acceptable states')
    args = parser.parse_args(argv)

    from backend.app import app
    from backend.models import (
        Preference, ProfileEducation, ProfileExperience, ProfileProject,
        ProfileSkill, UserProfile, db,
    )
    from config.settings import Config

    with app.app_context():
        changes = []
        if not args.locations_only:
            _apply_profile_tables(changes, Config, db, (
                ProfileEducation, ProfileExperience, ProfileProject,
                ProfileSkill, UserProfile))
        _apply_location_states(changes, Config, db, Preference)

        for label, old, new in changes:
            print(f'\n[{label}]')
            for item in old:
                print(f'  - {item}')
            for item in new:
                print(f'  + {item}')

        if args.apply:
            db.session.commit()
            print('\nApplied. Run `python scripts/rescore_all.py` to rescore stored jobs.')
        else:
            db.session.rollback()
            print('\nDry run — nothing written. Re-run with --apply.')


if __name__ == '__main__':
    main()
