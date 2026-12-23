import re
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db import transaction
from django.db.models import Count, F, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from accounts.models import Account, Profile
from platform_admin.models import (
    GeoPhysicalData,
    Historical,
    MarketSector,
    MarketSectorBulkData,
)
from search_data.models import SearchData
from utility.models import City, Clan, Country, GeoPoliticalZone, State, SubClan, Tribe
from utility.territory_codes import build_clan_node_prefix, resolve_state

from .forms_lga import LocalGovernmentForm
from .views_clans import invalidate_clan_caches, is_platform_admin


INCOMPLETE_LGA_Q = (
    Q(state__isnull=True)
    | Q(geo_political_zone__isnull=True)
    | Q(country__isnull=True)
    | (
        Q(state__geo_political_zone__isnull=False)
        & ~Q(geo_political_zone=F('state__geo_political_zone'))
    )
)

NAME_ANOMALY_PATTERN = re.compile(r'^(?:l[a-z]|[a-z])')


def can_user_manage_lga(user, city=None):
    """
    Returns True if user can create or edit Local Government Areas (City).
    Platform admins, editors, and data agents can complete/edit LGAs;
    regular users can edit LGAs they manage (directly, via State, or via Clan).
    """
    if not user or not user.is_authenticated:
        return False
    if is_platform_admin(user) or getattr(user, 'is_editor', False) or getattr(user, 'is_data_agent', False):
        return True
    if city and hasattr(user, 'account_profile'):
        profile = user.account_profile
        if city.managers.filter(pk=profile.pk).exists():
            return True
        if city.state_id and city.state.managers.filter(pk=profile.pk).exists():
            return True
        if city.clan_cities.filter(managers=profile, is_deleted=False).exists():
            return True
    return False


def invalidate_lga_caches(state_ids=None):
    """Invalidate LGA KPIs and dropdown caches alongside Clan/State caches."""
    keys = [
        'kpi_total_lgas',
        'kpi_incomplete_lgas',
        'kpi_complete_lgas',
        'kpi_no_clans_lgas',
        'kpi_archived_lgas',
    ]
    if state_ids:
        target_ids = [sid for sid in state_ids if sid]
    else:
        target_ids = list(State.objects.values_list('id', flat=True))
    keys.extend(f'dropdown_cities_state_{sid}' for sid in target_ids)
    cache.delete_many(keys)
    invalidate_clan_caches()


def get_lga_quality_issues(city):
    """Return a list of structured quality-issue dicts for an LGA row."""
    issues = []
    if not city.state_id:
        issues.append({'code': 'missing_state', 'label': 'Missing State', 'severity': 'danger'})
    if not city.geo_political_zone_id:
        issues.append({'code': 'missing_zone', 'label': 'Missing Geo-Zone', 'severity': 'warning'})
    if (
        city.state_id
        and city.state
        and city.state.geo_political_zone_id
        and city.geo_political_zone_id
        and city.state.geo_political_zone_id != city.geo_political_zone_id
    ):
        issues.append({'code': 'zone_mismatch', 'label': 'Zone != State Zone', 'severity': 'warning'})
    if not city.country_id:
        issues.append({'code': 'missing_country', 'label': 'Missing Country', 'severity': 'warning'})
    name = (city.name or '').strip()
    if name and (
        NAME_ANOMALY_PATTERN.match(name)
        or ' -' in name
        or '- ' in name
        or '  ' in name
        or not name
    ):
        issues.append({'code': 'name_format', 'label': 'Check Spelling / Case', 'severity': 'info'})
    return issues


def _has_name_anomaly(city):
    name = (city.name or '').strip()
    return bool(not name or NAME_ANOMALY_PATTERN.match(name) or ' -' in name or '- ' in name or '  ' in name)


