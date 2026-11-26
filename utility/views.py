from django.shortcuts import render
from django.core.cache import cache
from django.db.models import Q

from .models import Country, State, City, Clan
from platform_admin.models import MarketSectorSubCategory
from utility.territory_codes import resolve_state


def load_states(request):
    geo_political_zone_id = request.GET.get('geo_political_zone')
    if geo_political_zone_id:
        cache_key = f'dropdown_states_geo_{geo_political_zone_id}'
        states = cache.get_or_set(
            cache_key,
            lambda: list(State.my_objects.filter(geo_political_zone_id=geo_political_zone_id).only('id', 'name').order_by('name')),
            300
        )
    else:
        states = State.objects.none()
    return render(request, 'utility/state_dropdown_list_options.html', {'states': states})


def load_cities(request):
    state_id = request.GET.get('state') or request.GET.get('state_id')
    clan_id = request.GET.get('clan') or request.GET.get('clan_id')
    state = None
    if state_id:
        state = resolve_state(state_id)
    elif clan_id:
        try:
            clan = Clan.objects.filter(id=int(clan_id)).select_related('state', 'city__state').first()
            if clan:
                state = clan.state or (clan.city.state if clan.city else None)
        except (ValueError, TypeError):
            pass

    if state:
        cache_key = f'dropdown_cities_state_{state.id}'
        cities = cache.get_or_set(
            cache_key,
            lambda: list(City.my_objects.filter(state=state).only('id', 'name', 'state_id').order_by('name')),
            300
        )
    else:
        cities = City.objects.none()
    return render(request, 'utility/city_dropdown_list_options.html', {'cities': cities, 'state': state})


def load_clans(request):
    city_id = request.GET.get('city') or request.GET.get('city_id')
    state_id = request.GET.get('state') or request.GET.get('state_id')
    if city_id:
        cache_key = f'dropdown_clans_city_{city_id}'
        clans = cache.get_or_set(
            cache_key,
            lambda: list(Clan.my_objects.filter(city_id=city_id).only('id', 'name', 'code', 'node_id').order_by('name')),
            300
        )
    elif state_id:
        st_obj = resolve_state(state_id)
        if st_obj:
            cache_key = f'dropdown_clans_state_{st_obj.id}'
            clans = cache.get_or_set(
                cache_key,
                lambda: list(Clan.my_objects.filter(
                    Q(state_id=st_obj.id) | Q(city__state_id=st_obj.id)
                ).distinct().only('id', 'name', 'code', 'node_id').order_by('name')),
                300
            )
        else:
            clans = Clan.my_objects.none()
    else:
        clans = Clan.my_objects.all().only('id', 'name', 'code', 'node_id').order_by('name')
    return render(request, 'utility/clan_dropdown_list_options.html', {'clans': clans})


def load_subcategorys(request):
    category_id = request.GET.get('category')
    if category_id:
        cache_key = f'dropdown_subcategories_{category_id}'
        subcategorys = cache.get_or_set(
            cache_key,
            lambda: list(MarketSectorSubCategory.my_objects.filter(category_id=category_id).only('id', 'name').order_by('name')),
            300
        )
    else:
        subcategorys = MarketSectorSubCategory.objects.none()
    return render(request, 'utility/subcategory_dropdown_list_options.html', {'subcategorys': subcategorys})
