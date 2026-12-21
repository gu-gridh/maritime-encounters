'''
Import the Iberlid lead isotope dataset (Spain ore iberlid_WIP_AG_180926.xlsx).

1. Names are cleaned first:
   - iberlid_name_fixes.csv maps spellings the next step cannot catch (e.g. "Banios" -> "Baños").
   - Spellings that differ only in accents, capitals, spaces or hyphens ("Cardena" / "Cardeña")
     are merged, keeping the most complete spelling (with accents, normal capitals).
   - iberlid_coordinate_fixes.csv replaces coordinates known to be wrong: a row applies to the
     rows of that SiteName (and Outcrop, if given) at the sheet's coordinates. Rows still
     without new coordinates are reported, and so are coordinates the sheet gives to
     SHARED_POINT_NAMES or more different SiteNames (placeholders, e.g. a town or a district).
     A site made at a wrong coordinate by an earlier run is moved once its fix is filled in.
2. Rows are grouped into locations: one site per distinct coordinate of a SiteName. When a
   SiteName has several locations, each is named after its Outcrop, with the SiteName after
   it, e.g. "Bunyola (Baleares)"; a location with several outcrops keeps the SiteName.
3. Each location is matched to a site in the database: first one with the same name at the
   same place (a previous run), then a site with the same SiteName within MATCH_RADIUS_KM
   (e.g. the mining sites imported from the mining table). Without a match the location is
   skipped, unless --create-missing is given: then a site tagged "Mining site" is created.
   Rows without coordinates join a site of the same SiteName, if there is one.
4. Every measurement becomes its own MetalAnalysis with its lead isotope ratios. A sample
   number used for several different measurements at one site gets the outcrop (or a
   number) added, so none overwrites another; identical repeated rows are imported once.

Safe to re-run: it finds its own earlier sites and analyses again.
Undo a run with delete_iberlid_import.py.

Usage:
    python import_iberlid.py --files "../../resources/Spain ore iberlid_WIP_AG_180926.xlsx" [--dry-run] [--create-missing]
'''

import os
import re
import sys
import argparse
import unicodedata
from collections import Counter, defaultdict

import django
import pandas as pd
from django.contrib.gis.geos import Point
from django.contrib.gis.measure import D
from django.contrib.gis.db.models.functions import Distance
from django.db.models import Count, Q

# Add the parent directory to the system path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Set up Django environment
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'maritime.settings')
django.setup()

from apps.resources.models import Site, SiteType, MetalAnalysis, MetalIsotop, LeadIsotope, NewSamples, Element
from import_metal_isotops import to_float, get_adm_from_point

HERE = os.path.dirname(os.path.abspath(__file__))
NAME_FIXES = os.path.join(HERE, 'iberlid_name_fixes.csv')
COORDINATE_FIXES = os.path.join(HERE, 'iberlid_coordinate_fixes.csv')

MINING_SITE_TYPE = 'Mining site'

LEAD_ISOTOPE_COLS = ['208Pb/206Pb', '207Pb/206Pb', '206Pb/204Pb', '207Pb/204Pb', '208Pb/204Pb']

# 'Analysed material' sometimes holds object codes (e.g. PA29130) instead of a material: not a metal
CODE_RE = re.compile(r'[A-Za-z]{1,3}\d+')

# A site in the database with the same SiteName closer than this is the same site
MATCH_RADIUS_KM = 5
# A site this script made earlier sits exactly on its location
SAME_PLACE_KM = 0.2
# A coordinate given to this many different SiteNames is a placeholder, not a mine
SHARED_POINT_NAMES = 3


def clean(val):
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    val = str(val).strip()
    return val or None


def make_point(lat, lon):
    """Some rows are shifted in the sheet (text in the coordinate columns), so be tolerant."""
    lat, lon = to_float(lat), to_float(lon)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return Point(lon, lat, srid=4326)


def name_key(name):
    """The name without accents, capitals, spaces or punctuation: 'Nava-Paredón' -> 'navaparedon'."""
    text = unicodedata.normalize('NFD', name).encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9]', '', text.lower())


def preferred_spelling(variants):
    """Of spellings of one name: the one with most accents, then fewest capitals, then most rows."""
    def score(item):
        name, rows = item
        accents = sum(1 for c in name if ord(c) > 127)
        capitals = sum(1 for c in name if c.isupper())
        odd_spaces = len(re.findall(r'\s-|-\s|\s{2,}', name))
        return (-accents, capitals, odd_spaces, -rows, name)
    return sorted(variants.items(), key=score)[0][0]


