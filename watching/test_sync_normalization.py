import copy
import json
from datetime import datetime, timezone
from unittest.mock import patch

import requests
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.db import connection

from . import simkl
from .anime_mapping import UnresolvedEpisode, resolve_series_anime
from .models import SimklSyncState, WatchedItem
from .tasks import NETWORK_RETRY_DELAYS, update_watching_cron
from .tests import SIMKL_SHOW
from .utils import _last_pending_episode, _pending_work_ids, refresh_watching_from_simkl


CATALOG = [{'episode': 8, 'type': 'episode', 'aired': True,
            'tvdb': {'season': 17, 'episode': 48}}]


class AnimeTranslationTests(SimpleTestCase):
    def test_bleach_series_to_native_anime(self):
        target = resolve_series_anime('tt14986406', 4, 8, lambda *a, **kw: CATALOG)
        self.assertEqual((target.simkl_id, target.number, target.season, target.episode), (2671730, 8, 17, 48))

    def test_ambiguous_missing_or_special_catalog_never_marks(self):
        for catalog in ([], CATALOG * 2, [dict(CATALOG[0], type='special')]):
            with self.subTest(catalog=catalog), self.assertRaises(UnresolvedEpisode):
                resolve_series_anime('tt14986406', 4, 8, lambda *a, **kw: catalog)

    def test_unknown_season_is_not_extrapolated(self):
        with self.assertRaises(UnresolvedEpisode):
            resolve_series_anime('tt14986406', 3, 8, lambda *a, **kw: CATALOG)

    def test_silo_future_season_does_not_keep_watching(self):
        item = {'seasons': [{'number': 3, 'episodes': [{'number': 10, 'watched_at': '2026-09-05T03:19:46Z'}]}]}
        self.assertEqual(_last_pending_episode(item, {(3, 10): {'aired': True}, (4, 1): {'aired': False}}), None)

    def test_current_season_stays_watching_between_weekly_releases(self):
        item = {'seasons': [{'number': 3, 'episodes': [{'number': 9, 'watched_at': '2026-09-05T03:19:46Z'}]}]}
        self.assertEqual(_last_pending_episode(item, {(3, 10): {'aired': False}, (4, 1): {'aired': False}}), (3, 10))

    def test_future_cour_with_no_watches_does_not_reactivate(self):
        self.assertEqual(_last_pending_episode({}, {(1, 1): {'aired': False}}), None)
        self.assertEqual(_last_pending_episode({}, {(1, 1): {'aired': True}}), (1, 1))

    def test_unknown_air_date_does_not_invent_a_premiere(self):
        self.assertEqual(_last_pending_episode({}, {(1, 1): {'date': None}}), None)

    @patch('watching.simkl._get', return_value={'error': 'unavailable'})
    def test_malformed_library_is_not_treated_as_empty(self, get):
        with self.assertRaises(ValueError):
            simkl.fetch_all_items()

    @patch('watching.simkl._get', return_value={})
    def test_requests_explicit_anime_mapping(self, get):
        self.assertEqual(simkl.fetch_all_items(), {})
        self.assertEqual(get.call_args.kwargs['extended'], 'full_anime_seasons')

    @patch('watching.simkl._get', return_value={})
    def test_ratings_request_preserves_removals(self, get):
        stamp = '2026-12-13T20:00:00Z'
        self.assertEqual(simkl.fetch_ratings(stamp), {})
        get.assert_called_once_with('/sync/ratings', date_from=stamp)


