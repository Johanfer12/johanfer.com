import os
import shutil
import tempfile
from datetime import timedelta
from unittest.mock import MagicMock, patch

import requests
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import SimklSyncState, WatchedItem
from .views import _arc_label
from .utils import (
    fetch_tmdb_id_by_imdb,
    fetch_tmdb_media_details,
    metadata_for_work,
    refresh_watching_from_simkl,
)

SIMKL_MOVIE = {
    'last_watched_at': '2026-07-01T02:10:00Z',
    'user_rating': 9,
    'movie': {
        'title': 'Dune: Part Two',
        'year': 2024,
        'ids': {'simkl': 111, 'slug': 'dune-part-two', 'imdb': 'tt15239678', 'tmdb': 693134},
    },
}

SIMKL_SHOW = {
    'last_watched_at': '2026-07-03T03:00:00Z',
    'user_rating': 8,
    'status': 'watching',
    'watched_episodes_count': 2,
    'total_episodes_count': 8,
    'not_aired_episodes_count': 2,
    'show': {
        'title': 'Dirk Gently',
        'year': 2016,
        'ids': {'simkl': 222, 'slug': 'dirk-gently', 'tmdb': 67386},
    },
    'seasons': [{
        'number': 1,
        'episodes': [
            {'number': 1, 'watched_at': '2026-07-02T03:00:00Z'},
            {'number': 2, 'watched_at': '2026-07-03T03:00:00Z'},
        ],
    }],
}

# En anime el id de TMDB llega como string y la numeración es absoluta.
SIMKL_ANIME = {
    'last_watched_at': '2021-11-30T15:00:00Z',
    'watched_episodes_count': 1,
    'total_episodes_count': 12,
    'not_aired_episodes_count': 0,
    'show': {
        'title': 'JoJo no Kimyou na Bouken: Stone Ocean',
        'year': 2021,
        'ids': {'simkl': 1599907, 'slug': 'stone-ocean', 'imdb': 'tt2359704', 'tmdb': '45790'},
    },
    'seasons': [{'number': 1, 'episodes': [{'number': 1, 'watched_at': '2021-11-30T15:00:00Z'}]}],
}


@override_settings(TMDB_API_KEY='test-tmdb')
class TmdbDetailsTests(TestCase):
    @patch('watching.utils.requests.get')
    def test_fetches_spanish_overview_and_public_rating(self, mock_get):
        response = MagicMock()
        response.json.return_value = {
            'overview': 'Sinopsis en español.',
            'poster_path': '/poster.jpg',
            'vote_average': 8.56,
            'number_of_episodes': 18,
        }
        response.raise_for_status.return_value = None
        mock_get.return_value = response

        data = fetch_tmdb_media_details('tv', 123)

        self.assertEqual(data['overview'], 'Sinopsis en español.')
        self.assertEqual(data['public_rating'], 8.6)
        self.assertEqual(data['available_episodes'], 18)
        self.assertTrue(data['poster_url'].endswith('/poster.jpg'))
        self.assertEqual(mock_get.call_args.kwargs['params']['language'], 'es-ES')

    @patch('watching.utils.requests.get')
    def test_unknown_id_is_told_apart_from_a_passing_failure(self, mock_get):
        """Un id que TMDB no conoce no se arregla en la pasada siguiente; un fallo de red sí.

        Devolver {} en los dos casos era lo que dejaba la tarjeta vacía en silencio.
        """
        not_found = MagicMock(status_code=404)
        mock_get.return_value = not_found
        self.assertIsNone(fetch_tmdb_media_details('tv', 329809))

        broken = MagicMock(status_code=500)
        broken.raise_for_status.side_effect = requests.HTTPError('500')
        mock_get.return_value = broken
        self.assertEqual(fetch_tmdb_media_details('tv', 123), {})

    @patch('watching.utils.requests.get')
    def test_override_redirects_the_lookup_but_not_the_identity(self, mock_get):
        """Bleach TYBW: Simkl da tmdb 329809, que en TMDB no es una serie sino otra película.

        Los metadatos se piden por el id corregido (30984), pero la obra sigue siendo
        329809, así que no hay dedup_key que migrar ni carátula que renombrar.
        """
        response = MagicMock(status_code=200)
        response.json.return_value = {'overview': 'Sinopsis de Bleach.', 'poster_path': '/b.jpg'}
        response.raise_for_status.return_value = None
        mock_get.return_value = response

        cache = {}
        data = metadata_for_work(cache, 'episode', 329809, 'Bleach: Sennen Kessen Hen')

        self.assertEqual(data['overview'], 'Sinopsis de Bleach.')
        self.assertIn('/tv/30984', mock_get.call_args.args[0])
        self.assertNotIn('329809', mock_get.call_args.args[0])

    @patch('watching.utils.requests.get')
    def test_imdb_fallback_rejects_a_hit_in_the_wrong_namespace(self, mock_get):
        """Los dos espacios de ids son independientes: un id de película puesto en una
        serie da un 404 en /tv/ y deja la obra sin carátula ni sinopsis."""
        response = MagicMock(status_code=200)
        response.json.return_value = {'tv_results': [], 'movie_results': [{'id': 329809}]}
        response.raise_for_status.return_value = None
        mock_get.return_value = response

        self.assertEqual(fetch_tmdb_id_by_imdb('tt14986406', expected_type='tv'), (None, None))
        self.assertEqual(fetch_tmdb_id_by_imdb('tt14986406', expected_type='movie'), (329809, 'movie'))


