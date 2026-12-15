from maritime.abstract.serializers import DynamicDepthSerializer, GenericSerializer
from rest_framework_gis.serializers import GeoFeatureModelSerializer
from rest_framework import serializers as serializers_module
from . import models
from maritime.utils import get_fields, DEFAULT_FIELDS
from .models import *
from apps.geography.models import *
import math

# ADMs serializers: We need to exclude PolygonField from the serializer to make it faster
class ExcludePloygonFieldADM0Serializer(DynamicDepthSerializer):
    class Meta:
        model = ADM0
        fields = ['id']+get_fields(ADM0, exclude=DEFAULT_FIELDS+['geometry'])


class ExcludePloygonFieldADM1Serializer(DynamicDepthSerializer):
    class Meta:
        model = ADM1
        fields = ['id']+get_fields(ADM1, exclude=DEFAULT_FIELDS+['geometry'])


class ExcludePloygonFieldADM2Serializer(DynamicDepthSerializer):
    class Meta:
        model = ADM2
        fields = ['id']+get_fields(ADM2, exclude=DEFAULT_FIELDS+['geometry'])


class ExcludePloygonFieldADM3Serializer(DynamicDepthSerializer):
    class Meta:
        model = ADM3
        fields = ['id']+get_fields(ADM3, exclude=DEFAULT_FIELDS+['geometry'])


class ExcludePloygonFieldADM4Serializer(DynamicDepthSerializer):
    class Meta:
        model = ADM4
        fields = ['id']+get_fields(ADM4, exclude=DEFAULT_FIELDS+['geometry'])


class ExcludePloygonFieldProvinceSerializer(DynamicDepthSerializer):
    class Meta:
        model = Province
        fields = ['id']+get_fields(Province, exclude=DEFAULT_FIELDS+['geometry'])


class ExcludePolygonFieldParishSerializer(DynamicDepthSerializer):
    class Meta:
        model = Parish
        fields = ['id']+get_fields(Parish, exclude=DEFAULT_FIELDS+['geometry'])

class SiteSerializer(DynamicDepthSerializer):

    class Meta:
        model = Site
        fields = ['id']+get_fields(Site, exclude=DEFAULT_FIELDS)


class SiteGeoSerializer(GeoFeatureModelSerializer):

    class Meta:
        model = Site
        fields = ['id'] + \
            get_fields(Site, exclude=DEFAULT_FIELDS+['coordinates'])
        geo_field = 'coordinates'


class SiteCoordinatesSerializer(GeoFeatureModelSerializer):
    class Meta:
        model = Site
        fields = ['id', 'name']
        geo_field = 'coordinates'
        # depth = 1


class SiteMapSerializer(GeoFeatureModelSerializer):
    """Lightweight site feature for the map: the site type names are all the
    frontend needs to filter and colour markers without querying resources."""
    site_types = serializers_module.SlugRelatedField(
        source='site_type', many=True, read_only=True, slug_field='text')
    # [start, end] year spans of the site's resources, looked up per page by
    # SiteMapViewSet so the map can filter by time on the client.
    dates = serializers_module.SerializerMethodField()

    def get_dates(self, obj):
        return [list(span) for span in self.context.get('site_dates', {}).get(obj.id, [])]

    class Meta:
        model = Site
        fields = ['id', 'name', 'site_types', 'dates']
        geo_field = 'coordinates'


class CommonSiteSerializer(GeoFeatureModelSerializer):
    """Serializer for common sites endpoint - includes resource type counts."""
    resource_counts = serializers_module.SerializerMethodField()

    class Meta:
        model = Site
        fields = ['id', 'name', 'resource_counts']
        geo_field = 'coordinates'

    def get_resource_counts(self, obj):
        """Return annotated resource counts from the queryset."""
        count_fields = {
            'boats': 'boat_count',
            'radiocarbon_dates': 'radiocarbon_count',
            'individual_samples': 'individualobjects_count',
            'dna_samples': 'adna_count',
            'metal_analysis': 'metalanalysis_count',
            'landing_points': 'landingpoints_count',
            'new_samples': 'newsamples_count',
            'lnhouses': 'lnhouses_count',
            'metalwork': 'metalwork_count',
        }
        result = {}
        for key, attr in count_fields.items():
            val = getattr(obj, attr, None)
            if val is not None and val > 0:
                result[key] = val
        return result


class ExcludePlolygonSiteGeoSerializer(DynamicDepthSerializer):
    ADM0 = ExcludePloygonFieldADM0Serializer()
    ADM1 = ExcludePloygonFieldADM1Serializer()
    ADM2 = ExcludePloygonFieldADM2Serializer()
    ADM3 = ExcludePloygonFieldADM3Serializer()
    ADM4 = ExcludePloygonFieldADM4Serializer()
    Province = ExcludePloygonFieldProvinceSerializer()
    Parish = ExcludePolygonFieldParishSerializer()


    # ADM5 = ExcludePloygonFieldADM5Serializer()

    class Meta:
        model = Site
        fields = ['id'] + \
            get_fields(Site, exclude=DEFAULT_FIELDS+['coordinates']) + ['ADM0', 'ADM1', 'ADM2', 'ADM3', 'ADM4', 'Province', 'Parish']
        # geo_field = 'coordinates'


