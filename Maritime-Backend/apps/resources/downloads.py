"""Rows for the map's data download (DownloadViewSet), one flat row per record.

`queryset.values()` gave only each table's own columns: links came out as bare
ids (site_id, period_id, ...) and many-to-many fields and child tables were left
out. Here every record is written out in full:

- the site it belongs to: name, place name, coordinates, administrative areas
  and site types;
- every link as readable text, and a period also with its dates;
- many-to-many fields joined with "; ";
- the child tables that hold a record's details (rows pointing at it):
  element and lead isotope values become one column each, any other child
  table one column of text.
"""
from django.contrib.gis.db.models import GeometryField
from django.contrib.postgres.fields import ArrayField
from django.contrib.gis.geos import Polygon
from django.db.models import F, Prefetch, Q

from . import models

# Value of `type` in the download request -> model.
RESOURCE_MODELS = {
    'boats': models.Boat,
    'radiocarbon_dates': models.Radiocarbon,
    'individual_samples': models.IndividualObjects,
    'dna_samples': models.aDNA,
    'metal_analysis': models.MetalAnalysis,
    'landing_points': models.LandingPoints,
    'new_samples': models.NewSamples,
    'lnhouses': models.LNHouses,
    'metalwork': models.Metalwork,
}

# Bookkeeping columns, left out of the download.
SKIPPED_FIELDS = ['created_at', 'updated_at', 'published']

# Site administrative areas: column name -> Site field.
SITE_AREAS = [
    ('country', 'ADM0'), ('ADM1', 'ADM1'), ('ADM2', 'ADM2'), ('ADM3', 'ADM3'),
    ('ADM4', 'ADM4'), ('province', 'Province'), ('parish', 'Parish'),
]

# Child tables whose rows are measured values, spread out into one column per
# measured thing: model -> (field naming the column, field holding the value).
VALUE_TABLES = {
    models.MetalElement: ('elemnt', 'element_ratio'),
    models.MetalIsotop: ('lead_isotope', 'lead_isotope_ratio'),
}


def filtered_querysets(resource_type=None, bbox=None, min_year=None, max_year=None):
    """Model name -> queryset of the records to download.

    The resource types given (one, or several comma-separated), or all of them
    when none is known; within the bounding box
    ("min_x,min_y,max_x,max_y"); and within the years: a record's own start and
    end dates where it has them, else its period's.
    """
    wanted = [t.strip() for t in (resource_type or '').split(',') if t.strip() in RESOURCE_MODELS]
    selected = [RESOURCE_MODELS[t] for t in dict.fromkeys(wanted)] or list(RESOURCE_MODELS.values())
    is_full_range = min_year == -2450 and max_year == 50

    querysets = {}
    for model in selected:
        queryset = model.objects.all()

        if bbox:
            min_x, min_y, max_x, max_y = map(float, bbox.split(','))
            queryset = queryset.filter(site__coordinates__within=Polygon.from_bbox((min_x, min_y, max_x, max_y)))

        names = {f.name for f in model._meta.get_fields()}
        if not is_full_range and (min_year is not None or max_year is not None):
            if 'start_date' in names or 'end_date' in names:
                date_filter = Q()
                if min_year is not None:
                    date_filter &= Q(start_date__gte=min_year)
                if max_year is not None:
                    date_filter &= Q(end_date__lte=max_year)
                queryset = queryset.filter(date_filter)
            elif 'period' in names:
                date_filter = Q(period__start_date__isnull=False) & Q(period__end_date__isnull=False)
                if min_year is not None:
                    date_filter &= Q(period__start_date__gte=min_year)
                if max_year is not None:
                    date_filter &= Q(period__end_date__lte=max_year)
                queryset = queryset.filter(date_filter).distinct()

        querysets[model.__name__] = queryset
    return querysets


# ---- Reading the model structure ----

def _fields(model):
    """(foreign keys, many-to-many fields, other concrete fields) of a model."""
    fks, m2ms, plain = [], [], []
    for f in model._meta.get_fields():
        if f.many_to_many and not f.auto_created:
            m2ms.append(f)
        elif f.concrete and (f.many_to_one or f.one_to_one):
            fks.append(f)
        elif f.concrete:
            plain.append(f)
    return fks, m2ms, plain


def _children(model):
    """Reverse foreign keys: tables whose rows each belong to one record."""
    return [f for f in model._meta.get_fields() if f.one_to_many and f.auto_created]


def _is_record(model):
    """A table of records in its own right (it has a site), not a detail table."""
    return any(f.name == 'site' for f in _fields(model)[0])


def _light(model):
    """Not a site or an administrative area: those carry geometry, and are
    never needed for a linked value's text."""
    return model is not models.Site and model._meta.app_label != 'geography'


def _select(fks):
    """select_related paths for these foreign keys, and one level beyond: a
    linked value's text often comes from its own link (a period's phase, an
    object description's subcategory)."""
    paths = []
    for f in fks:
        paths.append(f.name)
        for g in _fields(f.related_model)[0]:
            if _light(g.related_model):
                paths.append(f'{f.name}__{g.name}')
    return paths


def _prefetch_m2m(m2ms):
    return [
        Prefetch(f.name, queryset=models.Period.objects.select_related('phase'))
        if f.related_model is models.Period else f.name
        for f in m2ms
    ]


