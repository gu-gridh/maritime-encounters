'''
List sites whose coordinates are not valid latitude/longitude.

A latitude outside -90..90 or a longitude outside -180..180 is usually a grid
coordinate (metres, e.g. Irish Grid) stored as degrees. The map leaves such
sites out, since a single one stops the marker clusters from drawing. This only
reads: it changes nothing.

For each site it shows the stored point, the site types and how many records of
each kind belong to it, and - where finds are attached - their original
coordinates and coordinate system, which help to correct the point.

Usage:
    python list_bad_site_coordinates.py
'''

import os
import sys

import django

# Add the parent directory to the system path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Set up Django environment
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'maritime.settings')
django.setup()

from apps.resources.models import Site


def records(site):
    """Number of records of each kind that belong to the site."""
    counts = {}
    for rel in Site._meta.related_objects:
        if rel.one_to_many and rel.field.name == 'site':
            n = getattr(site, rel.get_accessor_name()).count()
            if n:
                counts[rel.related_model.__name__] = n
    return counts


def original_coordinates(site):
    """Distinct (orig_coords, orig_crs) of the finds attached to the site."""
    found = set()
    for rel in Site._meta.related_objects:
        model = rel.related_model
        names = {f.name for f in model._meta.get_fields()}
        if rel.one_to_many and rel.field.name == 'site' and 'orig_coords' in names:
            crs = 'orig_crs' if 'orig_crs' in names else ('coord_system' if 'coord_system' in names else None)
            for row in getattr(site, rel.get_accessor_name()).values_list('orig_coords', *( [crs] if crs else [])):
                found.add(tuple(str(v) for v in row))
    return sorted(found)


if __name__ == '__main__':
    bad, empty = [], []
    for site in Site.objects.filter(coordinates__isnull=False).prefetch_related('site_type').order_by('pk'):
        point = site.coordinates
        if point.empty:
            empty.append(site)  # a point with no x/y: not on the map
        elif abs(point.y) > 90 or abs(point.x) > 180:
            bad.append(site)

    print(f'Sites with coordinates : {Site.objects.filter(coordinates__isnull=False).count()}')
    print(f'Out of range           : {len(bad)}')
    print(f'Empty point            : {len(empty)}  (not on the map; listed at the end)')
    for site in bad:
        types = ', '.join(t.text for t in site.site_type.all()) or '-'
        print(f'\n#{site.pk} {site.name}  (stored point: lat {site.coordinates.y}, lon {site.coordinates.x})')
        print(f'   site types : {types}')
        print(f'   records    : {records(site) or "-"}')
        for coords in original_coordinates(site):
            print(f'   original   : {" / ".join(coords)}')

    if empty:
        print('\nSites with an empty point:')
        for site in empty:
            print(f'   #{site.pk} {site.name}  records: {records(site) or "-"}')
