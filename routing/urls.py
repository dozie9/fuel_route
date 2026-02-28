from django.urls import path
from routing.views import RouteAPIView, CacheStatsView, MapView

urlpatterns = [
    path('route/', RouteAPIView.as_view(), name='route'),
    path('cache/', CacheStatsView.as_view(), name='cache-stats'),

    path('map/', MapView.as_view(), name='map'),
]