def _sync_lga_children(city, old_state_id=None, sync_relations=True, recalc_node_ids=False):
    """
    Propagate updated State / Geo-Political Zone / Country from an edited LGA
    to linked Clans, SubClans, and Territorial Observation records without deleting data.
    """
    if not sync_relations and not recalc_node_ids:
        return 0

    updated_clans = 0
    target_state = city.state
    target_zone = city.geo_political_zone or (target_state.geo_political_zone if target_state else None)
    target_country = city.country or (target_state.country if target_state else None)

    clans = list(
        Clan.objects.filter(city=city, is_deleted=False).select_related('state', 'geo_political_zone', 'country')
    )

    if sync_relations and target_state:
        clans_to_save = []
        for clan in clans:
            changed_fields = []
            if clan.state_id != target_state.id and (clan.state_id is None or clan.state_id == old_state_id):
                clan.state = target_state
                changed_fields.append('state')
            if target_zone and clan.geo_political_zone_id != target_zone.id and (
                clan.geo_political_zone_id is None or clan.state_id == target_state.id
            ):
                clan.geo_political_zone = target_zone
                changed_fields.append('geo_political_zone')
            if target_country and not clan.country_id:
                clan.country = target_country
                changed_fields.append('country')
            if changed_fields:
                clans_to_save.append(clan)
        if clans_to_save:
            Clan.objects.bulk_update(clans_to_save, ['state', 'geo_political_zone', 'country'], batch_size=200)
            updated_clans = len(clans_to_save)

        # Keep SubClan state / geo-zone / country aligned with LGA when missing or previously equal to old_state_id
        subclan_filter = Q(city=city, is_deleted=False)
        if old_state_id:
            state_sync_q = Q(state__isnull=True) | Q(state_id=old_state_id)
        else:
            state_sync_q = Q(state__isnull=True)
        subclan_updates = {'state': target_state}
        if target_zone:
            subclan_updates['geo_political_zone'] = target_zone
        if target_country:
            subclan_updates['country'] = target_country
        SubClan.objects.filter(subclan_filter & state_sync_q).update(**subclan_updates)

        # Sync observation records bound to this City when their state is missing or matched old_state_id
        for model_cls in (MarketSector, Historical, GeoPhysicalData):
            obs_updates = {'state': target_state}
            if target_zone:
                obs_updates['geo_political_zone'] = target_zone
            model_cls.objects.filter(city=city, is_deleted=False).filter(state_sync_q).update(**obs_updates)

    if recalc_node_ids and target_state:
        clans_for_nid = list(
            Clan.objects.filter(city=city, is_deleted=False).select_related('state', 'geo_political_zone', 'country')
        )
        for clan in clans_for_nid:
            old_prefix = clan.node_id
            seq = clan.state_number or 1
            prefix = build_clan_node_prefix(
                clan.country or target_country,
                clan.geo_political_zone or target_zone,
                target_state,
                city,
            )
            new_clan_nid = f"{prefix}{seq:03d}"
            if old_prefix != new_clan_nid:
                Clan.objects.filter(pk=clan.pk).update(node_id=new_clan_nid)
                if old_prefix:
                    child_nodes = list(SubClan.objects.filter(clan=clan, node_id__startswith=f"{old_prefix}/"))
                    for sc in child_nodes:
                        sc.node_id = new_clan_nid + sc.node_id[len(old_prefix):]
                    if child_nodes:
                        SubClan.objects.bulk_update(child_nodes, ['node_id'], batch_size=200)

    return updated_clans


