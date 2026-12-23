import random
import string
from rest_framework import serializers
from utility.models import (
    Country,
    Tribe,
    GeoPoliticalZone,
    State,
    City,
    Clan,
    SubClan,
    TerritorialInfrastructure
)

class CountrySerializer(serializers.ModelSerializer):
    class Meta:
        model = Country
        fields = "__all__"


class TribeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tribe
        fields = "__all__"


class ClanSerializer(serializers.ModelSerializer):
    class Meta:
        model = Clan
        fields = ["id", "name", "code", "node_id"]


class CitySerializer(serializers.ModelSerializer):
    clan_cities = ClanSerializer(many=True, read_only=True)
    class Meta:
        model = City
        fields = ["id", "name", "clan_cities"]


class CityManageSerializer(serializers.ModelSerializer):
    state_name = serializers.CharField(source='state.name', read_only=True)
    geo_political_zone_name = serializers.CharField(source='geo_political_zone.name', read_only=True)
    tribe_name = serializers.CharField(source='tribe.name', read_only=True)

    class Meta:
        model = City
        fields = [
            "id",
            "name",
            "state",
            "state_name",
            "geo_political_zone",
            "geo_political_zone_name",
            "tribe",
            "tribe_name",
            "country",
            "is_deleted",
        ]

    def validate_name(self, value):
        cleaned = ' '.join((value or '').strip().split())
        if not cleaned:
            raise serializers.ValidationError("Local Government name is required.")
        return cleaned

    def validate(self, attrs):
        name = attrs.get('name', getattr(self.instance, 'name', None))
        state = attrs.get('state', getattr(self.instance, 'state', None))
        if name:
            dup_qs = City.objects.filter(name__iexact=name, is_deleted=False)
            dup_qs = dup_qs.filter(state=state) if state else dup_qs.filter(state__isnull=True)
            if self.instance:
                dup_qs = dup_qs.exclude(pk=self.instance.pk)
            if dup_qs.exists():
                raise serializers.ValidationError({"name": "This Local Government already exists in the selected State."})
        if state:
            if not attrs.get('geo_political_zone') and state.geo_political_zone:
                attrs['geo_political_zone'] = state.geo_political_zone
            if not attrs.get('country') and state.country:
                attrs['country'] = state.country
        return attrs


class StateSerializer(serializers.ModelSerializer):
    city_states = CitySerializer(many=True, read_only=True)
    class Meta:
        model = State
        fields = ["id", "name", "city_states"]


class GeoPoliticalZoneSerializer(serializers.ModelSerializer):
    state_geo_political_zones = StateSerializer(many=True, read_only=True)
    class Meta:
        model = GeoPoliticalZone
        fields = ["id", "country", "name", "state_geo_political_zones"]


class TerritorialInfrastructureSerializer(serializers.ModelSerializer):
    infrastructure_type_display = serializers.CharField(source='get_infrastructure_type_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    side_of_road_display = serializers.CharField(source='get_side_of_road_display', read_only=True)
    clan_name = serializers.CharField(source='clan.name', read_only=True)
    subclan_name = serializers.CharField(source='subclan.name', read_only=True)

    class Meta:
        model = TerritorialInfrastructure
        fields = "__all__"


class SubClanSerializer(serializers.ModelSerializer):
    parent_road_name = serializers.CharField(source='parent_road.name', read_only=True)
    node_type_display = serializers.CharField(source='get_node_type_display', read_only=True)
    road_surface_display = serializers.CharField(source='get_road_surface_display', read_only=True)
    road_condition_display = serializers.CharField(source='get_road_condition_display', read_only=True)
    total_infrastructures = serializers.IntegerField(read_only=True)
    infrastructures = TerritorialInfrastructureSerializer(many=True, read_only=True)

    class Meta:
        model = SubClan
        fields = "__all__"


class GeoPoliticalZoneDetailSerializer(serializers.ModelSerializer):
    country = CountrySerializer(read_only=True)
    class Meta:
        model = GeoPoliticalZone
        fields = "__all__"


class StateDetailSerializer(serializers.ModelSerializer):
    country = CountrySerializer(read_only=True)
    geo_political_zone = GeoPoliticalZoneSerializer(read_only=True)
    class Meta:
        model = State
        fields = "__all__"