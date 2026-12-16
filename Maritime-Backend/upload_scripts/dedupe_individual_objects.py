'''
Delete duplicate Individual Finds (IndividualObjects, "Findspot" on the map).

Two records are duplicates when every field is the same - site, accession number,
museum, object type, form, variant, dates, references, ... and their materials
and periods. Only the id and the created/updated times may differ, as when the
same file was imported twice. Of each group the oldest record (lowest id) is
kept and the others are deleted. Nothing else points to IndividualObjects, so
deleting a copy loses no links.

By default it only PREVIEWS. Pass --delete to actually delete (asks for confirmation).

Usage:
    python dedupe_individual_objects.py
    python dedupe_individual_objects.py --verbose
    python dedupe_individual_objects.py --delete
'''

import os
import sys
import argparse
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


def record_key(obj, fields, m2m_fields):
    """Everything that makes a record what it is, in a comparable form."""
    values = tuple(getattr(obj, f.attname) for f in fields)
    links = tuple(tuple(sorted(o.pk for o in getattr(obj, f.name).all())) for f in m2m_fields)
    return values + links


def find_duplicates():
    """[(kept record, [copies])] for every group of identical records."""
    model = IndividualObjects
    fields = [f for f in model._meta.concrete_fields if f.name not in IGNORED]
    m2m_fields = list(model._meta.many_to_many)

    groups = defaultdict(list)
    queryset = (model.objects.order_by('pk')
                .select_related('site', 'accession_number')
                .prefetch_related(*[f.name for f in m2m_fields]))
    for obj in queryset:
        groups[record_key(obj, fields, m2m_fields)].append(obj)
    return [(objs[0], objs[1:]) for objs in groups.values() if len(objs) > 1]


def describe(obj):
    site = obj.site.name if obj.site else '-'
    accession = str(obj.accession_number) if obj.accession_number else '-'
    return f'#{obj.pk} {site} / {accession} (created {obj.created_at:%Y-%m-%d %H:%M})'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Delete duplicate Individual Finds')
    parser.add_argument('--delete', action='store_true', help='Actually delete (default is preview only)')
    parser.add_argument('--verbose', action='store_true', help='List every group, not only the first 20')
    args = parser.parse_args()

    total = IndividualObjects.objects.count()
    duplicates = find_duplicates()
    copies = [copy for _, group in duplicates for copy in group]

    print(f'Individual Finds            : {total}')
    print(f'Groups with duplicates      : {len(duplicates)}')
    print(f'Copies to delete            : {len(copies)}')
    print(f'Left after deleting         : {total - len(copies)}')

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
        print('\nKept  <-  copies deleted:')
        for kept, group in shown:
            print(f'  {describe(kept)}')
            for copy in group:
                print(f'      x {describe(copy)}')
        if len(shown) < len(duplicates):
            print(f'  ... and {len(duplicates) - len(shown)} more groups (--verbose lists all)')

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
