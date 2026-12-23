from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.models import Account, Profile
from platform_admin.models import GeoPhysicalData, Historical, MarketSector
from platform_admin.views import dashboard
from platform_admin.views_clans import clan_list_view, road_list_view, subclan_list_view
from platform_admin.views_lgas import lga_detail_view, lga_edit_view, lga_list_view
from utility.models import City, Clan, Country, GeoPoliticalZone, State, SubClan, Tribe
from utility.views import load_cities


class LocalGovernmentManagementTests(TestCase):
    """Tests for Local Government (City) editing, completeness filters, permissions, UI, and API."""

    def _create_account(self, email, username, phone_number, first_name='Test', last_name='User',
                        is_admin=False, is_staff=False, is_superuser=False, is_data_agent=False):
        account = Account(
            email=email,
            username=username,
            first_name=first_name,
            last_name=last_name,
            phone_number=phone_number,
            is_admin=is_admin,
            is_staff=is_staff,
            is_superuser=is_superuser,
            is_data_agent=is_data_agent,
        )
        account.set_password('StrongPassword!987')
        account.save()
        profile, _ = Profile.objects.get_or_create(user=account)
        return account, profile

    def _render_view(self, view_func, url, user, **kwargs):
        request = self.factory.get(url)
        request.user = user
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()
        request._messages = FallbackStorage(request)
        return view_func(request, **kwargs)

    def setUp(self):
        cache.clear()
        self.factory = RequestFactory()
        self.country = Country.objects.create(name='Nigeria')
        self.zone_se = GeoPoliticalZone.objects.create(country=self.country, name='South East')
        self.zone_ss = GeoPoliticalZone.objects.create(country=self.country, name='South South')

        self.state_enugu = State.objects.create(
            country=self.country,
            geo_political_zone=self.zone_se,
            name='Enugu',
        )
        self.state_rivers = State.objects.create(
            country=self.country,
            geo_political_zone=self.zone_ss,
            name='Rivers',
        )
        self.tribe_igbo = Tribe.objects.create(name='Igbo')

        self.admin_user, self.admin_profile = self._create_account(
            email='admin@example.com',
            username='adminuser',
            phone_number='+2348010000001',
            first_name='Admin',
            is_admin=True,
            is_staff=True,
            is_superuser=True,
        )
        self.agent_user, self.agent_profile = self._create_account(
            email='agent@example.com',
            username='agentuser',
            phone_number='+2348010000002',
            first_name='Field',
            last_name='Agent',
            is_data_agent=True,
        )
        self.regular_user, self.regular_profile = self._create_account(
            email='viewer@example.com',
            username='vieweruser',
            phone_number='+2348010000003',
            first_name='Regular',
            last_name='Viewer',
        )

        # Complete LGA
        self.lga_complete = City.objects.create(
            country=self.country,
            geo_political_zone=self.zone_ss,
            state=self.state_rivers,
            name='Obio-Akpor',
        )
        # Incomplete LGAs (missing State)
        self.lga_orphan_1 = City.objects.create(
            country=self.country,
            geo_political_zone=self.zone_se,
            state=None,
            name='Enugu North',
        )
        self.lga_orphan_2 = City.objects.create(
            country=self.country,
            geo_political_zone=self.zone_se,
            state=None,
            name='Nsukka',
        )
        # Lowercase / OCR anomaly LGA
        self.lga_typo = City.objects.create(
            country=self.country,
            geo_political_zone=self.zone_se,
            state=self.state_enugu,
            name='lbeno Test',
        )

    def test_lga_list_and_completeness_filters(self):
        base_url = reverse('platform_admin:lga-list')

        resp = self._render_view(lga_list_view, base_url, self.admin_user)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertIn('Enugu North', html)
        self.assertIn('Obio-Akpor', html)
        self.assertIn('Local Govts (LGAs)', html)

        resp_incomplete = self._render_view(lga_list_view, f'{base_url}?status=incomplete', self.admin_user)
        self.assertEqual(resp_incomplete.status_code, 200)
        inc_html = resp_incomplete.content.decode('utf-8')
        self.assertIn(f'data-id="{self.lga_orphan_1.id}"', inc_html)
        self.assertIn(f'data-id="{self.lga_orphan_2.id}"', inc_html)
        self.assertNotIn(f'data-id="{self.lga_complete.id}"', inc_html)

        resp_unassigned = self._render_view(lga_list_view, f'{base_url}?state=unassigned', self.admin_user)
        self.assertEqual(resp_unassigned.status_code, 200)
        unassigned_html = resp_unassigned.content.decode('utf-8')
        self.assertIn(f'data-id="{self.lga_orphan_1.id}"', unassigned_html)
        self.assertNotIn(f'data-id="{self.lga_complete.id}"', unassigned_html)

        resp_formatting = self._render_view(lga_list_view, f'{base_url}?status=formatting', self.admin_user)
        self.assertEqual(resp_formatting.status_code, 200)
        fmt_html = resp_formatting.content.decode('utf-8')
        self.assertIn(f'data-id="{self.lga_typo.id}"', fmt_html)
        self.assertNotIn(f'data-id="{self.lga_orphan_1.id}"', fmt_html)

    def test_lga_create_single_bulk_and_duplicate_guard(self):
        self.client.force_login(self.admin_user)

        # Single create auto-populates geo_political_zone and country from state
        resp = self.client.post(reverse('platform_admin:lga-create'), {
            'name': 'Enugu South',
            'state': self.state_enugu.id,
            'tribe': self.tribe_igbo.id,
        })
        self.assertEqual(resp.status_code, 302)
        created = City.objects.get(name='Enugu South', state=self.state_enugu)
        self.assertEqual(created.geo_political_zone, self.zone_se)
        self.assertEqual(created.country, self.country)
        self.assertEqual(created.tribe, self.tribe_igbo)

        # Same name in same state is blocked cleanly
        resp_dup = self.client.post(reverse('platform_admin:lga-create'), {
            'name': 'enugu south',
            'state': self.state_enugu.id,
        })
        self.assertEqual(resp_dup.status_code, 302)
        self.assertEqual(City.objects.filter(name__iexact='Enugu South', state=self.state_enugu).count(), 1)

        # Same name in another state is allowed (like Bassa / Surulere)
        resp_cross = self.client.post(reverse('platform_admin:lga-create'), {
            'name': 'Enugu South',
            'state': self.state_rivers.id,
        })
        self.assertEqual(resp_cross.status_code, 302)
        self.assertTrue(City.objects.filter(name='Enugu South', state=self.state_rivers).exists())

        # Bulk add missing LGAs skips duplicates cleanly
        resp_bulk = self.client.post(reverse('platform_admin:lga-create'), {
            'bulk_names': 'Enugu South\nAwgu, Udi',
            'state': self.state_enugu.id,
        })
        self.assertEqual(resp_bulk.status_code, 302)
        self.assertTrue(City.objects.filter(name='Awgu', state=self.state_enugu).exists())
        self.assertTrue(City.objects.filter(name='Udi', state=self.state_enugu).exists())
        self.assertEqual(City.objects.filter(name='Enugu South', state=self.state_enugu).count(), 1)

    def test_lga_edit_syncs_children_and_invalidates_city_dropdown_cache(self):
        # Link a Clan, SubClan, and Historical entry to the incomplete LGA
        clan = Clan.objects.create(name='Coal Camp Clan', city=self.lga_orphan_1, country=self.country)
        subclan = SubClan.objects.create(name='Coal Camp SB', clan=clan, city=self.lga_orphan_1, node_type='SUB_CLAN')
        hist = Historical.objects.create(city=self.lga_orphan_1, clan=clan, description='History note')

        # Warm the dropdown cache before edit
        load_url = reverse('utility:ajax-load-cities')
        warm_resp = self._render_view(load_cities, f'{load_url}?state={self.state_enugu.id}', self.agent_user)
        self.assertNotIn('Enugu North Updated', warm_resp.content.decode('utf-8'))

        # Edit incomplete LGA: rename + assign to Enugu + sync relations + recalc node IDs
        self.client.force_login(self.agent_user)
        edit_url = reverse('platform_admin:lga-edit', kwargs={'pk': self.lga_orphan_1.id})
        resp = self.client.post(edit_url, {
            'name': 'Enugu North Updated',
            'state': self.state_enugu.id,
            'tribe': self.tribe_igbo.id,
            'sync_relations': 'on',
            'recalc_node_ids': 'on',
        })
        self.assertEqual(resp.status_code, 302)

        self.lga_orphan_1.refresh_from_db()
        clan.refresh_from_db()
        subclan.refresh_from_db()
        hist.refresh_from_db()

        self.assertEqual(self.lga_orphan_1.name, 'Enugu North Updated')
        self.assertEqual(self.lga_orphan_1.state, self.state_enugu)
        self.assertEqual(self.lga_orphan_1.geo_political_zone, self.zone_se)
        self.assertEqual(self.lga_orphan_1.tribe, self.tribe_igbo)
        self.assertEqual(clan.state, self.state_enugu)
        self.assertEqual(subclan.state, self.state_enugu)
        self.assertEqual(hist.state, self.state_enugu)
        self.assertTrue(clan.node_id.startswith('NG/SE/ENU/ENUGU-NORTH-UPDATED/CLN/'))

        # Verify cache was invalidated so dropdown now shows the updated LGA
        fresh_resp = self._render_view(load_cities, f'{load_url}?state={self.state_enugu.id}', self.agent_user)
        self.assertIn('Enugu North Updated', fresh_resp.content.decode('utf-8'))

    def test_lga_permissions_and_manager_delegation(self):
        # Regular user without assignment cannot create or edit
        self.client.force_login(self.regular_user)
        resp_create_denied = self.client.post(
            reverse('platform_admin:lga-create'),
            {'name': 'Unauthorized LGA', 'state': self.state_enugu.id},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_create_denied.status_code, 403)
        self.assertFalse(City.objects.filter(name='Unauthorized LGA').exists())

        edit_url = reverse('platform_admin:lga-edit', kwargs={'pk': self.lga_orphan_2.id})
        resp_forbidden = self.client.post(
            edit_url,
            {'name': 'Hacked Name', 'state': self.state_enugu.id},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_forbidden.status_code, 403)
        self.lga_orphan_2.refresh_from_db()
        self.assertEqual(self.lga_orphan_2.name, 'Nsukka')

        # Admin grants LGA access to regular_profile
        self.client.force_login(self.admin_user)
        grant_url = reverse('platform_admin:lga-grant-access', kwargs={'pk': self.lga_orphan_2.id})
        self.client.post(grant_url, {'profile_id': self.regular_profile.id})
        self.assertIn(self.regular_profile, self.lga_orphan_2.managers.all())

        # Now regular user can edit this assigned LGA
        self.client.force_login(self.regular_user)
        resp_ok = self.client.post(edit_url, {
            'name': 'Nsukka LGA',
            'state': self.state_enugu.id,
        })
        self.assertEqual(resp_ok.status_code, 302)
        self.lga_orphan_2.refresh_from_db()
        self.assertEqual(self.lga_orphan_2.name, 'Nsukka LGA')
        self.assertEqual(self.lga_orphan_2.state, self.state_enugu)

        # Revoke works cleanly
        self.client.force_login(self.admin_user)
        revoke_url = reverse(
            'platform_admin:lga-revoke-access',
            kwargs={'pk': self.lga_orphan_2.id, 'profile_id': self.regular_profile.id},
        )
        self.client.get(revoke_url)
        self.assertNotIn(self.regular_profile, self.lga_orphan_2.managers.all())

    def test_lga_bulk_update_archive_restore_assign_clan_and_merge_no_data_loss(self):
        self.client.force_login(self.admin_user)

        # Assign unassigned Clan to LGA
        unassigned_clan = Clan.objects.create(name='Orphan Clan', state=self.state_enugu)
        assign_url = reverse('platform_admin:lga-assign-clan', kwargs={'pk': self.lga_orphan_1.id})
        self.client.post(assign_url, {'clan_id': unassigned_clan.id})
        unassigned_clan.refresh_from_db()
        self.assertEqual(unassigned_clan.city, self.lga_orphan_1)

        # Bulk assign orphan LGAs to Enugu
        bulk_url = reverse('platform_admin:lga-bulk-update')
        resp = self.client.post(bulk_url, {
            'city_ids': [self.lga_orphan_1.id, self.lga_orphan_2.id],
            'target_state': self.state_enugu.id,
            'sync_relations': 'on',
        })
        self.assertEqual(resp.status_code, 302)
        self.lga_orphan_1.refresh_from_db()
        self.lga_orphan_2.refresh_from_db()
        self.assertEqual(self.lga_orphan_1.state, self.state_enugu)
        self.assertEqual(self.lga_orphan_2.state, self.state_enugu)

        # Merge lga_typo into lga_orphan_1 without deleting linked records
        clan = Clan.objects.create(name='Moved Clan', city=self.lga_typo, state=self.state_enugu)
        sc = SubClan.objects.create(name='Moved Node', clan=clan, city=self.lga_typo, state=self.state_enugu)
        mkt = MarketSector.objects.create(city=self.lga_typo, clan=clan, description='Market data')
        geo = GeoPhysicalData.objects.create(city=self.lga_typo, clan=clan, description='Geo data')

        merge_url = reverse('platform_admin:lga-merge', kwargs={'pk': self.lga_typo.id})
        resp_merge = self.client.post(merge_url, {
            'target_city_id': self.lga_orphan_1.id,
            'archive_source': 'on',
        })
        self.assertEqual(resp_merge.status_code, 302)

        clan.refresh_from_db()
        sc.refresh_from_db()
        mkt.refresh_from_db()
        geo.refresh_from_db()
        self.lga_typo.refresh_from_db()

        self.assertEqual(clan.city, self.lga_orphan_1)
        self.assertEqual(sc.city, self.lga_orphan_1)
        self.assertEqual(mkt.city, self.lga_orphan_1)
        self.assertEqual(geo.city, self.lga_orphan_1)
        self.assertTrue(self.lga_typo.is_deleted)

        # Verify archived appears in archived filter and restore brings it back
        arch_resp = self._render_view(
            lga_list_view,
            f"{reverse('platform_admin:lga-list')}?status=archived",
            self.admin_user,
        )
        self.assertIn('lbeno Test', arch_resp.content.decode('utf-8'))

        restore_url = reverse('platform_admin:lga-restore', kwargs={'pk': self.lga_typo.id})
        self.client.post(restore_url)
        self.lga_typo.refresh_from_db()
        self.assertFalse(self.lga_typo.is_deleted)

        # Archive action soft-deletes only
        archive_url = reverse('platform_admin:lga-archive', kwargs={'pk': self.lga_typo.id})
        self.client.post(archive_url)
        self.lga_typo.refresh_from_db()
        self.assertTrue(self.lga_typo.is_deleted)

    def test_lga_templates_and_related_directories_render(self):
        dash_resp = self._render_view(dashboard, reverse('platform_admin:dashboard'), self.admin_user)
        self.assertEqual(dash_resp.status_code, 200)
        self.assertIn('Local Govts (LGAs)', dash_resp.content.decode('utf-8'))

        detail_resp = self._render_view(
            lga_detail_view,
            reverse('platform_admin:lga-detail', kwargs={'pk': self.lga_orphan_1.id}),
            self.admin_user,
            pk=self.lga_orphan_1.id,
        )
        self.assertEqual(detail_resp.status_code, 200)
        self.assertIn('Enugu North', detail_resp.content.decode('utf-8'))

        edit_get_resp = self._render_view(
            lga_edit_view,
            reverse('platform_admin:lga-edit', kwargs={'pk': self.lga_orphan_1.id}),
            self.admin_user,
            pk=self.lga_orphan_1.id,
        )
        self.assertEqual(edit_get_resp.status_code, 200)
        self.assertIn('Enugu North', edit_get_resp.content.decode('utf-8'))

        for view_fn, url_name in (
            (clan_list_view, 'platform_admin:clan-list'),
            (subclan_list_view, 'platform_admin:subclan-list'),
            (road_list_view, 'platform_admin:road-list'),
        ):
            r = self._render_view(view_fn, reverse(url_name), self.admin_user)
            self.assertEqual(r.status_code, 200)
            self.assertIn(reverse('platform_admin:lga-list'), r.content.decode('utf-8'))

    def test_lga_rest_api_list_create_update(self):
        list_url = reverse('utility_api:lga-list-create')
        detail_url = reverse('utility_api:lga-detail-update', kwargs={'id': self.lga_orphan_1.id})

        # Unauthenticated read allowed, write denied
        self.assertEqual(self.client.get(list_url).status_code, 200)
        self.assertIn(
            self.client.patch(detail_url, {'name': 'Nope'}, content_type='application/json').status_code,
            (401, 403),
        )

        # Authenticated data agent can patch incomplete LGA
        self.client.force_login(self.agent_user)
        patch_resp = self.client.patch(
            detail_url,
            {'name': 'Enugu North Fixed', 'state': self.state_enugu.id},
            content_type='application/json',
        )
        self.assertEqual(patch_resp.status_code, 200)
        self.lga_orphan_1.refresh_from_db()
        self.assertEqual(self.lga_orphan_1.name, 'Enugu North Fixed')
        self.assertEqual(self.lga_orphan_1.state, self.state_enugu)
        self.assertEqual(self.lga_orphan_1.geo_political_zone, self.zone_se)

        # Create via API
        create_resp = self.client.post(
            list_url,
            {'name': 'Nkanu East', 'state': self.state_enugu.id},
            content_type='application/json',
        )
        self.assertEqual(create_resp.status_code, 201)
        self.assertTrue(City.objects.filter(name='Nkanu East', state=self.state_enugu).exists())
