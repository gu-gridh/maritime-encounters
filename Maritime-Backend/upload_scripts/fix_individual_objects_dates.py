'''
Fix the dates and "nan" values of Individual Finds (IndividualObjects, "Findspot").

The finds were imported with BC years as positive numbers ("2150" for 2150 BC),
which the map reads as AD, so they drop out as soon as the time slider is
narrowed. The database stores BC as negative years, as the periods do.

For each find, start_date and end_date are:
- made negative when the date is positive and the find is BC: its period has BC
  dates and the corrected year lies near that period (within MARGIN years), or,
  without a usable period, its original dating text says "BC";
- written as whole numbers ("1000.0" -> "1000");
- emptied when they are "nan" (an empty spreadsheet cell, imported as text).
Accession number "nan" is unlinked from the find (the "nan" accession row itself
is kept, other tables may use it).

Dates the script cannot decide on (no BC period and no "BC" in the dating text,
text that is not a year, a year far outside its period) are only listed.

By default it only PREVIEWS. Pass --apply to save the changes (asks for confirmation).

Usage:
    python fix_individual_objects_dates.py
    python fix_individual_objects_dates.py --verbose
    python fix_individual_objects_dates.py --apply
'''

import os
import re
import sys
import argparse
from collections import Counter

import django
from django.db import transaction

# Add the parent directory to the system path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Set up Django environment
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'maritime.settings')
django.setup()

from apps.resources.models import IndividualObjects

DATE_FIELDS = ['start_date', 'end_date']
# How far (in years) a corrected date may lie outside the find's period range.
MARGIN = 500
NAN = {'nan', 'none', 'null'}


def as_year(text):
    """'2150', '2150.0', '-2150' -> int; anything else -> None."""
    if re.fullmatch(r'-?\d+(\.0+)?', text):
        return int(text.split('.')[0])
    return None


def period_range(obj):
    """(earliest, latest) year of the find's periods that have real dates, or None.
    Periods dated '0 to 0' are placeholders and are left out."""
    years = []
    for p in obj.period.all():
        if p.start_date is None or p.end_date is None or (p.start_date == 0 and p.end_date == 0):
            continue
        years += [p.start_date, p.end_date]
    return (min(years), max(years)) if years else None


def era_from_text(obj):
    """'BC' or 'AD' when the original dating text says so, else None."""
    text = f' {obj.dating_original or ""} {obj.period_original or ""} '.upper()
    has_bc = re.search(r'\bB\.?C\.?E?\b|\bCAL\.? ?BC\b', text) is not None
    has_ad = re.search(r'\bA\.?D\.?\b|\bC\.?E\.?\b', text) is not None
    if has_bc and not has_ad:
        return 'BC'
    if has_ad and not has_bc:
        return 'AD'
    return None


def fixed_date(obj, raw, prange, era):
    """(new value, reason) for one date, or (raw, None) to leave it, or
    (raw, 'unclear: ...') when it needs checking by hand."""
    if raw is None:
        return raw, None
    text = raw.strip()
    if text == '' or text.lower() in NAN:
        return None, 'nan -> empty'
    year = as_year(text)
    if year is None:
        return raw, f'unclear: not a year ({raw!r})'

    reason = 'decimal -> whole number' if text != str(year) else None
    if year > 0:
        if prange and prange[0] < 0:
            low, high = prange
            if low - MARGIN <= -year <= high + MARGIN:
                return str(-year), 'BC (from period)'
            if low - MARGIN <= year <= high + MARGIN:
                return str(year), reason  # fits the period as it is
            return raw, f'unclear: {year} is far from its period ({low} to {high})'
        if prange and prange[0] >= 0:
            return str(year), reason  # AD period
        if era == 'BC':
            return str(-year), 'BC (from dating text)'
        if era == 'AD':
            return str(year), reason
        return raw, f'unclear: {year}, no BC/AD period or dating text'
    return str(year), reason


def plan():
    """[(find, {field: (old, new, reason)}), ...] and [(find, field, old, problem)]."""
    changes, unclear = [], []
    queryset = (IndividualObjects.objects.order_by('pk')
                .select_related('site', 'accession_number')
                .prefetch_related('period'))
    for obj in queryset:
        prange = period_range(obj)
        era = era_from_text(obj)
        fields = {}
        for name in DATE_FIELDS:
            old = getattr(obj, name)
            new, reason = fixed_date(obj, old, prange, era)
            if reason and reason.startswith('unclear'):
                unclear.append((obj, name, old, reason))
            elif new != old:
                fields[name] = (old, new, reason)
        if obj.accession_number and str(obj.accession_number).strip().lower() in NAN:
            fields['accession_number'] = (str(obj.accession_number), None, 'nan -> no accession number')
        if fields:
            changes.append((obj, fields))
    return changes, unclear


def describe(obj):
    site = obj.site.name if obj.site else '-'
    accession = str(obj.accession_number) if obj.accession_number else '-'
    return f'#{obj.pk} {site} / {accession}'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Fix BC dates and "nan" values of Individual Finds')
    parser.add_argument('--apply', action='store_true', help='Save the changes (default is preview only)')
    parser.add_argument('--verbose', action='store_true', help='List every change, not only the first 30')
    args = parser.parse_args()

    changes, unclear = plan()
    reasons = Counter(reason for _, fields in changes for _, _, reason in fields.values())

    print(f'Individual Finds            : {IndividualObjects.objects.count()}')
    print(f'Finds to change             : {len(changes)}')
    for reason, count in reasons.most_common():
        print(f'  {reason:<30}: {count}')
    print(f'Dates to check by hand      : {len(unclear)}  (not changed)')

    shown = changes if args.verbose else changes[:30]
    if shown:
        print('\nChanges:')
        for obj, fields in shown:
            parts = ', '.join(f'{name} {old!r} -> {new!r}' for name, (old, new, _) in fields.items())
            print(f'  {describe(obj)}: {parts}')
        if len(shown) < len(changes):
            print(f'  ... and {len(changes) - len(shown)} more (--verbose lists all)')

    if unclear:
        print('\nTo check by hand (not changed):')
        for obj, name, old, problem in (unclear if args.verbose else unclear[:30]):
            print(f'  {describe(obj)}: {name} - {problem}')
        if not args.verbose and len(unclear) > 30:
            print(f'  ... and {len(unclear) - 30} more (--verbose lists all)')

    # Finds whose start would come after their end: possibly swapped in the source.
    after = []
    for obj, fields in changes:
        start = fields.get('start_date', (None, obj.start_date, None))[1]
        end = fields.get('end_date', (None, obj.end_date, None))[1]
        s, e = as_year(start or ''), as_year(end or '')
        if s is not None and e is not None and s > e:
            after.append((obj, start, end))
    if after:
        print(f'\nNote: {len(after)} finds would start after they end (start > end), e.g.:')
        for obj, start, end in after[:10]:
            print(f'  {describe(obj)}: {start} to {end}')

    if not changes:
        print('\nNothing to change.')
        sys.exit(0)

    if not args.apply:
        print('\nPREVIEW only - nothing saved. Run again with --apply to save the changes.')
        sys.exit(0)

    answer = input(f'\nChange {len(changes)} Individual Finds? Type "yes" to continue: ')
    if answer.strip().lower() != 'yes':
        print('Cancelled, nothing changed.')
        sys.exit(0)

    with transaction.atomic():
        for obj, fields in changes:
            for name, (_, new, _) in fields.items():
                setattr(obj, name, new)
            obj.save(update_fields=list(fields))
    print(f'Changed {len(changes)} finds.')