@override_settings(TMDB_API_KEY=None)
@patch('watching.utils.simkl.fetch_detail', return_value={})
@patch('watching.utils.simkl.fetch_episodes', return_value=[])
class RefreshFromSimklTests(TestCase):
    def _sync(self, payload, activities=None, full=False):
        with patch('watching.utils.simkl.fetch_activities',
                   return_value=activities or {'all': '2026-07-03T03:00:00Z'}), \
             patch('watching.utils.simkl.fetch_all_items', return_value=payload) as all_items:
            created = refresh_watching_from_simkl(full=full)
        return created, all_items

    def test_expands_movies_and_episodes_into_rows(self, _episodes, _detail):
        created, _ = self._sync({'movies': [SIMKL_MOVIE], 'shows': [SIMKL_SHOW]})

        self.assertEqual(created, 3)  # una película + dos episodios
        self.assertEqual(WatchedItem.objects.count(), 3)

        movie = WatchedItem.objects.get(media_type='movie')
        self.assertEqual(movie.dedup_key, 'movie:693134')
        self.assertEqual(movie.source, 'simkl')
        self.assertEqual(movie.user_rating, 9)
        self.assertEqual(movie.imdb_id, 'tt15239678')
        self.assertEqual(movie.detail_url, 'https://simkl.com/movies/111/dune-part-two/')

        episode = WatchedItem.objects.get(media_type='episode', episode=2)
        self.assertEqual(episode.dedup_key, 'show:67386:s01e02')
        self.assertEqual(episode.title, 'Dirk Gently')
        self.assertEqual(episode.user_rating, 8)
        # Cuenta los 8, incluidos los 2 sin emitir: si no, una serie en curso de la que
        # estás al día se daría por terminada y perdería el listón "Viendo".
        self.assertEqual(episode.available_episodes, 8)
        # vistos: se cuentan en local, no se toman de Simkl a secas
        self.assertEqual(episode.total_episodes, 2)

    def test_second_run_does_not_duplicate(self, _episodes, _detail):
        self._sync({'shows': [SIMKL_SHOW]})
        created_again, _ = self._sync({'shows': [SIMKL_SHOW]}, activities={'all': 'otro-timestamp'})

        self.assertEqual(created_again, 0)
        self.assertEqual(WatchedItem.objects.count(), 2)

    def test_skips_download_when_simkl_reports_no_changes(self, _episodes, _detail):
        self._sync({'shows': [SIMKL_SHOW]}, activities={'all': 'sello-1'})
        _, all_items = self._sync({'shows': [SIMKL_SHOW]}, activities={'all': 'sello-1'})

        all_items.assert_not_called()

    def test_full_run_ignores_the_gate(self, _episodes, _detail):
        self._sync({'shows': [SIMKL_SHOW]}, activities={'all': 'sello-1'})
        _, all_items = self._sync({'shows': [SIMKL_SHOW]}, activities={'all': 'sello-1'}, full=True)

        all_items.assert_called_once()

    def test_handles_anime_with_string_tmdb_id(self, _episodes, _detail):
        created, _ = self._sync({'anime': [SIMKL_ANIME]})

        self.assertEqual(created, 1)
        item = WatchedItem.objects.get()
        self.assertEqual(item.tmdb_id, 45790)
        self.assertEqual(item.dedup_key, 'show:45790:s01e01')

    def test_keeps_the_date_of_rows_inherited_from_trakt(self, _episodes, _detail):
        real_date = timezone.now() - timedelta(days=900)
        WatchedItem.objects.create(
            dedup_key='show:67386:s01e01', source='trakt', media_type='episode',
            title='Dirk Gently', season=1, episode=1, watched_at=real_date, tmdb_id=67386,
        )

        self._sync({'shows': [SIMKL_SHOW]})

        untouched = WatchedItem.objects.get(dedup_key='show:67386:s01e01')
        self.assertEqual(untouched.watched_at, real_date)
        self.assertEqual(untouched.source, 'trakt')

    def test_reconciliation_never_deletes_trakt_rows(self, _episodes, _detail):
        WatchedItem.objects.create(
            dedup_key='movie:999', source='trakt', media_type='movie',
            title='Peli vieja de Trakt', watched_at=timezone.now(), tmdb_id=999,
        )
        self._sync({'movies': [SIMKL_MOVIE]}, full=True)
        self.assertEqual(WatchedItem.objects.count(), 2)

        # La película de Simkl desaparece de la fuente: se borra solo esa.
        self._sync({}, activities={'all': 'sello-2'}, full=True)

        self.assertEqual(WatchedItem.objects.count(), 1)
        self.assertEqual(WatchedItem.objects.get().source, 'trakt')

    def test_takes_episode_titles_from_simkl(self, mock_episodes, _detail):
        mock_episodes.return_value = [
            {'season': 1, 'episode': 1, 'type': 'episode', 'title': 'Horizontes'},
            {'season': 1, 'episode': 2, 'type': 'episode', 'title': 'Interconectividad'},
        ]

        self._sync({'shows': [SIMKL_SHOW]})

        self.assertEqual(WatchedItem.objects.get(episode=2).episode_title, 'Interconectividad')

    def test_stores_the_works_with_episodes_ahead_of_the_last_watched(self, mock_episodes, _detail):
        mock_episodes.return_value = [
            {'season': 1, 'episode': n, 'type': 'episode', 'title': f'Ep {n}'} for n in range(1, 5)
        ]

        self._sync({'shows': [SIMKL_SHOW]}, full=True)

        # Vistos el 1 y el 2 de 4: quedan dos por delante.
        self.assertEqual(SimklSyncState.load().pending_tmdb_ids, {67386})

    def test_a_work_watched_up_to_the_last_episode_is_not_pending(self, mock_episodes, _detail):
        mock_episodes.return_value = [
            {'season': 1, 'episode': n, 'type': 'episode', 'title': f'Ep {n}'} for n in range(1, 3)
        ]

        self._sync({'shows': [SIMKL_SHOW]}, full=True)

        self.assertEqual(SimklSyncState.load().pending_tmdb_ids, set())

    def test_unmarked_old_seasons_do_not_count_as_pending(self, mock_episodes, _detail):
        """El caso de House of the Dragon: al día con la última temporada, pero con las
        anteriores sin marcar en Simkl. Contar "total menos vistos" la dejaba en Viendo
        para siempre; se cuenta por posición."""
        mock_episodes.return_value = [
            {'season': season, 'episode': n, 'type': 'episode', 'title': f'Ep {n}'}
            for season in (1, 2) for n in range(1, 3)
        ]
        payload = dict(SIMKL_SHOW, seasons=[{
            'number': 2,
            'episodes': [
                {'number': 1, 'watched_at': '2026-07-02T03:00:00Z'},
                {'number': 2, 'watched_at': '2026-07-03T03:00:00Z'},
            ],
        }])

        self._sync({'shows': [payload]}, full=True)

        self.assertEqual(SimklSyncState.load().pending_tmdb_ids, set())

    def test_an_airing_cour_with_nothing_watched_marks_the_work_as_pending(self, mock_episodes, _detail):
        """Bleach: el cour en emisión es otra entrada de Simkl, sin ningún episodio visto
        y con un id de TMDB que abriría una tarjeta aparte. `SIMKL_WORK_OVERRIDES` lo
        devuelve a su obra, y es él quien dice que la serie sigue en curso."""
        mock_episodes.return_value = [
            {'season': None, 'episode': n, 'type': 'episode', 'title': f'Ep {n}', 'aired': True,
             'tvdb': {'season': 17, 'episode': 40 + n}} for n in range(1, 9)
        ]
        cour = {
            'status': 'watching',
            'watched_episodes_count': 0,
            'total_episodes_count': 8,
            'show': {'title': 'Bleach: Sennen Kessen Hen - Kashin Tan', 'ids': {'simkl': 2671730}},
            'seasons': [],
        }

        created, _ = self._sync({'anime': [cour]}, full=True)

        self.assertEqual(created, 0)  # nada visto todavía: no crea eventos
        self.assertEqual(SimklSyncState.load().pending_tmdb_ids, {329809})

    def test_ignores_anime_films_that_simkl_lists_as_one_episode_series(self, _episodes, _detail):
        """Si la obra ya existe como película, no se crea además como serie.

        Simkl cataloga las películas de anime como series de un episodio. Dejarlas pasar
        duplicaba la obra y pedía el id de película por la ruta /tv/ de TMDB, que
        devuelve otra obra distinta (una película quedó con el póster de otra serie).
        """
        WatchedItem.objects.create(
            dedup_key='movie:15370', source='trakt', media_type='movie',
            title='Neko no Ongaeshi', watched_at=timezone.now(), tmdb_id=15370,
        )
        created, _ = self._sync({'anime': [{
            'last_watched_at': '2026-07-18T22:11:00Z',
            'show': {'title': 'Neko no Ongaeshi', 'ids': {'simkl': 55, 'tmdb': '15370'}},
            'seasons': [{'number': 1, 'episodes': [{'number': 1, 'watched_at': '2026-07-18T22:11:00Z'}]}],
        }]})

        self.assertEqual(created, 0)
        self.assertEqual(WatchedItem.objects.count(), 1)
        self.assertEqual(WatchedItem.objects.get().media_type, 'movie')

    def test_resolves_anime_sequels_from_the_detail_endpoint(self, mock_episodes, _detail):
        """Las secuelas de anime llegan sin tmdb en el listado, pero la ficha sí lo trae.

        Y sus episodios reempiezan en 1: la equivalencia con TVDB los reubica en la
        temporada real, que es la numeración que ya usan los registros de Trakt.
        """
        mock_episodes.return_value = [
            {'episode': 4, 'season': None, 'type': 'episode', 'title': 'Episode 4',
             'tvdb': {'season': 2, 'episode': 4}},
            # Los specials repiten la numeración: no deben pisar al episodio real.
            {'episode': 4, 'season': None, 'type': 'special', 'title': 'Mini-Episode 4', 'tvdb': None},
        ]
        with patch('watching.utils.simkl.fetch_detail',
                   return_value={'ids': {'simkl': 1670325, 'tmdb': '69346', 'tvdb': '315500'}}) as detail:
            created, _ = self._sync({'anime': [{
                'last_watched_at': '2026-07-30T03:01:00Z',
                'show': {'title': 'Youjo Senki II', 'year': 2026, 'ids': {'simkl': 1670325}},
                'seasons': [{'number': 1, 'episodes': [{'number': 4, 'watched_at': '2026-07-30T03:01:00Z'}]}],
            }]})

        detail.assert_called_once()
        self.assertEqual(created, 1)
        item = WatchedItem.objects.get()
        self.assertEqual(item.tmdb_id, 69346)
        self.assertEqual((item.season, item.episode), (2, 4))
        self.assertEqual(item.dedup_key, 'show:69346:s02e04')
        self.assertEqual(item.episode_title, 'Episode 4')

    def test_sums_counters_when_several_simkl_entries_map_to_one_work(self, _episodes, _detail):
        """El anime viene partido por temporada: la secuela no debe pisar a la obra."""
        temporada_1 = {
            'last_watched_at': '2026-07-01T03:00:00Z',
            'watched_episodes_count': 12, 'total_episodes_count': 12, 'not_aired_episodes_count': 0,
            'show': {'title': 'Saga of Tanya the Evil', 'ids': {'simkl': 1, 'tmdb': '69346'}},
            'seasons': [{'number': 1, 'episodes': [{'number': 1, 'watched_at': '2026-07-01T03:00:00Z'}]}],
        }
        temporada_2 = {
            'last_watched_at': '2026-07-30T03:01:00Z',
            'watched_episodes_count': 4, 'total_episodes_count': 12, 'not_aired_episodes_count': 8,
            'show': {'title': 'Youjo Senki II', 'ids': {'simkl': 1670325}},
            'seasons': [{'number': 1, 'episodes': [{'number': 4, 'watched_at': '2026-07-30T03:01:00Z'}]}],
        }
        with patch('watching.utils.simkl.fetch_detail',
                   return_value={'ids': {'tmdb': '69346'}}):
            self._sync({'anime': [temporada_1, temporada_2]})

        item = WatchedItem.objects.filter(tmdb_id=69346).first()
        self.assertEqual(item.available_episodes, 24)  # 12 + 12, no los 12 de la secuela

    def test_keeps_the_title_the_work_already_had(self, _episodes, _detail):
        """Simkl nombra distinto que Trakt; la tarjeta no debe cambiar de nombre."""
        WatchedItem.objects.create(
            dedup_key='show:69346:s02e03', source='trakt', media_type='episode',
            title='Saga of Tanya the Evil', year=2017, season=2, episode=3,
            watched_at=timezone.now() - timedelta(days=10), tmdb_id=69346,
        )
        _episodes.return_value = [
            {'episode': 4, 'season': None, 'type': 'episode', 'title': 'Episode 4',
             'tvdb': {'season': 2, 'episode': 4}},
        ]
        with patch('watching.utils.simkl.fetch_detail',
                   return_value={'ids': {'tmdb': '69346'}}):
            self._sync({'anime': [{
                'last_watched_at': '2026-07-30T03:01:00Z',
                'show': {'title': 'Youjo Senki II', 'year': 2026, 'ids': {'simkl': 1670325}},
                'seasons': [{'number': 1, 'episodes': [{'number': 4, 'watched_at': '2026-07-30T03:01:00Z'}]}],
            }]})

        self.assertEqual(
            WatchedItem.objects.get(dedup_key='show:69346:s02e04').title,
            'Saga of Tanya the Evil',
        )
        # El año también: la secuela es de 2026, pero la obra es de 2017.
        self.assertEqual(WatchedItem.objects.get(dedup_key='show:69346:s02e04').year, 2017)

    def test_anime_rows_remember_their_simkl_arc(self, _episodes, _detail):
        """El arco lo da la ficha de Simkl, aunque la tarjeta conserve el nombre de la obra."""
        WatchedItem.objects.create(
            dedup_key='show:45790:s05e01', source='simkl', media_type='episode',
            title="JoJo's Bizarre Adventure", season=5, episode=1,
            watched_at=timezone.now() - timedelta(days=300), tmdb_id=45790,
        )
        catalogs = {
            2754038: {'season': 6, 'episode': 1},  # Steel Ball Run
            1599907: {'season': 5, 'episode': 1},  # Stone Ocean
        }
        _episodes.side_effect = lambda sid, is_anime=False: [
            {'episode': 1, 'type': 'episode', 'title': '', 'tvdb': catalogs[sid]},
        ]
        self._sync({'anime': [{
            'last_watched_at': '2026-09-28T01:40:39Z',
            'show': {'title': 'Steel Ball Run: JoJo no Kimyou na Bouken', 'poster': '20/2077',
                     'ids': {'simkl': 2754038, 'tmdb': '45790'}},
            'seasons': [{'number': 1, 'episodes': [{'number': 1, 'watched_at': '2026-09-28T01:40:39Z'}]}],
        }, SIMKL_ANIME]})

        row = WatchedItem.objects.get(dedup_key='show:45790:s06e01')
        self.assertEqual(row.title, "JoJo's Bizarre Adventure")
        self.assertEqual(row.part_title, 'Steel Ball Run: JoJo no Kimyou na Bouken')
        self.assertEqual(row.part_poster_name, 'show_45790_202077.webp')
        # Lo guardado antes de existir el campo se rellena en la siguiente pasada.
        old = WatchedItem.objects.get(dedup_key='show:45790:s05e01')
        self.assertEqual(old.part_title, 'JoJo no Kimyou na Bouken: Stone Ocean')

    def test_a_mismatched_entry_only_lends_its_numbering_and_dates(self, _episodes, _detail):
        """Devil May Cry 2025 marcado en la ficha del anime de 2007: nada de esa ficha vale."""
        WatchedItem.objects.create(
            dedup_key='show:235930:s01e01', source='manual', media_type='episode',
            title='Devil May Cry', year=2025, season=1, episode=1, episode_title='Inferno',
            watched_at=timezone.now() - timedelta(days=20), tmdb_id=235930, available_episodes=16,
        )
        _episodes.return_value = [
            {'episode': 2, 'type': 'episode', 'title': 'Not Love', 'tvdb': {'season': 1, 'episode': 2}},
        ]
        self._sync({'anime': [{
            'last_watched_at': '2026-09-12T02:44:56Z', 'total_episodes_count': 12,
            'show': {'title': 'Devil May Cry', 'year': 2007, 'poster': '68/6871',
                     'ids': {'simkl': 41213, 'tmdb': '12577'}},
            'seasons': [{'number': 1, 'episodes': [{'number': 2, 'watched_at': '2026-09-12T02:44:56Z'}]}],
        }]}, full=True)

        self.assertFalse(WatchedItem.objects.filter(tmdb_id=12577).exists())
        row = WatchedItem.objects.get(dedup_key='show:235930:s01e02')
        self.assertEqual((row.year, row.episode_title, row.part_poster), (2025, '', ''))
        # Los 12 episodios del anime de 2007 no pisan los 16 de la serie real, y la
        # reconciliación no se lleva la fila manual.
        manual = WatchedItem.objects.get(dedup_key='show:235930:s01e01')
        self.assertEqual(manual.available_episodes, 16)

    def test_regular_shows_have_no_arc(self, _episodes, _detail):
        """Una serie normal es una sola ficha: su carátula de Simkl no pisa la de TMDB."""
        show = dict(SIMKL_SHOW, show=dict(SIMKL_SHOW['show'], poster='11/1111'))
        self._sync({'shows': [show]})

        row = WatchedItem.objects.filter(tmdb_id=67386).first()
        self.assertEqual((row.part_title, row.part_poster), ('', ''))

    def test_skips_items_without_any_resolvable_id(self, _episodes, _detail):
        created, _ = self._sync({'shows': [{
            'last_watched_at': '2026-07-02T03:00:00Z',
            'show': {'title': 'Sin ids', 'ids': {'simkl': 5}},
            'seasons': [{'number': 1, 'episodes': [{'number': 1, 'watched_at': '2026-07-02T03:00:00Z'}]}],
        }]})

        self.assertEqual(created, 0)
        self.assertEqual(WatchedItem.objects.count(), 0)