def _prefetched(model, queryset):
    """The queryset with everything the rows need fetched in a few queries."""
    fks, m2ms, _ = _fields(model)
    select = _select([f for f in fks if f.name != 'site'])
    prefetch = _prefetch_m2m(m2ms)
    if any(f.name == 'site' for f in fks):
        select.append('site')
        prefetch.append('site__site_type')
        # Only the area names: the area rows carry their whole boundary geometry.
        queryset = queryset.annotate(**{f'_area_{column}': F(f'site__{field}__name') for column, field in SITE_AREAS})
    for rel in _children(model):
        child = rel.related_model
        if _is_record(child):
            # Listed by id only, see record_row.
            prefetch.append(Prefetch(rel.get_accessor_name(), queryset=child.objects.only('pk', rel.field.name)))
            continue
        child_fks, child_m2ms, _ = _fields(child)
        prefetch.append(Prefetch(
            rel.get_accessor_name(),
            queryset=child.objects
                .select_related(*_select([f for f in child_fks if f.name != rel.field.name]))
                .prefetch_related(*_prefetch_m2m(child_m2ms)),
        ))
    return queryset.select_related(*select).prefetch_related(*prefetch)


# ---- Turning values into text ----

def _period_label(period):
    dates = ''
    if period.start_date is not None or period.end_date is not None:
        dates = f' ({period.start_date} to {period.end_date})'
    return f'{period}{dates}'


def _text(value):
    if value is None:
        return ''
    if isinstance(value, models.Period):
        return _period_label(value)
    if isinstance(value, (list, tuple)):
        return '; '.join(_text(v) for v in value)
    if hasattr(value, 'wkt'):  # geometry
        return value.wkt
    return value if isinstance(value, (int, float, bool, str)) else str(value)


def _plain(obj, field):
    value = getattr(obj, field.attname)
    if isinstance(field, GeometryField) and value is not None:
        return value.wkt
    if isinstance(field, ArrayField):
        return '; '.join(str(v) for v in value or [])
    return _text(value)


def _value_column(thing):
    """Column name for a measured thing: 'Copper (Cu)', '206Pb/204Pb'."""
    symbol = getattr(thing, 'symbol', None)
    return f'{thing} ({symbol})' if symbol else str(thing)


def _child_text(child, parent_field):
    """One child row as text, leaving out the link back to its parent."""
    fks, m2ms, plain = _fields(type(child))
    parts = []
    for f in plain:
        if f.primary_key or f.name in SKIPPED_FIELDS:
            continue
        value = _plain(child, f)
        if value not in ('', None):
            parts.append((f.name, value))
    for f in fks:
        if f.name != parent_field:
            value = _text(getattr(child, f.name))
            if value != '':
                parts.append((f.name, value))
    for f in m2ms:
        value = '; '.join(str(v) for v in getattr(child, f.name).all())
        if value:
            parts.append((f.name, value))
    if len(parts) == 1:
        return str(parts[0][1])
    return ', '.join(f'{name}: {value}' for name, value in parts)


# ---- Rows ----

def _site_columns(obj):
    site = obj.site
    if site is None:
        return {'site_id': '', 'site_name': '', 'placename': '', 'latitude': '', 'longitude': '',
                **{column: '' for column, _ in SITE_AREAS}, 'site_types': ''}
    point = site.coordinates
    return {
        'site_id': site.id,
        'site_name': site.name or '',
        'placename': site.placename or '',
        'latitude': point.y if point else '',
        'longitude': point.x if point else '',
        **{column: getattr(obj, f'_area_{column}', None) or '' for column, _ in SITE_AREAS},
        'site_types': '; '.join(t.text for t in site.site_type.all()),
    }


def record_row(obj):
    """One record as a flat dict of column -> value, columns in a fixed order."""
    fks, m2ms, plain = _fields(type(obj))
    row = {}

    for f in plain:
        if f.primary_key:
            row[f.name] = obj.pk
    for f in fks:
        if f.name == 'site':
            row.update(_site_columns(obj))

    for f in plain:
        if not f.primary_key and f.name not in SKIPPED_FIELDS:
            row[f.name] = _plain(obj, f)
    for f in fks:
        if f.name == 'site':
            continue
        related = getattr(obj, f.name)
        row[f.name] = _text(related)
        if isinstance(related, models.Period) or f.related_model is models.Period:
            row[f'{f.name}_start_date'] = _text(related.start_date) if related else ''
            row[f'{f.name}_end_date'] = _text(related.end_date) if related else ''
    for f in m2ms:
        row[f.name] = '; '.join(_text(v) for v in getattr(obj, f.name).all())

    for rel in _children(obj):
        accessor = rel.get_accessor_name()
        if _is_record(rel.related_model):
            # Records in their own right (e.g. the analyses made on a sample) have
            # their own file in the download; point to them by id.
            ids = [child.pk for child in getattr(obj, accessor).all()]
            row[f"{accessor.removesuffix('_set')}_ids"] = '; '.join(str(pk) for pk in ids)
            continue
        children = getattr(obj, accessor).all()
        if rel.related_model in VALUE_TABLES:
            label_field, value_field = VALUE_TABLES[rel.related_model]
            for child in children:
                thing = getattr(child, label_field)
                if thing is not None:
                    row[_value_column(thing)] = _text(getattr(child, value_field))
        else:
            row[accessor.removesuffix('_set')] = ' | '.join(
                _child_text(child, rel.field.name) for child in children)
    return row


def export_rows(querysets):
    """Model name -> list of rows, for the models that have any records."""
    data = {}
    for name, queryset in querysets.items():
        model = queryset.model
        rows = [record_row(obj) for obj in _prefetched(model, queryset.order_by('pk'))]
        if rows:
            data[name] = rows
    return data


def columns(rows):
    """Every column in the rows, in first-seen order (value columns differ per row)."""
    seen = {}
    for row in rows:
        for key in row:
            seen.setdefault(key, None)
    return list(seen)