def tidy_outcrop(name):
    """'MINA DE LOS GALAYOS' -> 'Mina de los Galayos'; other names are kept as written."""
    if name.upper() != name or not any(c.isalpha() for c in name):
        return name
    words = name.title().split(' ')
    small = {'De', 'Del', 'La', 'Las', 'Los', 'Y', 'O', 'El'}
    return ' '.join([words[0]] + [w.lower() if w in small else w for w in words[1:]])


def read_fixes():
    names = {}
    if os.path.exists(NAME_FIXES):
        for row in pd.read_csv(NAME_FIXES, dtype=str).fillna('').itertuples():
            if row.spreadsheet_name.strip() and row.use_name.strip():
                names[row.spreadsheet_name.strip()] = row.use_name.strip()
    coordinates = {}
    if os.path.exists(COORDINATE_FIXES):
        for row in pd.read_csv(COORDINATE_FIXES, dtype=str).fillna('').itertuples():
            sheet = make_point(row.sheet_latitude, row.sheet_longitude)
            key = (name_key(row.site_name), name_key(row.outcrop) or '*', place_of(sheet))
            coordinates[key] = make_point(row.latitude, row.longitude)
    return names, coordinates


def place_of(point):
    return (round(point.y, 4), round(point.x, 4)) if point else None


def prepare(df):
    """Adds columns: site_name (cleaned SiteName), outcrop, point, place and location (the site's name)."""
    name_fixes, coordinate_fixes = read_fixes()
    df = df.copy()
    df['site_name'] = df['SiteName'].map(clean).map(lambda n: name_fixes.get(n, n) if n else n)
    df['outcrop'] = df['Outcrop'].map(clean).map(lambda o: tidy_outcrop(name_fixes.get(o, o)) if o else o)

    # One spelling per name
    spellings = defaultdict(Counter)
    for name in df['site_name'].dropna():
        spellings[name_key(name)][name] += 1
    canonical = {key: preferred_spelling(variants) for key, variants in spellings.items()}
    merged = {n: canonical[key] for key, v in spellings.items() for n in v if n != canonical[key]}
    df['site_name'] = df['site_name'].map(lambda n: canonical[name_key(n)] if n else n)

    # Coordinates, with the known fixes
    df['sheet_point'] = [make_point(r.latitude, r.longitude) for r in df.itertuples()]
    points, still_wrong = [], set()
    for row in df.itertuples():
        point, sheet_place = row.sheet_point, place_of(row.sheet_point)
        name = name_key(row.site_name or '')
        for key in [(name, name_key(row.outcrop or ''), sheet_place), (name, '*', sheet_place)]:
            if key in coordinate_fixes:
                if coordinate_fixes[key] is not None:
                    point = coordinate_fixes[key]
                else:
                    still_wrong.add(f"{row.site_name} / {row.outcrop} at {sheet_place}")
                break
        points.append(point)
    df['point'] = points
    df['place'] = [place_of(p) for p in points]

    # Coordinates still shared by many different sites: placeholders not yet in the fixes file
    names_at = df[df.place.notna()].groupby('place')['site_name'].agg(lambda s: sorted(set(s.dropna())))
    for place, names in names_at.items():
        if len(names) >= SHARED_POINT_NAMES:
            still_wrong.update(f"{n} at {place} (shared by {len(names)} sites)" for n in names
                               if not any(w.startswith(f"{n} /") and w.endswith(f"at {place}") for w in still_wrong))

    # A name for each location: its outcrop when the SiteName has several locations
    located = df[df.place.notna()]
    place_count = located.groupby('site_name')['place'].nunique()
    outcrops_at = located.groupby(['site_name', 'place'])['outcrop'].agg(lambda s: {o for o in s.dropna()})

    def location_name(row):
        if row.place is None or place_count.get(row.site_name, 1) == 1:
            return row.site_name
        outcrops = {o for o in outcrops_at[(row.site_name, row.place)] if name_key(o) != name_key(row.site_name)}
        return f"{outcrops.pop()} ({row.site_name})" if len(outcrops) == 1 else row.site_name

    df['location'] = [location_name(r) if r.site_name else None for r in df.itertuples()]
    return df, merged, sorted(still_wrong)


def mining_first(queryset):
    """Ore samples belong to mines: a site tagged as one before a namesake."""
    return queryset.annotate(
        is_mine=Count('site_type', filter=Q(site_type__text=MINING_SITE_TYPE))).order_by('-is_mine', 'id')