class WatchingViewTests(TestCase):
    def _create_episode(self, tmdb_id, season, episode, watched_at, title='Avenue 5', suffix=''):
        return WatchedItem.objects.create(
            dedup_key=f"show:{tmdb_id}:s{season:02d}e{episode:02d}{suffix}",
            source='simkl',
            media_type='episode',
            title=title,
            season=season,
            episode=episode,
            watched_at=watched_at,
            tmdb_id=tmdb_id,
        )

    def _create_movie(self, tmdb_id, watched_at, title='Blade Runner 2049', suffix=''):
        return WatchedItem.objects.create(
            dedup_key=f"movie:{tmdb_id}{suffix}",
            source='simkl',
            media_type='movie',
            title=title,
            year=2017,
            watched_at=watched_at,
            tmdb_id=tmdb_id,
        )

    def test_default_view_shows_series_and_hides_movies(self):
        now = timezone.now()
        self._create_episode(500, 1, 1, now)
        self._create_movie(42, now)

        response = self.client.get(reverse('watching:index'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['active_tipo'], 'series')
        self.assertContains(response, 'Avenue 5')
        self.assertNotContains(response, 'Blade Runner 2049')
        # El header singulariza: "1 serie", "2 series"
        self.assertContains(response, '1 serie')

    def test_movies_tab_shows_movies_and_counter_label(self):
        now = timezone.now()
        self._create_episode(500, 1, 1, now)
        self._create_movie(42, now)

        response = self.client.get(reverse('watching:index'), {'tipo': 'peliculas'})

        self.assertEqual(response.context['active_tipo'], 'peliculas')
        self.assertContains(response, 'Blade Runner 2049')
        self.assertNotContains(response, 'Avenue 5')
        self.assertContains(response, '1 película')

    def test_invalid_tipo_falls_back_to_series(self):
        response = self.client.get(reverse('watching:index'), {'tipo': 'podcasts'})

        self.assertEqual(response.context['active_tipo'], 'series')

    def test_non_ascii_digit_query_does_not_crash(self):
        response = self.client.get(reverse('watching:index'), {'q': '²'})

        self.assertEqual(response.status_code, 200)

    def test_episodes_of_same_show_group_into_one_card(self):
        now = timezone.now()
        self._create_episode(500, 1, 1, now - timedelta(days=2))
        self._create_episode(500, 1, 2, now - timedelta(days=1))
        self._create_episode(500, 1, 3, now)

        response = self.client.get(reverse('watching:index'))

        self.assertEqual(len(response.context['cards']), 1)
        card = response.context['cards'][0]
        self.assertEqual(card['plays'], 3)
        self.assertEqual(card['episode_count'], 3)
        self.assertEqual(card['episode_total'], 3)
        # El evento más reciente representa a la tarjeta
        self.assertEqual(card['latest'].episode, 3)
        self.assertContains(response, 'Episodios vistos')

    def test_rewatched_episode_counts_as_one_seen_episode(self):
        now = timezone.now()
        self._create_episode(500, 1, 1, now - timedelta(days=1))
        self._create_episode(500, 1, 1, now, suffix='#2')

        response = self.client.get(reverse('watching:index'))

        card = response.context['cards'][0]
        self.assertEqual(card['plays'], 2)
        self.assertEqual(card['episode_count'], 1)
        self.assertEqual(card['episode_total'], 1)

    def test_show_card_uses_total_episodes_when_available(self):
        item = self._create_episode(500, 1, 1, timezone.now())
        item.total_episodes = 21
        item.save(update_fields=['total_episodes'])

        response = self.client.get(reverse('watching:index'))

        self.assertEqual(response.context['cards'][0]['episode_total'], 21)
        self.assertContains(response, '21')

    def _set_pending(self, *tmdb_ids):
        state = SimklSyncState.load()
        state.pending_ids = ','.join(str(tmdb_id) for tmdb_id in tmdb_ids)
        state.save(update_fields=['pending_ids'])

    def test_ribbon_needs_pending_episodes_and_recent_activity(self):
        now = timezone.now()
        self._create_episode(500, 1, 1, now, title='Serie Reciente')
        self._create_episode(600, 2, 5, now - timedelta(days=40), title='Serie Vieja')
        self._set_pending(500, 600)

        response = self.client.get(reverse('watching:index'))

        cards = {card['latest'].title: card for card in response.context['cards']}
        self.assertTrue(cards['Serie Reciente']['is_watching'])
        # Con pendientes, pero abandonada: sin la ventana el listón volvería solo en
        # cuanto Simkl anunciara una temporada nueva.
        self.assertFalse(cards['Serie Vieja']['is_watching'])
        self.assertContains(response, 'watching-ribbon', count=1)

    def test_recent_show_without_pending_episodes_does_not_get_the_ribbon(self):
        self._create_episode(500, 3, 8, timezone.now(), title='Serie Terminada')

        response = self.client.get(reverse('watching:index'))

        self.assertFalse(response.context['cards'][0]['is_watching'])
        self.assertNotContains(response, 'watching-ribbon')

    def _login_owner(self):
        User = get_user_model()
        owner = User.objects.create_user('johan', 'johan@example.test', 'clave-de-prueba')
        self.client.force_login(owner)
        return owner

    def test_owner_sees_the_rating_alert_on_what_is_no_longer_in_progress(self):
        now = timezone.now()
        self._create_episode(500, 1, 1, now, title='Serie Sin Nota')
        self._create_episode(600, 1, 1, now, title='Serie En Curso')
        self._set_pending(600)
        self._login_owner()

        response = self.client.get(reverse('watching:index'))

        cards = {card['latest'].title: card for card in response.context['cards']}
        self.assertTrue(cards['Serie Sin Nota']['needs_rating'])
        # Lo que se está viendo todavía no toca calificarlo.
        self.assertFalse(cards['Serie En Curso']['needs_rating'])
        self.assertContains(response, 'class="rating-alert"', count=1)

    def test_a_rated_work_has_no_alert(self):
        item = self._create_episode(500, 1, 1, timezone.now())
        item.user_rating = 8
        item.save(update_fields=['user_rating'])
        self._login_owner()

        response = self.client.get(reverse('watching:index'))

        self.assertFalse(response.context['cards'][0]['needs_rating'])
        self.assertNotContains(response, 'class="rating-alert"')

    def test_movies_without_rating_also_warn(self):
        self._create_movie(42, timezone.now())
        self._login_owner()

        response = self.client.get(reverse('watching:index'), {'tipo': 'peliculas'})

        self.assertTrue(response.context['cards'][0]['needs_rating'])

    def test_a_visitor_never_sees_the_rating_alert(self):
        self._create_episode(500, 1, 1, timezone.now())

        response = self.client.get(reverse('watching:index'))

        self.assertNotIn('needs_rating', response.context['cards'][0])
        self.assertNotContains(response, 'class="rating-alert"')

    def test_the_json_of_the_infinite_scroll_carries_the_alert(self):
        self._create_episode(500, 1, 1, timezone.now())
        self._login_owner()

        response = self.client.get(
            reverse('watching:index'), HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )

        self.assertIn('class="rating-alert"', response.json()['html'])

    def test_the_alert_links_to_the_simkl_page(self):
        item = self._create_episode(500, 1, 1, timezone.now())
        item.detail_url = 'https://simkl.com/tv/642632/the-oa/'
        item.save(update_fields=['detail_url'])
        self._login_owner()

        response = self.client.get(reverse('watching:index'))

        self.assertContains(response, 'href="https://simkl.com/tv/642632/the-oa/"')

    def test_trakt_history_links_through_the_simkl_redirect(self):
        # Lo heredado de Trakt solo tiene la ficha de Trakt: se llega a Simkl por TMDB.
        item = self._create_movie(42, timezone.now())
        item.source = 'trakt'
        item.detail_url = 'https://trakt.tv/movies/algo-2025'
        item.save(update_fields=['source', 'detail_url'])
        self._login_owner()

        response = self.client.get(
            reverse('watching:index'), {'tipo': 'peliculas'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )

        self.assertIn(
            'href="https://api.simkl.com/redirect?to=Simkl&amp;tmdb=42&amp;type=movie"',
            response.json()['html'],
        )

    def test_rewatched_movie_groups_and_shows_play_count(self):
        now = timezone.now()
        for i in range(2):
            self._create_movie(77, now - timedelta(days=i), title='Interstellar', suffix=f"#{i}")

        response = self.client.get(reverse('watching:index'), {'tipo': 'peliculas'})

        self.assertEqual(len(response.context['cards']), 1)
        self.assertEqual(response.context['cards'][0]['plays'], 2)
        self.assertContains(response, '2 veces')

    def test_section_bar_marks_series_or_movies(self):
        # Series y películas son dos secciones de la barra de navegación.
        response = self.client.get(reverse('watching:index'))
        self.assertContains(response, 'aria-label="TV" data-tip="TV" aria-current="page"')
        self.assertNotContains(response, 'data-tip="Películas" aria-current')

        response = self.client.get(reverse('watching:index'), {'tipo': 'peliculas'})
        self.assertContains(response, 'data-tip="Películas" aria-current="page"')
        self.assertNotContains(response, 'data-tip="TV" aria-current')

    def test_page_renders_empty_state(self):
        response = self.client.get(reverse('watching:index'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Aún no hay series')

    def test_ratings_render_as_five_star_scale(self):
        item = self._create_episode(500, 1, 1, timezone.now())
        item.user_rating = 9
        item.public_rating = 8.6
        item.save(update_fields=['user_rating', 'public_rating'])

        response = self.client.get(reverse('watching:index'))

        self.assertContains(response, 'Mi calificación')
        self.assertContains(response, 'Calificación general')
        self.assertContains(response, '4.5 de 5')

    def test_stats_page_groups_by_tmdb_id(self):
        now = timezone.now()
        self._create_episode(500, 1, 1, now)
        self._create_episode(500, 1, 2, now)
        self._create_movie(42, now)

        response = self.client.get(reverse('watching:stats'))

        self.assertEqual(response.status_code, 200)
        # Dos episodios de la misma serie cuentan como una sola serie en el año
        self.assertContains(response, '[1]')


class WatchingCardsCacheTests(TestCase):
    """Las tarjetas agrupadas se guardan en memoria entre peticiones."""

    def setUp(self):
        from . import views
        # En producción la fila de estado ya existe. Sin crearla aquí, la
        # primera petición la crearía y eso, con razón, descarta la caché.
        SimklSyncState.load()
        views.clear_cards_cache()
        self.addCleanup(views.clear_cards_cache)

    def _episode(self, tmdb_id, episode, title='Avenue 5'):
        return WatchedItem(
            dedup_key=f"show:{tmdb_id}:s01e{episode:02d}",
            source='simkl',
            media_type='episode',
            title=title,
            season=1,
            episode=episode,
            watched_at=timezone.now(),
            tmdb_id=tmdb_id,
        )

    def test_second_request_does_not_group_again(self):
        self._episode(500, 1).save()

        from . import views
        with patch('watching.views._build_cards', wraps=views._build_cards) as build:
            self.client.get(reverse('watching:index'))
            self.client.get(reverse('watching:index'))

        self.assertEqual(build.call_count, 1)

    def test_rows_written_by_another_process_are_seen(self):
        # bulk_create no dispara señales: es lo más parecido a que el sync,
        # que corre en otro proceso, añada filas sin avisar a este.
        self._episode(500, 1).save()
        self.client.get(reverse('watching:index'))

        WatchedItem.objects.bulk_create([self._episode(600, 1, title='Silo')])
        response = self.client.get(reverse('watching:index'))

        titles = {card['latest'].title for card in response.context['cards']}
        self.assertEqual(titles, {'Avenue 5', 'Silo'})

    def test_the_owner_alert_does_not_leak_to_the_next_visitor(self):
        self._episode(500, 1).save()
        owner = get_user_model().objects.create_superuser('dueno', 'd@example.com', 'x')
        self.client.force_login(owner)
        mine = self.client.get(reverse('watching:index'))
        self.assertTrue(mine.context['cards'][0]['needs_rating'])

        self.client.logout()
        theirs = self.client.get(reverse('watching:index'))

        self.assertNotIn('needs_rating', theirs.context['cards'][0])


class WatchingArcTests(TestCase):
    """Anime que Simkl parte en arcos y TMDB junta en una sola serie (JoJo)."""

    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        os.makedirs(os.path.join(self.media, 'Posters'))

    def _row(self, season, episode, days_ago, part_title='', part_poster='', source='simkl'):
        return WatchedItem.objects.create(
            dedup_key=f'show:45790:s{season:02d}e{episode:02d}', source=source, media_type='episode',
            title="JoJo's Bizarre Adventure", season=season, episode=episode,
            watched_at=timezone.now() - timedelta(days=days_ago), tmdb_id=45790,
            part_title=part_title, part_poster=part_poster,
        )

    def _card(self):
        with override_settings(MEDIA_ROOT=self.media):
            response = self.client.get(reverse('watching:index'))
        return response, response.context['cards'][0]

    def test_names_the_latest_arc_and_shows_its_poster(self):
        self._row(5, 1, 300, 'JoJo no Kimyou na Bouken: Stone Ocean', '11/1115')
        latest = self._row(6, 1, 1, 'Steel Ball Run: JoJo no Kimyou na Bouken', '20/2077')
        open(os.path.join(self.media, 'Posters', latest.part_poster_name), 'wb').close()

        response, card = self._card()

        self.assertEqual(card['arc'], 'Steel Ball Run')
        self.assertEqual(card['poster_name'], 'show_45790_202077.webp')
        self.assertContains(response, 'Arco')

    def test_keeps_the_tmdb_poster_until_the_arc_poster_is_on_disk(self):
        self._row(5, 1, 300, 'JoJo no Kimyou na Bouken: Stone Ocean', '11/1115')
        self._row(6, 1, 1, 'Steel Ball Run: JoJo no Kimyou na Bouken', '20/2077')

        _, card = self._card()

        self.assertEqual(card['poster_name'], 'show_45790.webp')

    def test_a_single_arc_is_not_named(self):
        latest = self._row(6, 1, 1, 'Steel Ball Run: JoJo no Kimyou na Bouken', '20/2077')
        open(os.path.join(self.media, 'Posters', latest.part_poster_name), 'wb').close()

        response, card = self._card()

        self.assertEqual(card['arc'], '')
        self.assertEqual(card['poster_name'], 'show_45790.webp')  # una sola parte: nada que distinguir
        self.assertNotContains(response, 'Arco')

    def test_a_new_cour_after_trakt_history_changes_the_poster_but_not_the_name(self):
        self._row(2, 1, 400, source='trakt')
        latest = self._row(3, 1, 1, 'Re:Zero kara Hajimeru Isekai Seikatsu', '20/2032')
        open(os.path.join(self.media, 'Posters', latest.part_poster_name), 'wb').close()

        _, card = self._card()

        self.assertEqual(card['arc'], '')
        self.assertEqual(card['poster_name'], 'show_45790_202032.webp')

    def test_arc_label_drops_what_the_parts_share(self):
        titles = {'Bleach: Sennen Kessen Hen', 'Bleach: Sennen Kessen Hen - Kashin Tan'}
        self.assertEqual(
            _arc_label('Bleach: Sennen Kessen Hen - Kashin Tan', titles, 'Bleach'),
            'Sennen Kessen Hen - Kashin Tan',
        )
