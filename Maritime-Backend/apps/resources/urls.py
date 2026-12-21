from django.urls import path, include
from rest_framework import routers
from . import views
import maritime.utils as utils

router = routers.DefaultRouter()
endpoint = utils.build_app_endpoint("resources")
documentation = utils.build_app_api_documentation("resources", endpoint)


router.register(rf'{endpoint}/site', views.SiteViewSet, basename='site')
router.register(rf'{endpoint}/geojson/site', views.SiteGeoViewSet, basename='site as geojson')
router.register(rf'{endpoint}/site_coordinates', views.SiteCoordinatesViewSet, basename='sites coordinates')
router.register(rf'{endpoint}/map_sites', views.SiteMapViewSet, basename='sites with their site types for the map')
router.register(rf'{endpoint}/metal_analysis', views.MetalAnalysisViewSet, basename='metal analsyis')
router.register(rf'{endpoint}/metalwork', views.MetalworkViewSet, basename='metalwork')
router.register(rf'{endpoint}/landing_points', views.LandingPointsViewSet, basename='landing points')
router.register(rf'{endpoint}/boat', views.BoatsViewSet, basename='boats')
router.register(rf'{endpoint}/lnhouses', views.HousesViewSet, basename='houses')
router.register(rf'{endpoint}/radiocarbon', views.RadioCarbonViewSet, basename='radiocarbon')
router.register(rf'{endpoint}/site_resources', views.SiteResourcesViewSet, basename='site resources')
router.register(rf'{endpoint}/order_periods', views.SearchPeriodsNames, basename='sort periods by their name')

# Api urls to download data both in csv and json format
router.register(rf'{endpoint}/data', views.DownloadViewSet, basename='Download data in csv and json format')

# Api urls to filter resources based on different criteria
router.register(rf'{endpoint}/common_sites', views.CommonSitesViewSet, basename='Common sites based on different criteria')
router.register(rf'{endpoint}/search', views.ResourcesFilteringViewSet, basename='Filtering resources based on different criteria')


urlpatterns = [
    path('login/', views.TokenLoginView.as_view(), name='user-login'),
    path('get-token/', views.GetTokenView.as_view(), name='get-token'),
    path('session-to-token/', views.SessionToTokenView.as_view(), name='session-to-token'),
    path('auth-bridge/', views.auth_bridge_view, name='auth-bridge'),
    path('csrf-token/', views.csrf_token_view, name='csrf-token'),
    path(f'{endpoint}/site_types/', views.SiteTypeCountsView.as_view(), name='site-type-counts'),
    path(f'{endpoint}/isotope_matches/', views.IsotopeMatchesView.as_view(), name='isotope-matches'),
    path('', include(router.urls)),

    # Automatically generated views
    *utils.get_model_urls('resources', endpoint, 
        exclude=['site', 'metal_analysis', 'metalwork', 'boat', 'lnhouses']),

    *utils.get_model_urls('resources', f'{endpoint}', exclude=['site', 'metal_analysis', 'metalwork', 'boat', 'lnhouses', 'radiocarbon']),
    *documentation
]