'''
Undo an import_iberlid.py run by deleting the records created in a time window.

Deletes (in this order): MetalAnalysis (+ their MetalIsotop via cascade), the NewSamples the import
made for them, AccessionNum nothing else points to, and Sites that nothing else points to.

By default it only PREVIEWS. Pass --delete to actually delete (asks for confirmation).

Usage:
    python delete_iberlid_import.py --since "2026-09-29 00:00" --until "2026-09-30 00:00"
    python delete_iberlid_import.py --since "2026-09-29 00:00" --until "2026-09-30 00:00" --delete
Times are UTC.
'''

import os
import sys
import argparse
import django
from datetime import datetime, timezone
from django.db import transaction

# Add the parent directory to the system path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Set up Django environment
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'maritime.settings')
django.setup()

from apps.resources.models import Site, MetalAnalysis, MetalIsotop, AccessionNum, NewSamples


def parse(value):
    return datetime.strptime(value, '%Y-%m-%d %H:%M').replace(tzinfo=timezone.utc)


def unreferenced(queryset, model, ignore):
    """Keep only objects that no other table points to. References from rows that are being
    deleted too are ignored: ignore = {model: [pks]}."""
    keep = []
    for obj in queryset:
        in_use = False
        for rel in model._meta.related_objects:
            related = rel.related_model.objects.filter(**{rel.field.name: obj})
            if rel.related_model in ignore:
                related = related.exclude(pk__in=ignore[rel.related_model])
            if related.exists():
                in_use = True
                break
        if not in_use:
            keep.append(obj.pk)
    return model.objects.filter(pk__in=keep)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Delete records created by an import_iberlid.py run')
    parser.add_argument('--since', required=True, type=parse, help='UTC start, e.g. "2026-09-29 00:00"')
    parser.add_argument('--until', required=True, type=parse, help='UTC end, e.g. "2026-09-30 00:00"')
    parser.add_argument('--delete', action='store_true', help='Actually delete (default is preview only)')
    args = parser.parse_args()

    window = {'created_at__gte': args.since, 'created_at__lt': args.until}
    analyses = MetalAnalysis.objects.filter(**window)
    analysis_ids = list(analyses.values_list('pk', flat=True))
    isotopes = MetalIsotop.objects.filter(metal__in=analysis_ids)
    # The NewSamples the import made for these analyses (it keeps the sample number there)
    samples = unreferenced(NewSamples.objects.filter(pk__in=analyses.values('sample'), **window), NewSamples,
                           {MetalAnalysis: analysis_ids})
    sample_ids = list(samples.values_list('pk', flat=True))
    accessions = unreferenced(AccessionNum.objects.filter(**window), AccessionNum, {MetalAnalysis: analysis_ids})
    sites = unreferenced(Site.objects.filter(**window), Site,
                         {MetalAnalysis: analysis_ids, NewSamples: sample_ids})

    print(f"Window: {args.since} -> {args.until}")
    print(f"MetalAnalysis to delete: {analyses.count()}")
    print(f"MetalIsotop to delete:   {isotopes.count()}")
    print(f"NewSamples to delete:    {len(sample_ids)}")
    print(f"AccessionNum to delete:  {accessions.count()}")
    print(f"Site to delete:          {sites.count()}")
    print("Sample of sites:", list(sites.values_list('name', flat=True)[:10]))

    if not args.delete:
        print("\nPreview only. Re-run with --delete to delete.")
        sys.exit(0)

    if input("\nType 'yes' to delete these records: ").strip().lower() != 'yes':
        print("Aborted.")
        sys.exit(1)

    with transaction.atomic():
        # Analyses must go first so the accessions and sites are no longer referenced
        analyses.delete()
        NewSamples.objects.filter(pk__in=sample_ids).delete()
        # Re-evaluate: the querysets above were built before the analyses were deleted
        accessions.delete()
        sites.delete()
    print("Deleted.")