@override_settings(TMDB_API_KEY=None)
class NormalizationSyncTests(TestCase):
    def sync(self, payload, catalog=None):
        with patch('watching.utils.simkl.fetch_activities', return_value={'all': '2026-09-13T00:00:00Z'}), patch('watching.utils.simkl.fetch_all_items', return_value=payload), patch('watching.utils.simkl.fetch_detail', return_value={}), patch('watching.utils.simkl.fetch_episodes', return_value=catalog or []):
            return refresh_watching_from_simkl(full=True)

    def test_inline_tvdb_mapping_in_shows_is_authoritative(self):
        item = copy.deepcopy(SIMKL_SHOW)
        item['anime_type'] = 'tv'
        item['seasons'] = [{'number': 1, 'episodes': [{'number': 8, 'watched_at': '2026-09-12T19:54:15Z', 'tvdb': {'season': 17, 'episode': 48}}]}]
        self.sync({'shows': [item]}, CATALOG)
        row = WatchedItem.objects.get()
        self.assertEqual((row.season, row.episode), (17, 48))

    def test_series_coordinates_and_anime_coordinates_deduplicate(self):
        series = {'show': {'ids': {'simkl': 999, 'imdb': 'tt14986406', 'tmdb': '30984'}}, 'seasons': [{'number': 4, 'episodes': [{'number': 8, 'watched_at': '2026-09-12T19:54:15Z'}]}]}
        anime = {'show': {'ids': {'simkl': 2671730}}, 'seasons': [{'number': 1, 'episodes': [{'number': 8, 'watched_at': '2026-09-12T19:54:15Z'}]}]}
        self.sync({'shows': [series], 'anime': [anime]}, CATALOG)
        self.assertEqual(WatchedItem.objects.count(), 1)
        self.assertEqual(WatchedItem.objects.get().dedup_key, 'show:329809:s17e48')

    def test_simkl_identity_survives_a_tmdb_change(self):
        self.sync({'shows': [SIMKL_SHOW]})
        changed = copy.deepcopy(SIMKL_SHOW)
        changed['show']['ids']['tmdb'] = 987654
        self.sync({'shows': [changed]})
        self.assertEqual(set(WatchedItem.objects.values_list('tmdb_id', flat=True)), {67386})

    def test_bleach_repair_preserves_original_series_and_trakt_date(self):
        when = datetime(2020, 1, 1, tzinfo=timezone.utc)
        for tid, sid, source in [(329809, None, 'trakt'), (30984, 1300367, 'simkl'), (30984, None, 'trakt')]:
            episode = 1 if sid or tid == 329809 else 2
            WatchedItem.objects.create(tmdb_id=tid, simkl_id=sid, source=source, media_type='episode', title='Bleach', season=17, episode=episode, watched_at=when, dedup_key=f'show:{tid}:s17e{episode:02d}')
        item = {'show': {'ids': {'simkl': 1300367, 'tmdb': '30984'}}, 'seasons': [{'number': 1, 'episodes': [{'number': 1, 'watched_at': '2026-08-02T18:36:37Z', 'tvdb': {'season': 17, 'episode': 1}}]}]}
        self.sync({'anime': [item]})
        self.sync({'anime': [item]})
        self.assertEqual(WatchedItem.objects.count(), 2)
        self.assertEqual(WatchedItem.objects.get(tmdb_id=329809).watched_at, when)
        self.assertTrue(WatchedItem.objects.filter(tmdb_id=30984, episode=2).exists())

    def test_catalog_failure_rolls_back_identity_repairs(self):
        WatchedItem.objects.create(tmdb_id=30984, simkl_id=1300367, media_type='episode', title='Bleach', season=17, episode=1, watched_at=datetime.now(timezone.utc), dedup_key='show:30984:s17e01')
        with patch('watching.utils.simkl.fetch_activities', return_value={'all': 'new'}), patch('watching.utils.simkl.fetch_all_items', return_value={'shows': [SIMKL_SHOW]}), patch('watching.utils.simkl.fetch_episodes', side_effect=requests.Timeout):
            with self.assertRaises(requests.Timeout):
                refresh_watching_from_simkl(full=True)
        self.assertEqual(WatchedItem.objects.get().tmdb_id, 30984)

    def test_duplicate_category_does_not_double_aggregates(self):
        self.sync({'shows': [SIMKL_SHOW], 'anime': [SIMKL_SHOW]})
        self.assertEqual(WatchedItem.objects.count(), 2)
        self.assertEqual(WatchedItem.objects.first().available_episodes, 8)

    def test_pending_from_a_previous_arc_does_not_reactivate_a_completed_arc(self):
        WatchedItem.objects.create(
            dedup_key='show:45790:s06e12', tmdb_id=45790, media_type='episode',
            title='JoJo', season=6, episode=12, watched_at=datetime.now(timezone.utc),
        )
        entries = {'original': {'tmdb_id': 45790, 'pending': True, 'last_pending': [1, 26]}}
        self.assertEqual(_pending_work_ids(entries), set())
        entries['current'] = {'tmdb_id': 45790, 'pending': True, 'last_pending': [6, 13]}
        self.assertEqual(_pending_work_ids(entries), {45790})

    def test_incremental_completion_preserves_other_cour(self):
        state = SimklSyncState.load()
        state.last_activity_at = 'old'
        state.pending_ids = '67386,999'
        state.entry_pending = {'222': {'tmdb_id': 67386, 'pending': True}, '333': {'tmdb_id': 67386, 'pending': True}, '444': {'tmdb_id': 999, 'pending': True}}
        state.save()
        completed = dict(SIMKL_SHOW, status='completed')
        with patch('watching.utils.simkl.fetch_activities', return_value={'all': 'new'}), patch('watching.utils.simkl.fetch_all_items', return_value={'shows': [completed]}), patch('watching.utils.simkl.fetch_episodes', return_value=[]):
            refresh_watching_from_simkl()
        self.assertEqual(SimklSyncState.load().pending_tmdb_ids, {67386, 999})
        self.assertFalse(SimklSyncState.load().entry_pending['222']['pending'])