class ExcludeSitePloygonSampleSerializer(DynamicDepthSerializer):
    site = ExcludePlolygonSiteGeoSerializer()

    class Meta:
        model = NewSamples
        fields = ['id']+get_fields(NewSamples, exclude=DEFAULT_FIELDS)


class ExcludePlolygonLocationGeoSerializer(DynamicDepthSerializer):
    # site = ExcludePlolygonSiteGeoSerializer()

    class Meta:
        model = Location
        fields = ['id'] + get_fields(Location, exclude=DEFAULT_FIELDS)


class PeriodSerializer(DynamicDepthSerializer):

    class Meta:
        model = Period
        fields = ['id']+get_fields(Period, exclude=DEFAULT_FIELDS)

class MetalAnalysisSerializer(DynamicDepthSerializer):
    site = ExcludePlolygonSiteGeoSerializer()
    sample = ExcludeSitePloygonSampleSerializer()

    class Meta:
        model = MetalAnalysis
        fields = ['id']+get_fields(MetalAnalysis, exclude=DEFAULT_FIELDS)


class MetalworkSerializer(DynamicDepthSerializer):
    site = ExcludePlolygonSiteGeoSerializer()
    # sample = ExcludeSitePloygonSampleSerializer()

    class Meta:
        model = Metalwork
        fields = ['id']+get_fields(Metalwork, exclude=DEFAULT_FIELDS)


class LNHouseSerializer(DynamicDepthSerializer):
    site = ExcludePlolygonSiteGeoSerializer()

    class Meta:
        model = LNHouses
        fields = ['id']+get_fields(LNHouses, exclude=DEFAULT_FIELDS)
        
    def to_representation(self, instance):
        data = super().to_representation(instance)
        for key, value in data.items():
            if isinstance(value, float) and math.isnan(value):
                data[key] = None  # Replace NaN with null in JSON
        return data

class RadioCarbonSerializer(DynamicDepthSerializer):
    site = ExcludePlolygonSiteGeoSerializer()
    sample = ExcludeSitePloygonSampleSerializer()

    class Meta:
        model = Radiocarbon
        fields = ['id']+get_fields(Radiocarbon, exclude=DEFAULT_FIELDS)


class aDNASerializer(DynamicDepthSerializer):
    site = ExcludePlolygonSiteGeoSerializer()

    class Meta:
        model = aDNA
        fields = ['id']+get_fields(aDNA, exclude=DEFAULT_FIELDS)

class IndivdualObjectSerializer(DynamicDepthSerializer):
    site = ExcludePlolygonSiteGeoSerializer()

    class Meta:
        model = IndividualObjects
        fields = ['id']+get_fields(IndividualObjects, exclude=DEFAULT_FIELDS)


class RadioCarbonSerializer(DynamicDepthSerializer):
    site = ExcludePlolygonSiteGeoSerializer()

    class Meta:
        model = Radiocarbon
        fields = ['id']+get_fields(Radiocarbon, exclude=DEFAULT_FIELDS)


class LandingPointsSerializer(DynamicDepthSerializer):
    site = ExcludePlolygonSiteGeoSerializer()

    class Meta:
        model = LandingPoints
        fields = ['id']+get_fields(LandingPoints, exclude=DEFAULT_FIELDS)

class NewSamplesSerializer(DynamicDepthSerializer):
    site = ExcludePlolygonSiteGeoSerializer()

    class Meta:
        model = NewSamples
        fields = ['id']+get_fields(NewSamples, exclude=DEFAULT_FIELDS)


class CalibratedDateSerializer(DynamicDepthSerializer):
    class Meta:
        model = CalibratedDate
        fields = ["id", "sample", "lab", "dating_method", "date"]

class BoatFeatureSerializer(DynamicDepthSerializer):
    class Meta:
        model = BoatFeatures
        fields = get_fields(BoatFeatures, exclude=DEFAULT_FIELDS)

class BoatComponentSerializer(DynamicDepthSerializer):
    class Meta:
        model = BoatComponent
        fields = ["id"] + get_fields(BoatComponent, exclude=DEFAULT_FIELDS)

class BoatRelComponentSerializer(DynamicDepthSerializer):
    component = BoatComponentSerializer()

    class Meta:
        model = BoatRelComponent
        fields = ['id'] + get_fields(BoatRelComponent, exclude=DEFAULT_FIELDS) + ['component']

class BoatSerializer(DynamicDepthSerializer):
    site = ExcludePlolygonSiteGeoSerializer()
    # location = ExcludePlolygonLocationGeoSerializer()
    components = BoatRelComponentSerializer(many=True, read_only=True)  
    class Meta:
        model = Boat
        fields = ['id'] + get_fields(Boat, exclude=DEFAULT_FIELDS+['location']) + ['components', 'site', 'location']