@login_required
def lga_list_view(request):
    """
    Directory & editor for all Local Government Areas (City records),
    surfacing incomplete records (missing State, missing Geo-Zone, zone mismatches,
    formatting anomalies, or LGAs without Clans) for quick remediation.
    """
    query = request.GET.get('q', '').strip()
    state_param = request.GET.get('state', '').strip()
    geo_zone_id = request.GET.get('geo_zone', '').strip()
    status_filter = request.GET.get('status', 'all').strip().lower() or 'all'
    page = request.GET.get('page', 1)

    admin_user = is_platform_admin(request.user)
    can_manage = can_user_manage_lga(request.user)

    # KPI Counts
    total_lgas_count = cache.get_or_set(
        'kpi_total_lgas',
        lambda: City.objects.filter(is_deleted=False).count(),
        300,
    )
    incomplete_lgas_count = cache.get_or_set(
        'kpi_incomplete_lgas',
        lambda: City.objects.filter(is_deleted=False).filter(INCOMPLETE_LGA_Q).count(),
        300,
    )
    complete_lgas_count = max(0, total_lgas_count - incomplete_lgas_count)
    no_clans_lgas_count = cache.get_or_set(
        'kpi_no_clans_lgas',
        lambda: City.objects.filter(is_deleted=False)
        .annotate(_clans_cnt=Count('clan_cities', filter=Q(clan_cities__is_deleted=False), distinct=True))
        .filter(_clans_cnt=0)
        .count(),
        300,
    )
    archived_lgas_count = cache.get_or_set(
        'kpi_archived_lgas',
        lambda: City.objects.filter(is_deleted=True).count(),
        300,
    )

    # Base queryset
    if status_filter == 'archived':
        cities_qs = City.objects.filter(is_deleted=True)
    else:
        cities_qs = City.objects.filter(is_deleted=False)

    cities_qs = cities_qs.select_related(
        'state__geo_political_zone',
        'geo_political_zone',
        'country',
        'tribe',
    ).prefetch_related('managers__user').annotate(
        clans_count=Count('clan_cities', filter=Q(clan_cities__is_deleted=False), distinct=True),
        subclans_count=Count('subclan', filter=Q(subclan__is_deleted=False), distinct=True),
    )

    # Completeness / status filter
    if status_filter == 'incomplete':
        cities_qs = cities_qs.filter(INCOMPLETE_LGA_Q)
    elif status_filter == 'complete':
        cities_qs = cities_qs.exclude(INCOMPLETE_LGA_Q)
    elif status_filter == 'no_clans':
        cities_qs = cities_qs.filter(clans_count=0)

    # Filter by State (supports 'unassigned'/'none', state ID, or state name)
    selected_state = None
    filter_unassigned_state = False
    if state_param:
        if state_param.lower() in ('none', 'unassigned', 'missing'):
            filter_unassigned_state = True
            cities_qs = cities_qs.filter(state__isnull=True)
        else:
            selected_state = resolve_state(state_param)
            if selected_state:
                cities_qs = cities_qs.filter(state_id=selected_state.id)
            else:
                cities_qs = cities_qs.none()

    # Filter by Geo-Political Zone
    selected_geo_zone = None
    if geo_zone_id:
        try:
            selected_geo_zone = GeoPoliticalZone.objects.filter(id=int(geo_zone_id), is_deleted=False).first()
            if selected_geo_zone:
                cities_qs = cities_qs.filter(geo_political_zone_id=selected_geo_zone.id)
        except (ValueError, TypeError):
            pass

    # Search filter
    if query:
        st_match = resolve_state(query)
        q_filter = (
            Q(name__icontains=query)
            | Q(state__name__icontains=query)
            | Q(geo_political_zone__name__icontains=query)
            | Q(tribe__name__icontains=query)
        )
        if query.isdigit():
            q_filter |= Q(id=int(query))
        if st_match:
            q_filter |= Q(state_id=st_match.id)
        cities_qs = cities_qs.filter(q_filter)

    cities_qs = cities_qs.order_by('state__name', 'name')

    # Formatting filter evaluates Python-level casing/punctuation heuristics cleanly
    if status_filter == 'formatting':
        formatted_list = [c for c in cities_qs if _has_name_anomaly(c)]
        for c in formatted_list:
            c.quality_issues = get_lga_quality_issues(c)
        paginator = Paginator(formatted_list, 40)
    else:
        paginator = Paginator(cities_qs, 40)

    try:
        page_obj = paginator.page(page)
    except PageNotAnInteger:
        page_obj = paginator.page(1)
    except EmptyPage:
        page_obj = paginator.page(paginator.num_pages)

    if status_filter != 'formatting':
        for c in page_obj.object_list:
            c.quality_issues = get_lga_quality_issues(c)

    # Dropdown & Coverage Metadata
    all_states = list(
        State.objects.filter(is_deleted=False)
        .select_related('geo_political_zone')
        .annotate(lgas_count=Count('city_states', filter=Q(city_states__is_deleted=False), distinct=True))
        .order_by('name')
    )
    all_geo_zones = list(GeoPoliticalZone.objects.filter(is_deleted=False).order_by('name'))
    all_tribes = list(Tribe.objects.filter(is_deleted=False).order_by('name'))
    all_countries = list(Country.objects.filter(is_deleted=False).order_by('name'))

    unassigned_state_count = City.objects.filter(is_deleted=False, state__isnull=True).count()
    low_coverage_states = [s for s in all_states if s.lgas_count < 8]

    lga_form = LocalGovernmentForm(initial={'state': selected_state} if selected_state else None)

    context = {
        'page_obj': page_obj,
        'lgas': page_obj.object_list,
        'query': query,
        'state_param': state_param,
        'selected_state': selected_state,
        'filter_unassigned_state': filter_unassigned_state,
        'geo_zone_id': geo_zone_id,
        'selected_geo_zone': selected_geo_zone,
        'status_filter': status_filter,
        'total_lgas_count': total_lgas_count,
        'complete_lgas_count': complete_lgas_count,
        'incomplete_lgas_count': incomplete_lgas_count,
        'no_clans_lgas_count': no_clans_lgas_count,
        'archived_lgas_count': archived_lgas_count,
        'unassigned_state_count': unassigned_state_count,
        'filtered_lgas_count': paginator.count,
        'low_coverage_states': low_coverage_states,
        'all_states': all_states,
        'all_geo_zones': all_geo_zones,
        'all_tribes': all_tribes,
        'all_countries': all_countries,
        'lga_form': lga_form,
        'is_admin': admin_user,
        'can_manage': can_manage,
    }
    return render(request, 'platform_admin/lgas/lga_list.html', context)