def own_site(location, point, sheet_point):
    """The site a previous run made for this location: same name, on its coordinate. Second value:
    True when it still sits on the sheet's wrong coordinate and has to be moved to `point`."""
    same = Site.objects.filter(name__iexact=location, coordinates__distance_lte=(point, D(km=SAME_PLACE_KM))) \
        .annotate(d=Distance('coordinates', point)).order_by('d').first()
    if same or sheet_point is None or sheet_point.equals_exact(point, 1e-7):
        return same, False
    old = Site.objects.filter(name__iexact=location,
                              coordinates__distance_lte=(sheet_point, D(km=SAME_PLACE_KM))) \
        .annotate(d=Distance('coordinates', sheet_point)).order_by('d').first()
    return old, old is not None


def other_site(location, site_name, point, outcrop, exclude):
    """A site of the same name nearby, e.g. from the mining sites table, that is not `exclude`d."""
    names = Q(name__iexact=site_name)
    if outcrop and location != site_name:
        names |= Q(name__iexact=outcrop)
    near = mining_first(Site.objects.filter(names, coordinates__distance_lte=(point, D(km=MATCH_RADIUS_KM)))
                        .exclude(pk__in=exclude)).first()
    # Same name but no coordinates stored: assume the same site
    return near or Site.objects.filter(name__iexact=site_name, coordinates__isnull=True).exclude(pk__in=exclude).first()


def site_without_point(location, site_name):
    return mining_first(Site.objects.filter(Q(name__iexact=site_name) | Q(name__iexact=location))).first()


def create_mining_site(name, point):
    adm0, adm1, adm2, adm3, adm4, province, parish = get_adm_from_point(point)
    site = Site.objects.create(name=name[:256], coordinates=point, ADM0=adm0, ADM1=adm1, ADM2=adm2,
                               ADM3=adm3, ADM4=adm4, Province=province, Parish=parish)
    site.site_type.add(SiteType.objects.get_or_create(text=MINING_SITE_TYPE)[0])
    return site


def move_site(site, point):
    adm0, adm1, adm2, adm3, adm4, province, parish = get_adm_from_point(point)
    site.coordinates = point
    site.ADM0, site.ADM1, site.ADM2, site.ADM3, site.ADM4 = adm0, adm1, adm2, adm3, adm4
    site.Province, site.Parish = province, parish
    site.save()


def ratios_of(row):
    values = {col: to_float(row.get(col)) for col in LEAD_ISOTOPE_COLS}
    return {k: v for k, v in values.items() if v is not None}


def sample_labels(rows):
    """{row index: label} for one site's rows. A sample number used for different measurements
    gets the outcrop (or a number) added; identical repeated rows get the same label."""
    by_sample = defaultdict(list)
    for index, row in rows:
        by_sample[clean(row.get('Sample')) or 'unnumbered'].append((index, row))
    labels = {}
    for sample, items in by_sample.items():
        distinct = {}
        for index, row in items:
            distinct.setdefault(tuple(sorted(ratios_of(row).items())), []).append(index)
        if len(distinct) == 1:
            for index, _ in items:
                labels[index] = sample
            continue
        groups = [distinct[k] for k in sorted(distinct)]
        rows_by_index = dict(items)
        outcrops = [clean(rows_by_index[g[0]].get('Outcrop')) for g in groups]
        by_outcrop = None not in outcrops and len(set(outcrops)) == len(groups)
        for n, group in enumerate(groups, 1):
            suffix = outcrops[n - 1] if by_outcrop else f"measurement {n}"
            for index in group:
                labels[index] = f"{sample} ({suffix})"
    return labels