class SyncTransactionTests(TransactionTestCase):
    def test_external_calls_do_not_hold_the_write_transaction(self):
        def catalog(*args, **kwargs):
            self.assertFalse(connection.in_atomic_block)
            return []
        def metadata(*args, **kwargs):
            self.assertFalse(connection.in_atomic_block)
            return {}
        with patch('watching.utils.simkl.fetch_activities', return_value={'all': 'new'}), patch('watching.utils.simkl.fetch_all_items', return_value={'shows': [SIMKL_SHOW]}), patch('watching.utils.simkl.fetch_episodes', side_effect=catalog), patch('watching.utils._get_tmdb_metadata', side_effect=metadata):
            refresh_watching_from_simkl(full=True)
        self.assertEqual(WatchedItem.objects.count(), 2)


class RatingSyncTests(TestCase):
    def test_rating_delta_updates_history_and_the_public_page_without_new_views(self):
        old = '2026-12-13T20:00:00Z'
        rated_at = '2026-12-14T00:55:13Z'
        watched_at = datetime(2026, 12, 12, tzinfo=timezone.utc)
        state = SimklSyncState.load()
        state.last_activity_at = old
        state.save()
        WatchedItem.objects.create(
            dedup_key='show:335981:s01e03', media_type='episode', season=1, episode=3,
            title='Cunk on Cinema', tmdb_id=335981, simkl_id=3076403, watched_at=watched_at,
        )
        WatchedItem.objects.create(
            dedup_key='movie:858035', media_type='movie', title='Klara and the Sun',
            tmdb_id=858035, simkl_id=1702170, watched_at=watched_at, user_rating=7,
        )
        ratings = {
            'shows': [{
                'show': {'ids': {'simkl': 3076403, 'tmdb': '335981'}},
                'user_rating': 8, 'user_rated_at': rated_at,
            }],
            'movies': [{
                'movie': {'ids': {'simkl': 1702170, 'tmdb': '858035'}},
                'user_rating': None, 'user_rated_at': rated_at,
            }],
        }
        self.assertNotContains(self.client.get('/viendo/'), 'Mi calificación')
        with (
            patch('watching.simkl.fetch_activities', return_value={
                'all': rated_at, 'tv_shows': {'rated_at': rated_at}, 'movies': {'rated_at': rated_at},
            }),
            patch('watching.simkl.fetch_all_items', return_value={}),
            patch('watching.simkl.fetch_ratings', return_value=ratings) as fetch_ratings,
            patch('watching.simkl.fetch_episodes') as fetch_episodes,
        ):
            self.assertEqual(refresh_watching_from_simkl(), 0)
            self.assertEqual(refresh_watching_from_simkl(), 0)
        fetch_ratings.assert_called_once_with(old)
        fetch_episodes.assert_not_called()
        self.assertEqual(SimklSyncState.load().last_activity_at, rated_at)
        self.assertEqual(WatchedItem.objects.count(), 2)
        self.assertEqual(WatchedItem.objects.get(tmdb_id=335981).user_rating, 8)
        self.assertIsNone(WatchedItem.objects.get(tmdb_id=858035).user_rating)
        self.assertEqual(set(WatchedItem.objects.values_list('watched_at', flat=True)), {watched_at})
        self.assertContains(self.client.get('/viendo/'), 'Mi calificación')
        self.assertNotContains(self.client.get('/viendo/?tipo=peliculas'), 'Mi calificación')