@login_required
def lga_detail_view(request, pk):
    """Detailed view & workspace for a single Local Government Area (City)."""
    city = get_object_or_404(
        City.objects.select_related('state__geo_political_zone', 'geo_political_zone', 'country', 'tribe'),
        id=pk,
    )
    is_admin = is_platform_admin(request.user)
    can_manage = can_user_manage_lga(request.user, city)
    issues = get_lga_quality_issues(city)

    clans_in_lga = list(
        Clan.objects.filter(city=city, is_deleted=False)
        .select_related('state', 'geo_political_zone')
        .annotate(subclans_count=Count('subclan', filter=Q(subclan__is_deleted=False), distinct=True))
        .order_by('name')
    )
    subclans_count = SubClan.objects.filter(Q(city=city) | Q(clan__city=city), is_deleted=False).count()
    historical_count = Historical.my_objects.filter(city=city).count()
    market_count = MarketSector.my_objects.filter(city=city).count()
    geo_count = GeoPhysicalData.my_objects.filter(city=city).count()

    assigned_managers = city.managers.all().select_related('user').order_by('user__first_name', 'user__username')
    users = cache.get_or_set(
        'dashboard_all_users_list',
        lambda: list(
            Account.objects.filter(is_active=True)
            .select_related('account_profile')
            .only('id', 'first_name', 'last_name', 'username', 'email', 'account_profile__id')
            .order_by('first_name', 'username')
        ),
        300,
    )

    # Clans without an LGA assigned (either in the same state or completely unassigned) for quick linking
    assignable_clans_q = Q(city__isnull=True)
    if city.state_id:
        assignable_clans_q &= Q(state_id=city.state_id) | Q(state__isnull=True)
    unassigned_clans = list(
        Clan.objects.filter(assignable_clans_q, is_deleted=False)
        .select_related('state')
        .only('id', 'name', 'node_id', 'state__name')
        .order_by('name')[:250]
    )

    # Target LGAs for safe reassign/merge (preferring same state first)
    merge_targets_qs = City.objects.filter(is_deleted=False).exclude(pk=city.pk).select_related('state')
    if city.state_id:
        merge_targets = list(merge_targets_qs.filter(state_id=city.state_id).order_by('name')) + list(
            merge_targets_qs.exclude(state_id=city.state_id).order_by('state__name', 'name')[:150]
        )
    else:
        merge_targets = list(merge_targets_qs.order_by('state__name', 'name')[:300])

    all_states = list(State.objects.filter(is_deleted=False).select_related('geo_political_zone').order_by('name'))
    all_geo_zones = list(GeoPoliticalZone.objects.filter(is_deleted=False).order_by('name'))
    all_tribes = list(Tribe.objects.filter(is_deleted=False).order_by('name'))
    all_countries = list(Country.objects.filter(is_deleted=False).order_by('name'))

    lga_edit_form = LocalGovernmentForm(instance=city)

    context = {
        'lga': city,
        'quality_issues': issues,
        'is_admin': is_admin,
        'can_manage': can_manage,
        'clans_in_lga': clans_in_lga,
        'clans_count': len(clans_in_lga),
        'subclans_count': subclans_count,
        'historical_count': historical_count,
        'market_count': market_count,
        'geo_count': geo_count,
        'assigned_managers': assigned_managers,
        'users': users,
        'unassigned_clans': unassigned_clans,
        'merge_targets': merge_targets,
        'all_states': all_states,
        'all_geo_zones': all_geo_zones,
        'all_tribes': all_tribes,
        'all_countries': all_countries,
        'lga_edit_form': lga_edit_form,
    }
    return render(request, 'platform_admin/lgas/lga_detail.html', context)


