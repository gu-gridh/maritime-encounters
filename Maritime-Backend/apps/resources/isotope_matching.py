"""Compare the lead isotopes of metal analyses with those of ores from mining sites.

Every analysed sample on a site that is not a mining site (an artefact) is compared
with every analysed sample on a mining site (an ore). The comparison uses the three
independent ratios 206Pb/204Pb, 207Pb/204Pb and 208Pb/204Pb; 207Pb/206Pb and
208Pb/206Pb are derived from them, and 1/Pb is a concentration, not a ratio.

Each ratio is divided by its analytical error (`relative_error` of its value), so the
Euclidean distance reads as "how many analytical errors apart" two samples are.

The distance between a site and a mine is that of their closest pair of samples.
For every artefact site the `top` closest mines are returned, nearest first; the map
draws lines to them only for the selected site, and the biplot shows the samples.

Lead isotopes of different ore fields overlap, so a match means "consistent with",
not "comes from". Each site therefore also gets the ore regions (provinces) it is
consistent with: those with an ore sample within `max_distance` of one of its samples.
"""

from collections import defaultdict

import numpy as np

from .models import MetalIsotop, Site

RATIOS = ('206Pb/204Pb', '207Pb/204Pb', '208Pb/204Pb')
# Values outside these ranges are entry errors (e.g. a 0, or another ratio in the
# wrong column), not lead from any known source; such samples are left out and
# counted in meta.excluded_samples. Wide on purpose: radiogenic ores reach ~90.
PLAUSIBLE = {'206Pb/204Pb': (10, 100), '207Pb/204Pb': (13, 20), '208Pb/204Pb': (30, 45)}
MINING_SITE_TYPE = 'Mining site'


def _samples():
    """{analysis id: {'site': Site, 'mine': bool, ratio: value}} for analyses with all three ratios."""
    rows = (
        MetalIsotop.objects
        .filter(lead_isotope__text__in=RATIOS, lead_isotope_ratio__isnull=False,
                metal__site__coordinates__isnull=False)
        .select_related('lead_isotope', 'metal__site')
        .prefetch_related('metal__site__site_type')
    )
    samples = {}
    for row in rows:
        site = row.metal.site
        entry = samples.setdefault(row.metal_id, {
            'site': site,
            'mine': any(t.text == MINING_SITE_TYPE for t in site.site_type.all()),
        })
        entry[row.lead_isotope.text] = row.lead_isotope_ratio
    complete = {k: v for k, v in samples.items() if all(r in v for r in RATIOS)}
    valid = {k: v for k, v in complete.items()
             if all(PLAUSIBLE[r][0] <= v[r] <= PLAUSIBLE[r][1] for r in RATIOS)}
    return valid, sorted(set(complete) - set(valid))


def _regions(samples):
    """{site id: region}: the country for a site, the province (or the nearest level
    known) for a mine. Names only: the ADM rows carry large geometries."""
    mine = {v['site'].id: v['mine'] for v in samples.values()}
    rows = Site.objects.filter(id__in=mine).values('id', 'ADM0__name', 'ADM1__name', 'ADM2__name')
    regions = {}
    for row in rows:
        levels = ('ADM2__name', 'ADM1__name', 'ADM0__name') if mine[row['id']] else ('ADM0__name',)
        name = next((row[level] for level in levels if row[level]), None)
        regions[row['id']] = name.strip() if name else None
    # Points just off the coast or on a border fall outside every boundary: take the
    # region of the nearest site of the same kind that has one, if it is near.
    coords = {v['site'].id: v['site'].coordinates for v in samples.values()}
    for site_id in [k for k, v in regions.items() if v is None]:
        candidates = [(coords[k].distance(coords[site_id]), v) for k, v in regions.items()
                      if v and mine[k] == mine[site_id]]
        nearest = min(candidates, default=(None, None))
        regions[site_id] = nearest[1] if nearest[0] is not None and nearest[0] < 0.5 else 'Unknown'
    return regions


