from django.urls import path
from .views import (
    GeoPoliticalZoneListAPIView,
    GeoPoliticalZoneDetailAPIView,
    StatesListAPIView,
    StateDetailAPIView,
    CityListCreateAPIView,
    CityRetrieveUpdateAPIView,
)

app_name = 'utility_api'

urlpatterns = [
    path('geo-political-zone-list-api-view/', GeoPoliticalZoneListAPIView.as_view(),),
    path('geo-political-zone-detail-api-view/<int:id>/', GeoPoliticalZoneDetailAPIView.as_view(),),
    path('states-list-api-view/', StatesListAPIView.as_view(),),
    path('states-detail-api-view/<int:id>/', StateDetailAPIView.as_view(),),
    path('lgas/', CityListCreateAPIView.as_view(), name='lga-list-create'),
    path('lgas/<int:id>/', CityRetrieveUpdateAPIView.as_view(), name='lga-detail-update'),
    path('cities/', CityListCreateAPIView.as_view(), name='city-list-create'),
    path('cities/<int:id>/', CityRetrieveUpdateAPIView.as_view(), name='city-detail-update'),
]
