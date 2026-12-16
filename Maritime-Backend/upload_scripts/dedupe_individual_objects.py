'''
Delete duplicate Individual Finds (IndividualObjects, "Findspot" on the map).

Records with the same site and accession number are copies of one find when
they never disagree: every field is either the same or empty in some of them -
as when the finds were imported a second time with end dates added. One
accession number can cover several objects (a cauldron's ring handle and its
sheet metal), so within it records are paired up with the ones they agree with.
Of each set of copies the most complete record is kept (the lowest id if several
are equally complete) and the others are deleted. A record that would fit with
more than one object is only listed, for checking by hand. Numbers written as
decimals ('1000.0') count as the same as whole numbers ('1000').
Finds without an accession number are only treated as copies when every field
is the same.

Linked values (accession number, form, material, ...) are compared by their
text, not their id: an import that ran twice may have created a second lookup
row with the same text. Nothing else points to IndividualObjects, so deleting a
copy loses no links.

By default it only PREVIEWS. Pass --delete to actually delete (asks for confirmation).

Usage:
    python dedupe_individual_objects.py
    python dedupe_individual_objects.py --verbose
    python dedupe_individual_objects.py --delete
    python dedupe_individual_objects.py --explain   # what differs between near-duplicates
'''

import os
import sys
import argparse
import re
from collections import defaultdict

import django
from django.db import transaction

# Add the parent directory to the system path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Set up Django environment
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'maritime.settings')
django.setup()

from apps.resources.models import IndividualObjects

# Fields that differ between copies of the same record.
IGNORED = {'id', 'created_at', 'updated_at'}


def field_value(obj, field):
    """A field's value for comparing: a link by its text, other fields as stored.
    Text is stripped, so trailing spaces do not make two records differ."""
    if field.many_to_many:
        return tuple(sorted(str(o).strip() for o in getattr(obj, field.name).all()))
    if field.many_to_one or field.one_to_one:
        related = getattr(obj, field.name)
        if related is None:
            return None
        return related.pk if field.name == 'site' else str(related).strip()
    value = getattr(obj, field.attname)
    if isinstance(value, str):
        value = value.strip()
        if re.fullmatch(r'-?\d+\.0+', value):  # '1000.0' is '1000'
            value = value.split('.')[0]
    return value


def record_key(obj, fields, m2m_fields):
    """Everything that makes a record what it is, in a comparable form."""
    return tuple(field_value(obj, f) for f in fields + m2m_fields)


def _fields():
    model = IndividualObjects
    fields = [f for f in model._meta.concrete_fields if f.name not in IGNORED]
    return fields, list(model._meta.many_to_many)


def _all_records(fields, m2m_fields):
    fk_names = [f.name for f in fields if f.many_to_one or f.one_to_one]
    return (IndividualObjects.objects.order_by('pk')
            .select_related(*fk_names)
            .prefetch_related(*[f.name for f in m2m_fields]))


def _is_empty(value):
    return value is None or value == '' or value == ()


def _filled(obj, fields):
    """How many of the fields have a value: the most complete copy is kept."""
    return sum(not _is_empty(field_value(obj, f)) for f in fields)


def _disagreeing(objs, fields):
    """Fields on which the records hold different values (empty ones aside)."""
    return [f for f in fields
            if len({repr(v) for v in (field_value(o, f) for o in objs) if not _is_empty(v)}) > 1]


def _agrees(obj, others, fields):
    """Whether obj holds no value that differs from one of the others'."""
    return not _disagreeing([obj] + others, fields)


def find_duplicates():
    """([(kept record, [copies])], [groups to check by hand]).

    Within each site and accession number, records are sorted into objects:
    each record joins the object whose records it agrees with. A record that
    agrees with more than one object is ambiguous, and its group is left for
    checking by hand."""
    fields, m2m_fields = _fields()
    every = fields + m2m_fields
    groups = defaultdict(list)
    for obj in _all_records(fields, m2m_fields):
        accession = str(obj.accession_number).strip() if obj.accession_number else None
        # Without an accession number only exact copies are grouped.
        key = (obj.site_id, accession) if accession else ('exact', record_key(obj, fields, m2m_fields))
        groups[key].append(obj)

    duplicates, unclear = [], []
    for objs in groups.values():
        if len(objs) < 2:
            continue
        objects = []  # lists of records that are copies of one object
        ambiguous = False
        for obj in objs:
            fits = [o for o in objects if _agrees(obj, o, every)]
            if len(fits) > 1:
                ambiguous = True
                break
            if fits:
                fits[0].append(obj)
            else:
                objects.append([obj])
        if ambiguous:
            unclear.append(objs)
            continue
        for copies in objects:
            if len(copies) > 1:
                kept = max(copies, key=lambda o: (_filled(o, every), -o.pk))
                duplicates.append((kept, [o for o in copies if o is not kept]))
    return duplicates, unclear