@login_required
def lga_create_view(request):
    """Create one LGA or multiple missing LGAs under a State."""
    next_url = request.POST.get('next', '').strip()
    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'

    if not can_user_manage_lga(request.user):
        msg = "You do not have permission to create Local Governments."
        if is_ajax:
            return JsonResponse({'status': 'error', 'message': msg}, status=403)
        messages.error(request, msg)
        return redirect(next_url or 'platform_admin:lga-list')

    if request.method == 'POST':
        bulk_names_raw = request.POST.get('bulk_names', '').strip()
        if bulk_names_raw:
            state_id = request.POST.get('state')
            state = State.objects.filter(id=state_id, is_deleted=False).first() if state_id else None
            geo_zone_id = request.POST.get('geo_political_zone')
            geo_zone = (
                GeoPoliticalZone.objects.filter(id=geo_zone_id, is_deleted=False).first()
                if geo_zone_id
                else (state.geo_political_zone if state else None)
            )
            country_id = request.POST.get('country')
            country = (
                Country.objects.filter(id=country_id, is_deleted=False).first()
                if country_id
                else ((state.country if state else None) or Country.my_objects.first() or Country.objects.first())
            )
            tribe_id = request.POST.get('tribe')
            tribe = Tribe.objects.filter(id=tribe_id, is_deleted=False).first() if tribe_id else None

            raw_items = [item.strip() for chunk in bulk_names_raw.splitlines() for item in chunk.split(',')]
            names = [' '.join(item.split()) for item in raw_items if item.strip()]
            created_names = []
            skipped_names = []

            with transaction.atomic():
                for item_name in names:
                    dup_qs = City.objects.filter(name__iexact=item_name, is_deleted=False)
                    dup_qs = dup_qs.filter(state=state) if state else dup_qs.filter(state__isnull=True)
                    if dup_qs.exists():
                        skipped_names.append(item_name)
                        continue
                    city = City.objects.create(
                        name=item_name,
                        state=state,
                        geo_political_zone=geo_zone,
                        country=country,
                        tribe=tribe,
                    )
                    if not is_platform_admin(request.user) and hasattr(request.user, 'account_profile'):
                        city.managers.add(request.user.account_profile)
                    created_names.append(city.name)

            invalidate_lga_caches([state.id] if state else None)
            summary = f"Added {len(created_names)} Local Government(s)"
            if state:
                summary += f" in {state.name}"
            if skipped_names:
                summary += f" ({len(skipped_names)} existing skipped: {', '.join(skipped_names[:5])})"
            summary += "."
            if is_ajax:
                return JsonResponse({'status': 'success', 'message': summary, 'created': created_names, 'skipped': skipped_names})
            messages.success(request, summary)
            return redirect(next_url or 'platform_admin:lga-list')

        form = LocalGovernmentForm(request.POST)
        if form.is_valid():
            city = form.save()
            if not is_platform_admin(request.user) and hasattr(request.user, 'account_profile'):
                city.managers.add(request.user.account_profile)
            invalidate_lga_caches([city.state_id] if city.state_id else None)
            msg = f"Local Government '{city.name}' created successfully."
            if is_ajax:
                return JsonResponse({'status': 'success', 'message': msg, 'id': city.id, 'name': city.name})
            messages.success(request, msg)
            return redirect(next_url or reverse('platform_admin:lga-detail', kwargs={'pk': city.pk}))
        else:
            errors = ' '.join(f"{f}: {', '.join(e)}" for f, e in form.errors.items())
            if is_ajax:
                return JsonResponse({'status': 'error', 'message': errors, 'errors': form.errors}, status=400)
            messages.error(request, f"Failed to create Local Government. {errors}")

    return redirect(next_url or 'platform_admin:lga-list')