def isotope_matches(max_distance=3.0, relative_error=0.001, top=3):
    samples, excluded = _samples()
    artefacts = [(k, v) for k, v in samples.items() if not v['mine']]
    ores = [(k, v) for k, v in samples.items() if v['mine']]

    regions = _regions(samples)
    sites = {}
    for v in samples.values():
        site = v['site']
        sites[site.id] = {
            'name': str(site).strip() or f'Site {site.id}',
            'lat': site.coordinates.y,
            'lng': site.coordinates.x,
            'mine': v['mine'],
            'region': regions[site.id],
        }

    def sample_list(items):
        return [{'id': k, 'site_id': v['site'].id, 'ratios': [v[r] for r in RATIOS]} for k, v in items]

    result = {
        'ratios': RATIOS,
        'sites': sites,
        'ores': sample_list(ores),
        'artefacts': sample_list(artefacts),
        'matches': {},
        'consistent': {},      # site id -> [{region, samples_within, distance, mine_id (its closest mine)}]
        'nearest_region': {},  # site id -> the closest region when no region is consistent, else None
        'close_mines': {},     # site id -> ids of mines with an ore sample within max_distance
        'meta': {'max_distance': max_distance, 'relative_error': relative_error,
                 'artefact_samples': len(artefacts), 'ore_samples': len(ores),
                 'excluded_samples': excluded},
    }
    if not artefacts or not ores:
        return result

    a = np.array([[v[r] for r in RATIOS] for _, v in artefacts])
    o = np.array([[v[r] for r in RATIOS] for _, v in ores])
    errors = np.vstack([a, o]).mean(axis=0) * relative_error
    distances = np.linalg.norm((a[:, None, :] - o[None, :, :]) / errors, axis=2)

    # Closest ore sample of each mine, for every artefact sample: (artefacts x mines)
    mine_ids = sorted({v['site'].id for _, v in ores})
    ore_columns = defaultdict(list)
    for j, (_, v) in enumerate(ores):
        ore_columns[v['site'].id].append(j)
    per_mine = np.column_stack([distances[:, ore_columns[m]].min(axis=1) for m in mine_ids])

    # Rows of each artefact site, then its closest mines
    site_rows = defaultdict(list)
    for i, (_, v) in enumerate(artefacts):
        site_rows[v['site'].id].append(i)
    region_columns = defaultdict(list)
    for m, mine_id in enumerate(mine_ids):
        region_columns[regions[mine_id]].append(m)

    for site_id, rows in site_rows.items():
        block = per_mine[rows]  # this site's samples x mines
        site_to_mine = block.min(axis=0)
        # Ore regions with an ore sample close to one of the site's samples
        by_region = []
        for region, columns in region_columns.items():
            nearest = block[:, columns].min(axis=1)  # per sample: closest ore of the region
            closest_mine = mine_ids[columns[int(np.argmin(site_to_mine[columns]))]]
            by_region.append({'region': region, 'samples_within': int((nearest <= max_distance).sum()),
                              'distance': round(float(nearest.min()), 2), 'mine_id': closest_mine})
        by_region.sort(key=lambda r: (-r['samples_within'], r['distance']))
        result['consistent'][site_id] = [r for r in by_region if r['samples_within']]
        result['nearest_region'][site_id] = by_region[0] if by_region[0]['samples_within'] == 0 else None
        result['close_mines'][site_id] = [mine_ids[m] for m in np.flatnonzero(site_to_mine <= max_distance)]
        result['matches'][site_id] = [
            {
                'mine_id': mine_ids[m],
                'distance': round(float(site_to_mine[m]), 2),
                # how many of the site's samples are within max_distance of this mine's ores
                'samples_within': int((block[:, m] <= max_distance).sum()),
                'samples': len(rows),
            }
            for m in np.argsort(site_to_mine)[:top]
        ]
    return result
