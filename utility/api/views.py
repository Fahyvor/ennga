import random

from django.db.models import Q
from rest_framework import permissions
from rest_framework import status
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework import generics

from utility.models import (
    GeoPoliticalZone,
    State,
    City,
)
from .serializers import (
    GeoPoliticalZoneSerializer,
    StateSerializer,
    GeoPoliticalZoneDetailSerializer,
    StateDetailSerializer,
    CityManageSerializer,
)
from platform_admin.views_lgas import can_user_manage_lga, invalidate_lga_caches


class CanManageLGAOrReadOnly(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return can_user_manage_lga(request.user)

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        return can_user_manage_lga(request.user, obj)


class GeoPoliticalZoneListAPIView(generics.ListAPIView):
    queryset = GeoPoliticalZone.objects.all()
    serializer_class = GeoPoliticalZoneSerializer
    permission_classes = (permissions.AllowAny,)


class GeoPoliticalZoneDetailAPIView(generics.RetrieveAPIView):
    queryset = GeoPoliticalZone.objects.all()
    serializer_class = GeoPoliticalZoneDetailSerializer
    permission_classes = (permissions.AllowAny,)
    lookup_field = 'id'


class StatesListAPIView(generics.ListAPIView):
    queryset = State.objects.all()
    serializer_class = StateSerializer
    permission_classes = (permissions.AllowAny,)


class StateDetailAPIView(generics.RetrieveAPIView):
    queryset = State.objects.all()
    serializer_class = StateDetailSerializer
    permission_classes = (permissions.AllowAny,)
    lookup_field = 'id'


class CityListCreateAPIView(generics.ListCreateAPIView):
    serializer_class = CityManageSerializer
    permission_classes = (CanManageLGAOrReadOnly,)

    def get_queryset(self):
        qs = City.objects.filter(is_deleted=False).select_related('state', 'geo_political_zone', 'tribe').order_by('state__name', 'name')
        state_id = self.request.query_params.get('state')
        incomplete = self.request.query_params.get('incomplete')
        q = (self.request.query_params.get('q') or '').strip()
        if state_id:
            if state_id.lower() in ('none', 'unassigned'):
                qs = qs.filter(state__isnull=True)
            else:
                qs = qs.filter(state_id=state_id)
        if incomplete in ('true', '1'):
            qs = qs.filter(Q(state__isnull=True) | Q(geo_political_zone__isnull=True) | Q(country__isnull=True))
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(state__name__icontains=q))
        return qs

    def perform_create(self, serializer):
        city = serializer.save()
        invalidate_lga_caches([city.state_id] if city.state_id else None)


class CityRetrieveUpdateAPIView(generics.RetrieveUpdateAPIView):
    queryset = City.objects.all().select_related('state', 'geo_political_zone', 'tribe')
    serializer_class = CityManageSerializer
    permission_classes = (CanManageLGAOrReadOnly,)
    lookup_field = 'id'

    def perform_update(self, serializer):
        old_state_id = serializer.instance.state_id
        city = serializer.save()
        invalidate_lga_caches([sid for sid in (old_state_id, city.state_id) if sid] or None)