@login_required
def lga_edit_view(request, pk):
    """Edit an existing Local Government Area (City) and optionally sync linked records."""
    city = get_object_or_404(City, id=pk)
    next_url = (request.POST.get('next') or request.GET.get('next') or '').strip()
    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'

    if not can_user_manage_lga(request.user, city):
        msg = f"You do not have permission to edit '{city.name}'."
        if is_ajax:
            return JsonResponse({'status': 'error', 'message': msg}, status=403)
        messages.error(request, msg)
        return redirect(next_url or reverse('platform_admin:lga-detail', kwargs={'pk': city.pk}))

    if request.method == 'POST':
        old_state_id = city.state_id
        form = LocalGovernmentForm(request.POST, instance=city)
        if form.is_valid():
            sync_relations = request.POST.get('sync_relations', 'on') in ('on', 'true', '1', True)
            recalc_node_ids = request.POST.get('recalc_node_ids', '') in ('on', 'true', '1', True)

            with transaction.atomic():
                city = form.save()
                _sync_lga_children(
                    city,
                    old_state_id=old_state_id,
                    sync_relations=sync_relations,
                    recalc_node_ids=recalc_node_ids,
                )

            affected_states = [sid for sid in (old_state_id, city.state_id) if sid]
            invalidate_lga_caches(affected_states or None)
            msg = f"Local Government '{city.name}' updated successfully."
            if is_ajax:
                return JsonResponse({
                    'status': 'success',
                    'message': msg,
                    'id': city.id,
                    'name': city.name,
                    'state_id': city.state_id,
                    'state_name': city.state.name if city.state else '',
                })
            messages.success(request, msg)
            return redirect(next_url or reverse('platform_admin:lga-detail', kwargs={'pk': city.pk}))
        else:
            errors = ' '.join(f"{f}: {', '.join(e)}" for f, e in form.errors.items())
            if is_ajax:
                return JsonResponse({'status': 'error', 'message': errors, 'errors': form.errors}, status=400)
            messages.error(request, f"Error updating Local Government. {errors}")
            return redirect(next_url or reverse('platform_admin:lga-detail', kwargs={'pk': city.pk}))

    form = LocalGovernmentForm(instance=city)
    return render(
        request,
        'platform_admin/lgas/lga_edit.html',
        {
            'lga': city,
            'form': form,
            'next_url': next_url,
            'is_admin': is_platform_admin(request.user),
        },
    )


@login_required
def lga_bulk_update_view(request):
    """Bulk-assign State & Geo-Political Zone to selected incomplete LGAs."""
    next_url = request.POST.get('next', '').strip()
    if request.method != 'POST':
        return redirect('platform_admin:lga-list')

    if not can_user_manage_lga(request.user):
        messages.error(request, "You do not have permission to bulk update Local Governments.")
        return redirect(next_url or 'platform_admin:lga-list')

    city_ids = request.POST.getlist('city_ids')
    state_id = request.POST.get('target_state')
    sync_relations = request.POST.get('sync_relations', 'on') in ('on', 'true', '1', True)

    if not city_ids or not state_id:
        messages.error(request, "Select at least one Local Government and a target State.")
        return redirect(next_url or 'platform_admin:lga-list')

    target_state = get_object_or_404(State, id=state_id, is_deleted=False)
    target_zone = target_state.geo_political_zone
    target_country = target_state.country or Country.my_objects.first() or Country.objects.first()

    cities = list(City.objects.filter(id__in=city_ids))
    affected_states = {target_state.id}
    updated_count = 0

    with transaction.atomic():
        for city in cities:
            old_state_id = city.state_id
            if old_state_id:
                affected_states.add(old_state_id)
            city.state = target_state
            if target_zone:
                city.geo_political_zone = target_zone
            if not city.country_id and target_country:
                city.country = target_country
            city.save(update_fields=['state', 'geo_political_zone', 'country', 'last_updated'])
            _sync_lga_children(city, old_state_id=old_state_id, sync_relations=sync_relations)
            updated_count += 1

    invalidate_lga_caches(list(affected_states))
    messages.success(request, f"Assigned {updated_count} Local Government(s) to {target_state.name} State.")
    return redirect(next_url or 'platform_admin:lga-list')


