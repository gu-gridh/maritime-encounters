'''
Fix the mining sites whose longitude was entered without its minus sign.

In Bronze_Age_Mining_Sites_240826.xlsx seven sites in Badajoz, Huelva and Cordoba
(western Spain, so west of Greenwich) have a positive longitude, which puts them in
the sea off North Africa. This flips the sign and fills in the ADM levels again.

Only sites tagged "Mining site", named below, and still positive are touched, so
it is safe to run more than once. The spreadsheet itself still has the error:
re-running import_mining_sites.py on it brings the bad values back.

By default it only PREVIEWS. Pass --apply to write.

Usage:
    python fix_mining_site_longitudes.py
    python fix_mining_site_longitudes.py --apply
'''

import os
import sys
import argparse
import django
from django.contrib.gis.geos import Point
from django.db import transaction

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'maritime.settings')
django.setup()

from apps.resources.models import Site
from import_metal_isotops import get_adm_from_point

SITE_NAMES = ['Las Minillas', 'Reventon', 'Chinflon', 'Cerro Muriano', 'San Rafael', 'Cala', 'La Sultana']


def main(apply):
    sites = Site.objects.filter(site_type__text='Mining site', name__in=SITE_NAMES,
                                coordinates__isnull=False).distinct()
    fixed = 0
    with transaction.atomic():
        for site in sites:
            lon, lat = site.coordinates.x, site.coordinates.y
            if lon <= 0:
                print(f"{site.id} {site.name}: already west ({lon}), skipping")
                continue
            point = Point(-lon, lat, srid=4326)
            adm0, adm1, adm2, adm3, adm4, province, parish = get_adm_from_point(point)
            print(f"{site.id} {site.name}: ({lon}, {lat}) -> ({-lon}, {lat})  country: {adm0}, ADM1: {adm1}")
            site.coordinates = point
            site.ADM0, site.ADM1, site.ADM2, site.ADM3, site.ADM4 = adm0, adm1, adm2, adm3, adm4
            site.Province, site.Parish = province, parish
            site.save()
            fixed += 1
        if not apply:
            transaction.set_rollback(True)
    print(f"\n{fixed} site(s) {'fixed' if apply else 'would be fixed (preview, nothing written)'}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Flip the sign of wrongly positive longitudes of Spanish mining sites')
    parser.add_argument('--apply', action='store_true', help='Write the changes (default: preview only)')
    main(parser.parse_args().apply)
