'''
Import the Iberlid lead isotope dataset from ONE cleaned spreadsheet.

Step 1, once, on your own machine: make the cleaned file from the original sheet
    python import_iberlid.py --clean "Spain ore iberlid_WIP_AG_180926.xlsx" --out iberlid_clean.xlsx
  - Spellings are fixed (NAME_FIXES below) and merged when they differ only in accents,
    capitals, spaces or hyphens ("Cardena" / "Cardeña"); all-capital outcrops are tidied.
  - Column `site` gets the name of the site each row goes to: the SiteName, or, when a SiteName
    has several locations, the location's Outcrop with the SiteName after it ("Bunyola (Baleares)").
  - Column `check` says what someone should look at: changed names, coordinates the sheet gives to
    SHARED_POINT_NAMES or more sites (placeholders), coordinates far from a mine of the same name
    in the database, repeated sample numbers.
  - `sheet_latitude` / `sheet_longitude` keep the original coordinates: do not edit them.

Step 2: edit the cleaned file only. Put real coordinates in latitude/longitude, change `site`,
SiteName or Outcrop if needed, and clear a `check` cell once it is handled.

Step 3, on the server: import it (the file is all the server needs)
    python import_iberlid.py --files iberlid_clean.xlsx [--dry-run] [--create-missing]
  - Each `site` is matched to a site in the database: the one an earlier run made (same name, same
    place; moved if its coordinate was corrected in the file since), else a site with the same
    SiteName or Outcrop within MATCH_RADIUS_KM, e.g. from the mining sites table. Without a match the
    rows are skipped, unless --create-missing: then a site tagged "Mining site" is created.
  - Every measurement becomes its own MetalAnalysis. A sample number used for several different
    measurements at one site gets the outcrop (or a number) added, so none overwrites another;
    identical repeated rows are imported once.

Safe to re-run after every edit of the file. Undo a run with delete_iberlid_import.py.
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

# Spellings the automatic merging cannot catch: sheet name -> (name to use, note for `check`, or None)
NAME_FIXES = {
    'Banios de la Encina': ('Baños de la Encina', None),
    'Valvede del Camino': ('Valverde del Camino', None),
    'Puebla de Guzman': ('Puebla de Guzmán', None),
    'La Puebla de Guzman': ('Puebla de Guzmán', "SiteName was 'La Puebla de Guzman': same town as Puebla de Guzmán?"),
    'Puebla Reina': ('Puebla de la Reina', "SiteName was 'Puebla Reina': Puebla de la Reina (Badajoz)?"),
    'Maria-Luisa (échantillon 2)': ('Maria Luisa', "SiteName was 'Maria-Luisa (échantillon 2)'"),
    'Rio Tinto, San Dionisio orebody (open pit) (2)': (
        'Rio Tinto', "SiteName was 'Rio Tinto, San Dionisio orebody (open pit) (2)'"),
}

# Columns the cleaned file adds to the sheet's own
CLEAN_COLUMNS = ['site', 'check', 'sheet_latitude', 'sheet_longitude']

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


def place_of(point):
    return (round(point.y, 4), round(point.x, 4)) if point else None


def km(a, b):
    """Distance in km between two points in degrees (good enough to compare with a few km)."""
    import math
    dy = (a.y - b.y) * 111.2
    dx = (a.x - b.x) * 111.2 * math.cos(math.radians((a.y + b.y) / 2))
    return math.hypot(dx, dy)


def build_clean(raw):
    """The cleaned sheet: names fixed, a `site` per row and `check` notes."""
    df = raw.copy()
    notes = defaultdict(list)

    def note(index, text):
        if text not in notes[index]:
            notes[index].append(text)

    # Names
    site_names = []
    for index, name in df['SiteName'].map(clean).items():
        if name in NAME_FIXES:
            name, why = NAME_FIXES[name]
            if why:
                note(index, why)
        site_names.append(name)
    df['SiteName'] = site_names
    df['Outcrop'] = df['Outcrop'].map(clean).map(lambda o: tidy_outcrop(NAME_FIXES.get(o, (o,))[0]) if o else o)

    spellings = defaultdict(Counter)
    for name in df['SiteName'].dropna():
        spellings[name_key(name)][name] += 1
    canonical = {key: preferred_spelling(variants) for key, variants in spellings.items()}
    df['SiteName'] = df['SiteName'].map(lambda n: canonical[name_key(n)] if n else n)

    # Coordinates
    df['sheet_latitude'], df['sheet_longitude'] = df['latitude'], df['longitude']
    points = [make_point(r.latitude, r.longitude) for r in df.itertuples()]
    df['latitude'] = [p.y if p else None for p in points]
    df['longitude'] = [p.x if p else None for p in points]
    places = pd.Series([place_of(p) for p in points], index=df.index)
    for index in df.index[places.isna()]:
        note(index, 'no usable coordinates: add latitude/longitude or it is only imported if the site exists')

    names_at = df.SiteName.groupby(places).agg(lambda s: sorted(set(s.dropna())))
    for place, names in names_at.items():
        if len(names) >= SHARED_POINT_NAMES:
            for index in df.index[(places == place).values]:
                others = [n for n in names if n != df.at[index, 'SiteName']]
                note(index, f"coordinate placeholder: the sheet gives it to {len(names)} sites "
                            f"({', '.join(others)}): put the real one in latitude/longitude")

    # A site name per location: its outcrop when the SiteName has several locations
    located = df[places.notna()].assign(place=places)
    place_count = located.groupby('SiteName')['place'].nunique()
    outcrops_at = located.groupby(['SiteName', 'place'])['Outcrop'].agg(lambda s: {o for o in s.dropna()})

    def site_of(index):
        name, place = df.at[index, 'SiteName'], places[index]
        if not name:
            return None
        if place is None or place_count.get(name, 1) == 1:
            return name
        outcrops = {o for o in outcrops_at[(name, place)] if name_key(o) != name_key(name)}
        return f"{outcrops.pop()} ({name})" if len(outcrops) == 1 else name

    df['site'] = [site_of(i) for i in df.index]

    # Mines of the same name already in the database, but far away: one of the coordinates is wrong.
    # Sites a previous import made from this sheet (same name, on one of its coordinates) do not count.
    own = defaultdict(list)
    for index, point in zip(df.index, points):
        if point is not None:
            own[name_key(df.at[index, 'site'])].append(point)
    for index, point in zip(df.index, points):
        if point is None:
            continue
        names = {df.at[index, 'site'], df.at[index, 'Outcrop']} - {None}
        for mine in Site.objects.filter(site_type__text=MINING_SITE_TYPE, coordinates__isnull=False,
                                        name__in=list(names)):
            if any(km(p, mine.coordinates) < SAME_PLACE_KM for p in own[name_key(mine.name)]):
                continue
            distance = km(point, mine.coordinates)
            if distance > MATCH_RADIUS_KM:
                note(index, f"the mining sites table has '{mine.name}' at {mine.coordinates.y:.4f}, "
                            f"{mine.coordinates.x:.4f}, {distance:.0f} km away: which is right?")

    # Sample numbers used for different measurements of one site
    for site, group in df.groupby('site'):
        labels = sample_labels(list(group.iterrows()))
        first = {}
        for index in group.index:
            label = labels[index]
            sample = clean(df.at[index, 'Sample']) or 'unnumbered'
            if label in first:
                note(index, f"identical to row {first[label] + 2}: imported once")
            else:
                first[label] = index
                if label != sample:
                    note(index, f"no sample number: imported as '{label}'" if sample == 'unnumbered' else
                                f"sample number {sample} is used for different measurements: imported as '{label}'")

    df['check'] = ['; '.join(notes[i]) or None for i in df.index]
    return df[CLEAN_COLUMNS[:2] + [c for c in df.columns if c not in CLEAN_COLUMNS[:2]]]


def write_clean(df, path):
    """The cleaned sheet, rows to check in yellow, plus a sheet explaining the columns."""
    from openpyxl.styles import PatternFill, Font
    from openpyxl.utils import get_column_letter
    with pd.ExcelWriter(path, engine='openpyxl') as writer:
        df.to_excel(writer, sheet_name='data', index=False)
        pd.DataFrame({'column': ['site', 'check', 'latitude / longitude', 'sheet_latitude / sheet_longitude',
                                 'SiteName / Outcrop', 'all other columns'],
                      'meaning': ['The site the row is imported to. Rows with the same site and coordinate '
                                  'become one site.',
                                  'What someone should look at. Clear it when handled.',
                                  'The coordinate used. Edit it to correct a location.',
                                  'The coordinate in the original sheet. Do not edit: the import uses it to '
                                  'find and move a site made at the old coordinate.',
                                  'Names with spellings fixed. Also used to find mines of the same name.',
                                  'As in the original sheet.']}).to_excel(writer, sheet_name='README', index=False)
        sheet = writer.sheets['data']
        yellow = PatternFill('solid', start_color='FFF2CC')
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        check_col = df.columns.get_loc('check') + 1
        for row in range(2, len(df) + 2):
            if sheet.cell(row, check_col).value:
                for col in range(1, len(df.columns) + 1):
                    sheet.cell(row, col).fill = yellow
        sheet.freeze_panes = 'C2'
        sheet.auto_filter.ref = sheet.dimensions
        sheet.column_dimensions['A'].width = 34
        sheet.column_dimensions['B'].width = 80
        for col in range(3, len(df.columns) + 1):
            sheet.column_dimensions[get_column_letter(col)].width = 14
        writer.sheets['README'].column_dimensions['A'].width = 34
        writer.sheets['README'].column_dimensions['B'].width = 100


def read_clean(df):
    """The cleaned sheet with working columns: site_name, outcrop, point, sheet_point, place, location."""
    missing = [c for c in CLEAN_COLUMNS if c not in df.columns]
    if missing:
        sys.exit(f"Not a cleaned file (no {', '.join(missing)} column). Make one first with --clean.")
    df = df.copy()
    df['site_name'] = df['SiteName'].map(clean)
    df['outcrop'] = df['Outcrop'].map(clean)
    df['point'] = [make_point(r.latitude, r.longitude) for r in df.itertuples()]
    df['sheet_point'] = [make_point(r.sheet_latitude, r.sheet_longitude) for r in df.itertuples()]
    df['place'] = [place_of(p) for p in df.point]
    df['location'] = [clean(r.site) or r.site_name for r in df.itertuples()]
    return df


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
    df = read_clean(df)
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
    to_check = df['check'].map(clean).notna().sum()
    if to_check:
        print(f"\nRows with a `check` note still in the file: {to_check}")
    print(f"\nSites not found in the database ({len(skipped)}): {sorted(skipped)}")
    print(f"\nDone{' (dry run, nothing written)' if dry_run else ''}: {dict(stats)}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Import Iberlid lead isotope data from the cleaned xlsx')
    parser.add_argument('--files', nargs='+', help='Cleaned xlsx file(s) to import')
    parser.add_argument('--clean', help='Original Iberlid xlsx: write the cleaned file (see --out) and stop')
    parser.add_argument('--out', default='iberlid_clean.xlsx', help='Where --clean writes the cleaned file')
    parser.add_argument('--sheet', default=0, help='Sheet name or index (default: first sheet)')
    parser.add_argument('--dry-run', action='store_true', help='Only report what would be imported, write nothing')
    parser.add_argument('--create-missing', action='store_true',
                        help='Create a "Mining site" for locations not in the database (needs valid coordinates)')
    args = parser.parse_args()

    if args.clean:
        raw = pd.read_excel(args.clean, sheet_name=args.sheet).dropna(how='all').reset_index(drop=True)
        clean_df = build_clean(raw)
        write_clean(clean_df, args.out)
        print(f"Wrote {args.out}: {len(clean_df)} rows, {clean_df['check'].notna().sum()} to check, "
              f"{clean_df['site'].nunique()} sites")
    elif args.files:
        for file in args.files:
            print(f"Importing {os.path.basename(file)}")
            df = pd.read_excel(file, sheet_name=args.sheet).dropna(how='all').reset_index(drop=True)
            import_iberlid(df, dry_run=args.dry_run, create_missing=args.create_missing)
    else:
        parser.error('give --clean ORIGINAL.xlsx or --files CLEANED.xlsx')