@login_required
def lga_archive_view(request, pk):
    """Soft-archive an LGA without deleting any data."""
    city = get_object_or_404(City, id=pk)
    next_url = (request.POST.get('next') or '').strip()

    if not is_platform_admin(request.user):
        messages.error(request, "Only platform administrators can archive Local Governments.")
        return redirect(next_url or reverse('platform_admin:lga-detail', kwargs={'pk': city.pk}))

    if request.method == 'POST':
        city.is_deleted = True
        city.save(update_fields=['is_deleted', 'last_updated'])
        invalidate_lga_caches([city.state_id] if city.state_id else None)
        messages.info(request, f"Local Government '{city.name}' has been archived (no data deleted; recoverable from Archived tab).")
        lga_detail_url = reverse('platform_admin:lga-detail', kwargs={'pk': city.pk})
        if next_url and lga_detail_url not in next_url:
            return redirect(next_url)
        return redirect('platform_admin:lga-list')

    return redirect(next_url or reverse('platform_admin:lga-detail', kwargs={'pk': city.pk}))


@login_required
def lga_restore_view(request, pk):
    """Restore a previously archived LGA."""
    city = get_object_or_404(City, id=pk)
    next_url = (request.POST.get('next') or '').strip()

    if not is_platform_admin(request.user):
        messages.error(request, "Only platform administrators can restore archived Local Governments.")
        return redirect(next_url or 'platform_admin:lga-list')

    if request.method == 'POST':
        city.is_deleted = False
        city.save(update_fields=['is_deleted', 'last_updated'])
        invalidate_lga_caches([city.state_id] if city.state_id else None)
        messages.success(request, f"Local Government '{city.name}' restored.")

    return redirect(next_url or reverse('platform_admin:lga-detail', kwargs={'pk': city.pk}))


@login_required
def lga_grant_access_view(request, pk):
    """Authorize a user to manage this LGA and its child Clans."""
    city = get_object_or_404(City, id=pk, is_deleted=False)
    next_url = request.POST.get('next', '').strip()

    if not is_platform_admin(request.user):
        messages.error(request, "Only administrators can delegate LGA access.")
        return redirect(next_url or reverse('platform_admin:lga-detail', kwargs={'pk': city.pk}))

    if request.method == 'POST':
        profile_id = request.POST.get('profile_id')
        profile = Profile.objects.filter(id=profile_id).first() or Profile.objects.filter(user_id=profile_id).first()
        if not profile:
            user_obj = Account.objects.filter(id=profile_id).first()
            if user_obj:
                profile, _ = Profile.objects.get_or_create(user=user_obj)
        if not profile:
            messages.error(request, "Selected user profile was not found.")
            return redirect(next_url or reverse('platform_admin:lga-detail', kwargs={'pk': city.pk}))

        city.managers.add(profile)
        if not profile.user.is_data_agent:
            profile.user.is_data_agent = True
            profile.user.save(update_fields=['is_data_agent'])
        messages.success(
            request,
            f"Granted LGA management access for '{city.name}' to {profile.user.first_name or profile.user.username}.",
        )

    return redirect(next_url or reverse('platform_admin:lga-detail', kwargs={'pk': city.pk}))


@login_required
def lga_revoke_access_view(request, pk, profile_id):
    """Revoke a user's manager access for this LGA."""
    city = get_object_or_404(City, id=pk, is_deleted=False)
    if not is_platform_admin(request.user):
        messages.error(request, "Only administrators can revoke LGA access.")
        return redirect('platform_admin:lga-detail', pk=city.pk)

    profile = get_object_or_404(Profile, id=profile_id)
    city.managers.remove(profile)
    messages.info(
        request,
        f"Revoked LGA management access for '{city.name}' from {profile.user.first_name or profile.user.username}.",
    )
    return redirect('platform_admin:lga-detail', pk=city.pk)