@override_settings(SIMKL_CLIENT_ID='cid', SIMKL_ACCESS_TOKEN='tok')
class SimklRetryTests(SimpleTestCase):
    """El reintento vive en el cliente para que solo se repita la llamada que falló."""

    def _response(self, status, payload=None, headers=None):
        response = requests.Response()
        response.status_code = status
        response.headers.update(headers or {})
        response._content = json.dumps(payload if payload is not None else {}).encode()
        return response

    @patch('watching.simkl.time.sleep')
    @patch('watching.simkl.requests.get')
    def test_recovers_from_a_dns_outage(self, get, sleep):
        # El fallo del 15/09/2026: la petición no llega a salir.
        get.side_effect = [requests.ConnectionError('dns'), self._response(200, {'all': 'x'})]
        self.assertEqual(simkl.fetch_activities(), {'all': 'x'})
        self.assertEqual(get.call_count, 2)

    @patch('watching.simkl.time.sleep')
    @patch('watching.simkl.requests.get')
    def test_gives_up_and_reraises_the_network_error(self, get, sleep):
        get.side_effect = requests.ConnectionError('dns')
        with self.assertRaises(requests.ConnectionError):
            simkl.fetch_activities()
        self.assertEqual(get.call_count, simkl.RETRY_ATTEMPTS)

    @patch('watching.simkl.time.sleep')
    @patch('watching.simkl.requests.get')
    def test_backs_off_exponentially_with_jitter(self, get, sleep):
        get.side_effect = requests.ConnectionError('dns')
        with self.assertRaises(requests.ConnectionError):
            simkl.fetch_activities()
        waits = [call.args[0] for call in sleep.call_args_list]
        self.assertEqual(len(waits), simkl.RETRY_ATTEMPTS - 1)
        for wait, expected in zip(waits, (1, 2, 4, 8)):
            self.assertGreaterEqual(wait, expected)
            self.assertLess(wait, expected + 1)

    @patch('watching.simkl.time.sleep')
    @patch('watching.simkl.requests.get')
    def test_retries_the_transient_statuses(self, get, sleep):
        get.side_effect = [self._response(503), self._response(500), self._response(200, {'ok': 1})]
        self.assertEqual(simkl.fetch_activities(), {'ok': 1})
        self.assertEqual(get.call_count, 3)

    @patch('watching.simkl.time.sleep')
    @patch('watching.simkl.requests.get')
    def test_honours_retry_after(self, get, sleep):
        get.side_effect = [self._response(503, headers={'Retry-After': '7'}), self._response(200, {'ok': 1})]
        simkl.fetch_activities()
        self.assertEqual(sleep.call_args.args[0], 7.0)

    @patch('watching.simkl.time.sleep')
    @patch('watching.simkl.requests.get')
    def test_does_not_retry_deterministic_errors(self, get, sleep):
        # Insistir en un 401 o un 412 gasta cuota y alarga un bloqueo ya activo.
        for status in (400, 401, 403, 404, 412):
            get.reset_mock()
            get.side_effect = None
            get.return_value = self._response(status)
            with self.assertRaises(requests.HTTPError):
                simkl.fetch_activities()
            self.assertEqual(get.call_count, 1, f'no debe reintentar un {status}')
        sleep.assert_not_called()


class WatchingCronRetryTests(SimpleTestCase):
    """Un corte de red no puede costar 24 h de historial, pero un 4xx no se repite."""

    @patch('watching.tasks.time.sleep')
    @patch('watching.tasks.refresh_watching_from_simkl')
    def test_retries_the_pass_after_a_network_outage(self, refresh, sleep):
        refresh.side_effect = [requests.ConnectionError('dns'), 3]
        update_watching_cron()
        self.assertEqual(refresh.call_count, 2)
        self.assertEqual(sleep.call_args.args[0], NETWORK_RETRY_DELAYS[0])

    @patch('watching.tasks.time.sleep')
    @patch('watching.tasks.refresh_watching_from_simkl')
    def test_stops_after_the_configured_delays(self, refresh, sleep):
        refresh.side_effect = requests.ConnectionError('dns')
        update_watching_cron()
        self.assertEqual(refresh.call_count, len(NETWORK_RETRY_DELAYS) + 1)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], list(NETWORK_RETRY_DELAYS))

    @patch('watching.tasks.time.sleep')
    @patch('watching.tasks.refresh_watching_from_simkl')
    def test_does_not_repeat_the_pass_for_an_api_error(self, refresh, sleep):
        # Un 401 o un fallo del propio código fallaría igual: repetirlo solo gastaría
        # otra descarga de /sync/all-items.
        refresh.side_effect = requests.HTTPError('401')
        update_watching_cron()
        self.assertEqual(refresh.call_count, 1)
        sleep.assert_not_called()


