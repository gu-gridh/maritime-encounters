'''
Convert site points that were stored in the Norwegian grid instead of degrees.

Some Findspot (IndividualObjects) rows were imported without an EPSG code, and
import_individual.py then stored their grid coordinates (EUREF89 / UTM, metres)
as if they were longitude/latitude. Such sites are out of range (|lat| > 90 or
|lon| > 180): the map leaves them out and they have no country or regions,
since those were looked up from the wrong point.

Most of these points are UTM zone 33N (EPSG:25833), the national grid; a few
are zone 32N (EPSG:25832). The two give points six degrees of longitude apart,
so for each site this script:
  - converts the point from zone 33; if that lands in another country than
    Norway, it tries zone 32 and uses that when it lands in Norway. A point
    just off the coast lies in no country: zone 33 is kept when it is inside a
    rough box around Norway. Anything else is listed and left alone;
  - fills in the country, regions, province and parish that are empty (areas
    without a name are skipped: one ADM3 like that covers Denmark and Norway);
  - repairs a garbled name such as "Ã…sjorda" -> "Åsjorda";
  - records the zone used as the original CRS of the attached finds where it is
    empty (orig_coords already holds the grid values).

By default it only shows what it would do. Run with --apply to save (asks for
"yes"). Sites with an empty point have no coordinates to convert; they are only
counted.

Usage:
    python fix_site_coordinates.py           # preview
    python fix_site_coordinates.py --apply   # save the changes
'''

import os
import sys

import django

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'maritime.settings')
django.setup()

from django.contrib.gis.geos import Point
from django.db import transaction
from django.db.models import Q

from apps.geography.models import ADM0, ADM1, ADM2, ADM3, ADM4, Parish, Province
from apps.resources.models import IndividualObjects, Site

UTM_33 = 25833  # national grid; tried first
UTM_32 = 25832

# Rough box around mainland Norway: (min lon, min lat, max lon, max lat).
NORWAY = (4.0, 57.5, 31.5, 71.5)

AREAS = [('ADM0', ADM0), ('ADM1', ADM1), ('ADM2', ADM2), ('ADM3', ADM3),
         ('ADM4', ADM4), ('Province', Province), ('Parish', Parish)]


def out_of_range(point):
    return point is not None and not point.empty and (abs(point.y) > 90 or abs(point.x) > 180)


def to_wgs84(point, srid):
    """The stored grid point (x = east, y = north) as a WGS84 lon/lat point."""
    grid = Point(point.x, point.y, srid=srid)
    grid.transform(4326)
    return Point(round(grid.x, 6), round(grid.y, 6), srid=4326)


def in_box(point):
    min_lon, min_lat, max_lon, max_lat = NORWAY
    return min_lon <= point.x <= max_lon and min_lat <= point.y <= max_lat


def country(point):
    area = ADM0.objects.filter(geometry__contains=point).first()
    return area.name if area else None


def convert(stored):
    """(srid used, WGS84 point), or (None, zone 33 point) when neither zone fits."""
    point33 = to_wgs84(stored, UTM_33)
    land = country(point33)
    if land == 'Norway' or (land is None and in_box(point33)):
        return UTM_33, point33
    point32 = to_wgs84(stored, UTM_32)
    if country(point32) == 'Norway':
        return UTM_32, point32
    return None, point33


def repaired_name(name):
    """Undo UTF-8 text read as Windows-1252 ("Ã…sjorda" -> "Åsjorda")."""
    if not name or 'Ã' not in name:
        return name
    try:
        return name.encode('cp1252').decode('utf-8')
    except UnicodeError:
        return name


def missing_areas(site, point):
    """Area fields that are empty on the site, with the named area the point lies in."""
    found = {}
    for field, model in AREAS:
        if getattr(site, f'{field}_id') is None:
            area = (model.objects.filter(geometry__contains=point)
                    .exclude(name__isnull=True).exclude(name='').first())
            if area is not None:
                found[field] = area
    return found


def main(apply):
    sites = [s for s in Site.objects.filter(coordinates__isnull=False).order_by('pk')
             if out_of_range(s.coordinates)]
    empty = sum(1 for s in Site.objects.filter(coordinates__isnull=False) if s.coordinates.empty)

    planned, skipped = [], []
    for site in sites:
        srid, point = convert(site.coordinates)
        if srid is None:
            skipped.append((site, point))
        else:
            planned.append((site, srid, point, missing_areas(site, point), repaired_name(site.name)))

    zone32 = sum(1 for p in planned if p[1] == UTM_32)
    no_country = sum(1 for p in planned if 'ADM0' not in p[3] and p[0].ADM0_id is None)
    print(f'Out-of-range sites : {len(sites)}')
    print(f'Will be converted  : {len(planned)}  ({len(planned) - zone32} from zone 33, {zone32} from zone 32)')
    print(f'   of which         : {no_country} on the coast, in no country outline (point kept, areas stay empty)')
    print(f'Left alone         : {len(skipped)}  (land in Norway in neither zone)')
    print(f'Empty points       : {empty}  (nothing to convert; need coordinates from the source data)')

    for site, srid, point, areas, name in planned:
        print(f'\n#{site.pk} {site.name}')
        print(f'   point : ({site.coordinates.y}, {site.coordinates.x}) EPSG:{srid} -> lat {point.y}, lon {point.x}')
        if name != site.name:
            print(f'   name  : {site.name} -> {name}')
        print('   areas : ' + (', '.join(f'{field}={area}' for field, area in areas.items()) or '- (none found)'))

    for site, point in skipped:
        print(f'\nLEFT ALONE #{site.pk} {site.name}: ({site.coordinates.y}, {site.coordinates.x}) '
              f'is in Norway in neither zone (zone 33 gives lat {point.y}, lon {point.x}); check by hand.')

    if not planned:
        return
    if not apply:
        print('\nPreview only: nothing was changed. Run with --apply to save.')
        return
    if input(f'\nConvert {len(planned)} sites? Type "yes" to continue: ').strip().lower() != 'yes':
        print('Cancelled: nothing was changed.')
        return

    with transaction.atomic():
        finds = 0
        for site, srid, point, areas, name in planned:
            site.coordinates = point
            site.name = name
            for field, area in areas.items():
                setattr(site, field, area)
            site.save()
            finds += (IndividualObjects.objects.filter(site=site)
                      .filter(Q(orig_crs__isnull=True) | Q(orig_crs=''))
                      .update(orig_crs=f'EPSG:{srid}'))
    print(f'Done: {len(planned)} sites converted; original CRS recorded on {finds} finds.')


if __name__ == '__main__':
    main(apply='--apply' in sys.argv[1:])