def explain(limit):
    """Records that share a site and accession number but are not exact
    duplicates: print which fields differ, and how often each field does."""
    fields, m2m_fields = _fields()
    groups = defaultdict(list)
    for obj in _all_records(fields, m2m_fields):
        accession = str(obj.accession_number).strip() if obj.accession_number else None
        groups[(obj.site_id, accession)].append(obj)

    differing = defaultdict(int)
    shown = 0
    near = 0
    for objs in groups.values():
        if len(objs) < 2:
            continue
        diffs = [f for f in fields + m2m_fields
                 if len({repr(field_value(o, f)) for o in objs}) > 1]
        if not diffs:
            continue
        near += 1
        for f in diffs:
            differing[f.name] += 1
        if shown < limit:
            shown += 1
            print(f'\n{describe(objs[0])}  and {len(objs) - 1} more with the same site and accession number:')
            for f in diffs:
                print(f'   {f.name}:')
                for o in objs:
                    print(f'      #{o.pk}: {field_value(o, f)!r}')

    print(f'\nSame site and accession number but not identical: {near} groups')
    if differing:
        print('Fields that differ (number of groups):')
        for name, count in sorted(differing.items(), key=lambda x: -x[1]):
            print(f'  {name}: {count}')


def describe(obj):
    site = obj.site.name if obj.site else '-'
    accession = str(obj.accession_number) if obj.accession_number else '-'
    return f'#{obj.pk} {site} / {accession} (created {obj.created_at:%Y-%m-%d %H:%M})'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Delete duplicate Individual Finds')
    parser.add_argument('--delete', action='store_true', help='Actually delete (default is preview only)')
    parser.add_argument('--verbose', action='store_true', help='List every group, not only the first 20')
    parser.add_argument('--explain', action='store_true',
                        help='Show what differs between finds with the same site and accession number')
    args = parser.parse_args()

    if args.explain:
        explain(limit=1000 if args.verbose else 10)
        sys.exit(0)

    total = IndividualObjects.objects.count()
    duplicates, conflicts = find_duplicates()
    copies = [copy for _, group in duplicates for copy in group]

    print(f'Individual Finds            : {total}')
    print(f'Groups with duplicates      : {len(duplicates)}')
    print(f'Copies to delete            : {len(copies)}')
    print(f'Left after deleting         : {total - len(copies)}')
    print(f'Groups to check by hand     : {len(conflicts)}  (a record fits more than one object; not touched)')

    # When the copies were made: one or two dates point to a repeated import.
    by_day = defaultdict(int)
    for copy in copies:
        by_day[copy.created_at.strftime('%Y-%m-%d')] += 1
    if by_day:
        print('\nCopies by creation date:')
        for day, count in sorted(by_day.items()):
            print(f'  {day}: {count}')

    shown = duplicates if args.verbose else duplicates[:20]
    if shown:
        print('\nKept (most complete)  <-  copies deleted:')
        for kept, group in shown:
            print(f'  {describe(kept)}')
            for copy in group:
                print(f'      x {describe(copy)}')
        if len(shown) < len(duplicates):
            print(f'  ... and {len(duplicates) - len(shown)} more groups (--verbose lists all)')

    if conflicts:
        fields, m2m_fields = _fields()
        print('\nTo check by hand (not deleted):')
        for objs in conflicts:
            print(f'  {describe(objs[0])} and {len(objs) - 1} more:')
            for f in _disagreeing(objs, fields + m2m_fields):
                values = ', '.join(f'#{o.pk}: {field_value(o, f)!r}' for o in objs)
                print(f'      {f.name}: {values}')

    if not copies:
        print('\nNo duplicates found.')
        sys.exit(0)

    if not args.delete:
        print('\nPREVIEW only - nothing deleted. Run again with --delete to delete the copies.')
        sys.exit(0)

    answer = input(f'\nDelete {len(copies)} duplicate Individual Finds? Type "yes" to continue: ')
    if answer.strip().lower() != 'yes':
        print('Cancelled, nothing deleted.')
        sys.exit(0)

    with transaction.atomic():
        deleted, _ = IndividualObjects.objects.filter(pk__in=[c.pk for c in copies]).delete()
    print(f'Deleted {deleted} rows (including their material and period links).')