def import_iberlid(df, dry_run=False, create_missing=False):
    df, merged, still_wrong = prepare(df)
    stats = Counter()
    skipped, created_sites = set(), set()

    # One entry per location: (location, place) -> its first row
    locations = {}
    for _, row in df.iterrows():
        if not row.site_name:
            stats['skipped_no_name'] += 1
        else:
            locations.setdefault((row.location, row.place), row)
    located = {k: r for k, r in locations.items() if r.point is not None}

    # 1. Sites made for these locations by an earlier run (moved if their coordinate got fixed)
    site_for = {}
    for key, row in located.items():
        site, move = own_site(row.location, row.point, row.sheet_point)
        if site:
            site_for[key] = site
        if move:
            stats['sites_moved'] += 1
            if not dry_run:
                move_site(site, row.point)
    claimed = {s.pk for s in site_for.values()}

    # 2. Other locations: a site of the same name nearby, not one claimed above or made in this run
    for key, row in located.items():
        if key in site_for:
            continue
        site = other_site(row.location, row.site_name, row.point, row.outcrop, claimed)
        if site is None and create_missing:
            site = f"new: {row.location}" if dry_run else create_mining_site(row.location, row.point)
            created_sites.add(row.location)
            if not dry_run:
                claimed.add(site.pk)
        site_for[key] = site

    # 3. Rows without coordinates: a site of the same name, or one this run found for that SiteName
    for key, row in locations.items():
        if key not in site_for:
            site_for[key] = site_without_point(row.location, row.site_name) or next(
                (s for (loc, _), s in site_for.items() if loc == row.site_name and s is not None), None)

    for _, row in df.iterrows():
        if row.site_name and site_for[(row.location, row.place)] is None:
            stats['skipped_site_not_in_db'] += 1
            skipped.add(row.site_name)

    # The measurements of each site
    rows_by_site = defaultdict(list)
    sites = {}
    for index, row in df.iterrows():
        site = site_for.get((row.location, row.place))
        if site is not None:
            site_id = site if isinstance(site, str) else site.pk
            sites[site_id] = site
            rows_by_site[site_id].append((index, row))

    for site_id, items in rows_by_site.items():
        site = sites[site_id]
        labels = sample_labels(items)
        done = set()
        for index, row in items:
            label = labels[index]
            if label in done:
                stats['identical_repeats_skipped'] += 1
                continue
            done.add(label)
            stats['measurements'] += 1
            if dry_run:
                continue

            # Analysed material -> Sample > Metal (Element), first letter capitalised
            material = clean(row.get('Analysed material'))
            metal = None
            if material and not CODE_RE.fullmatch(material):
                material = material[0].upper() + material[1:]
                metal = Element.objects.filter(name__iexact=material).first() \
                    or Element.objects.create(name=material)

            # The sample number goes on the Sample record (NewSamples has no id field, so it is kept in note)
            note = f"Sample: {label}"
            sample_obj = NewSamples.objects.filter(site=site, note=note).first() \
                or NewSamples.objects.create(site=site, note=note)
            if sample_obj.metal_id != (metal.pk if metal else None):
                sample_obj.metal = metal
                sample_obj.save()

            extra = {'geology': clean(row.get('geol.zone')), 'reference': clean(row.get('Reference'))}
            analysis, was_created = MetalAnalysis.objects.update_or_create(sample=sample_obj, site=site, defaults=extra)
            stats['analyses_created' if was_created else 'analyses_updated'] += 1

            for name, value in ratios_of(row).items():
                lead_isotope, _ = LeadIsotope.objects.get_or_create(text=name)
                MetalIsotop.objects.update_or_create(
                    metal=analysis, lead_isotope=lead_isotope, defaults={'lead_isotope_ratio': value})

    stats['sites_matched_or_created'] = len(sites)
    stats['sites_created'] = len(created_sites)
    print("\nSpellings merged:")
    for old, new in sorted(merged.items()):
        print(f"  {old!r} -> {new!r}")
    renamed = sorted({r.location for r in df.itertuples() if r.location and r.location != r.site_name})
    print(f"\nLocations named after their outcrop ({len(renamed)}): {renamed}")
    if still_wrong:
        print(f"\nCoordinates still to fix in {os.path.basename(COORDINATE_FIXES)} ({len(still_wrong)}):")
        for line in still_wrong:
            print(f"  {line}")
    print(f"\nSites not found in the database ({len(skipped)}): {sorted(skipped)}")
    print(f"\nDone{' (dry run, nothing written)' if dry_run else ''}: {dict(stats)}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Import Iberlid lead isotope data from xlsx')
    parser.add_argument('--files', nargs='+', required=True, help='Path(s) to xlsx file(s)')
    parser.add_argument('--sheet', default=0, help='Sheet name or index (default: first sheet)')
    parser.add_argument('--dry-run', action='store_true', help='Only report what would be imported, write nothing')
    parser.add_argument('--create-missing', action='store_true',
                        help='Create a "Mining site" for locations not in the database (needs valid coordinates)')
    args = parser.parse_args()

    for file in args.files:
        print(f"Importing {os.path.basename(file)}")
        df = pd.read_excel(file, sheet_name=args.sheet).dropna(how='all').reset_index(drop=True)
        import_iberlid(df, dry_run=args.dry_run, create_missing=args.create_missing)