class TmdbNamespaceAndPosterSafetyTests(TestCase):
    def test_show_with_same_tmdb_id_as_unrelated_movie_is_not_dropped_or_renamed(self):
        WatchedItem.objects.create(
            dedup_key='movie:500',
            source='trakt',
            media_type='movie',
            title='Reservoir Dogs',
            year=1992,
            watched_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            tmdb_id=500,
            imdb_id='tt0105236',
        )
        payload = {
            'shows': [{
                'show': {
                    'title': 'Otra Serie Real',
                    'year': 2024,
                    'ids': {'simkl': 99999, 'tmdb': '500', 'imdb': 'tt9999999'},
                },
                'total_episodes_count': 10,
                'watched_episodes_count': 1,
                'seasons': [{'number': 1, 'episodes': [{'number': 1, 'watched_at': '2026-09-12T10:00:00Z'}]}],
            }]
        }
        with patch('watching.utils.simkl.fetch_activities', return_value={'all': '2026-09-13T00:00:00Z'}), \
             patch('watching.utils.simkl.fetch_all_items', return_value=payload), \
             patch('watching.utils.simkl.fetch_detail', return_value={}), \
             patch('watching.utils.simkl.fetch_episodes', return_value=[]), \
             patch('watching.utils._get_tmdb_metadata', return_value={}):
            created = refresh_watching_from_simkl(full=True)

        self.assertEqual(created, 1)
        ep = WatchedItem.objects.get(dedup_key='show:500:s01e01')
        self.assertEqual(ep.title, 'Otra Serie Real')
        self.assertEqual(ep.year, 2024)

    def test_anime_films_use_movie_identity_and_explicit_watch_dates(self):
        original_date = datetime(2025, 1, 1, tzinfo=timezone.utc)
        original = WatchedItem.objects.create(
            dedup_key='movie:500', source='trakt', media_type='movie',
            title='Existing Film', tmdb_id=500, watched_at=original_date,
        )
        WatchedItem.objects.create(
            dedup_key='show:500:s01e16', source='simkl', media_type='episode',
            title='Duplicated Film', tmdb_id=500, simkl_id=99990,
            season=1, episode=16, watched_at=original_date,
        )
        def anime_film(tmdb_id, simkl_id, first_watched_at):
            return {
                'show': {'title': f'Film {tmdb_id}', 'ids': {'simkl': simkl_id, 'tmdb': str(tmdb_id)}},
                'anime_type': 'movie',
                'status': 'watching',
                'total_episodes_count': 3,
                'last_watched_at': '2026-09-12T10:00:00Z',
                'seasons': [{'number': 1, 'episodes': [
                    {'number': 1, 'watched_at': first_watched_at, 'tvdb': {'season': 0, 'episode': 16}},
                    {'number': 2, 'watched_at': '2026-09-12T10:00:00Z'},
                ]}],
            }
        payload = {'anime': [
            anime_film(500, 99990, '2026-09-10T10:00:00Z'),
            anime_film(501, 99991, '2026-09-11T10:00:00Z'),
            anime_film(502, 99992, None),
        ]}

        with (
            patch('watching.utils.simkl.fetch_activities', return_value={'all': '2026-09-13T00:00:00Z'}),
            patch('watching.utils.simkl.fetch_all_items', return_value=payload),
            patch('watching.utils.simkl.fetch_episodes') as fetch_episodes,
            patch('watching.utils._get_tmdb_metadata', return_value={}) as metadata,
        ):
            self.assertEqual(refresh_watching_from_simkl(full=True), 1)

        fetch_episodes.assert_not_called()
        self.assertEqual(metadata.call_args.args[1:3], ('movie', 501))
        original.refresh_from_db()
        self.assertEqual(original.watched_at, original_date)
        self.assertEqual(WatchedItem.objects.count(), 2)
        film = WatchedItem.objects.get(dedup_key='movie:501')
        self.assertEqual(film.watched_at, datetime(2026, 9, 11, 10, tzinfo=timezone.utc))
        self.assertIsNone(film.episode)
        self.assertEqual(film.part_title, '')
        self.assertEqual(film.detail_url, 'https://simkl.com/anime/99991/')

    def test_part_poster_name_strips_traversal_characters(self):
        row = WatchedItem(tmdb_id=42, part_poster='../../etc\\passwd')
        self.assertEqual(row.part_poster_name, 'show_42_etcpasswd.webp')