@login_required
def lga_assign_clan_view(request, pk):
    """Link an existing Clan (and backfill its SubClans' city) to this LGA."""
    city = get_object_or_404(City, id=pk, is_deleted=False)
    next_url = request.POST.get('next', '').strip()

    if not can_user_manage_lga(request.user, city):
        messages.error(request, "You do not have permission to assign Clans to this LGA.")
        return redirect(next_url or reverse('platform_admin:lga-detail', kwargs={'pk': city.pk}))

    if request.method == 'POST':
        clan_id = request.POST.get('clan_id')
        clan = get_object_or_404(Clan, id=clan_id, is_deleted=False)
        with transaction.atomic():
            clan.city = city
            fields = ['city']
            if city.state and not clan.state_id:
                clan.state = city.state
                fields.append('state')
            if city.geo_political_zone and not clan.geo_political_zone_id:
                clan.geo_political_zone = city.geo_political_zone
                fields.append('geo_political_zone')
            clan.save(update_fields=fields)

            sub_updates = {'city': city}
            if city.state:
                SubClan.objects.filter(clan=clan, city__isnull=True, is_deleted=False).update(**sub_updates)
                SubClan.objects.filter(clan=clan, state__isnull=True, is_deleted=False).update(
                    state=city.state,
                    geo_political_zone=city.geo_political_zone or clan.geo_political_zone,
                )

        invalidate_lga_caches([city.state_id, clan.state_id])
        messages.success(request, f"Clan '{clan.name}' linked to {city.name} LGA.")

    return redirect(next_url or reverse('platform_admin:lga-detail', kwargs={'pk': city.pk}))


@login_required
def lga_merge_view(request, pk):
    """
    Safely reassign all linked records (Clans, SubClans, Observations, Profiles)
    from a duplicate/misspelled LGA into another target LGA without deleting any data.
    """
    source_city = get_object_or_404(City, id=pk)
    if not is_platform_admin(request.user):
        messages.error(request, "Only platform administrators can merge/reassign LGAs.")
        return redirect('platform_admin:lga-detail', pk=source_city.pk)

    if request.method == 'POST':
        target_id = request.POST.get('target_city_id')
        archive_source = request.POST.get('archive_source') in ('on', 'true', '1', True)
        if not target_id or str(target_id) == str(source_city.pk):
            messages.error(request, "Please select a valid different target LGA.")
            return redirect('platform_admin:lga-detail', pk=source_city.pk)

        target_city = get_object_or_404(City, id=target_id, is_deleted=False)
        with transaction.atomic():
            clan_updates = {'city': target_city}
            if target_city.state:
                clan_updates['state'] = target_city.state
            if target_city.geo_political_zone:
                clan_updates['geo_political_zone'] = target_city.geo_political_zone
            moved_clans = Clan.objects.filter(city=source_city).update(**clan_updates)
            SubClan.objects.filter(city=source_city).update(**clan_updates)

            for model_cls in (MarketSector, Historical, GeoPhysicalData, SearchData):
                model_cls.objects.filter(city=source_city).update(**clan_updates)

            market_bulk_updates = {'city': target_city}
            if target_city.state:
                market_bulk_updates['state'] = target_city.state
            MarketSectorBulkData.objects.filter(city=source_city).update(**market_bulk_updates)
            Profile.objects.filter(city=source_city).update(city=target_city)

            for mgr in source_city.managers.all():
                target_city.managers.add(mgr)

            if archive_source:
                source_city.is_deleted = True
                source_city.save(update_fields=['is_deleted', 'last_updated'])

        invalidate_lga_caches([source_city.state_id, target_city.state_id])
        messages.success(
            request,
            f"Moved {moved_clans} Clan(s) and all associated records from '{source_city.name}' into '{target_city.name}'.",
        )
        return redirect('platform_admin:lga-detail', pk=target_city.pk)

    return redirect('platform_admin:lga-detail', pk=source_city.pk)
