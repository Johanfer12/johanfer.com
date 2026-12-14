from pathlib import Path
from io import StringIO
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

from watching.management.commands.nuvio_bridge import submit_episode, verify_catalog
from watching.nuvio_bridge import make_receiver, open_queue, record_event, resolve_video


class NuvioBridgeTests(SimpleTestCase):
    def test_receiver_accepts_real_protocol_and_deduplicates_across_restart(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'queue.sqlite'
            for video in ('kitsu:13529:2', 'tt6517102:1:2'):
                server, url = make_receiver(path, 0)
                with server:
                    worker = Thread(target=server.serve_forever)
                    worker.start()
                    try:
                        self.assertIn(b'player', self.get(url))
                        for action, position in [('start', 0), ('pause', 300), ('stop', 1000)]:
                            address = url.removesuffix('manifest.json')
                            self.get(address + f'player/series/{quote(video, safe="")}/'
                                     f'action={action}&currentTime={position}&duration=1000.json')
                        with self.assertRaises(HTTPError) as denied:
                            urlopen(Request(url, headers={'Host': 'other.example'}), timeout=2)
                        self.assertEqual(denied.exception.code, 403)
                        denied.exception.close()
                    finally:
                        server.shutdown()
                        worker.join()
            with open_queue(path) as db:
                self.assertEqual(
                    [r['identity'] for r in db.execute('SELECT * FROM candidates')],
                    ['shows:688558:1:2'],
                )

    def test_pauses_early_stops_and_stops_without_session_produce_no_candidate(self):
        with TemporaryDirectory() as directory, open_queue(Path(directory) / 'queue.sqlite') as db:
            video = 'tt2359704:6:12'
            for action, position in [('stop', 1000), ('start', 0), ('pause', 990), ('stop', 454)]:
                record_event(db, video, action, position, 1000)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM candidates').fetchone()[0], 0)

    def test_anime_lookup_requires_unique_native_and_tvdb_coordinates(self):
        target = resolve_video('tt7441658:2:10')
        self.assertIsNone(resolve_video('tt7441658:1:10'))
        self.assertIsNone(resolve_video('kitsu:13529:5'))
        episode = {'type': 'episode', 'episode': 10, 'tvdb': {'season': 2, 'episode': 10}, 'title': 'TV title'}
        with patch('watching.simkl.fetch_episodes', return_value=[episode]):
            self.assertEqual(verify_catalog(target), 'TV title')
        with patch('watching.simkl.fetch_episodes', return_value=[episode, episode]):
            with self.assertRaises(CommandError):
                verify_catalog(target)

    def test_post_sends_just_the_verified_native_episode_and_original_date(self):
        stamp = '2026-12-06T20:00:00+00:00'
        with (
            patch('watching.simkl._client_id', return_value='test-id'),
            patch('watching.simkl._access_token', return_value='test-token'),
            patch('watching.management.commands.nuvio_bridge.requests.post') as post,
        ):
            post.return_value.json.return_value = {'added': {'episodes': 1}, 'not_found': {}}
            submit_episode(resolve_video('kitsu:49847:12'), stamp)
        self.assertEqual(post.call_args.kwargs['json'], {'anime': [{
            'ids': {'simkl': 2754038}, 'watched_at': stamp,
            'episodes': [{'number': 12, 'watched_at': stamp}],
        }]})
        post.assert_called_once()

    def test_verify_respects_existing_mark_and_saves_confirmation_only_on_apply(self):
        stamp = '2026-12-06T20:00:00Z'
        history = {'shows': [{
            'show': {'ids': {'simkl': 688558}},
            'seasons': [{'number': 1, 'episodes': [{'number': 2, 'watched_at': stamp}]}],
        }]}
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'queue.sqlite'
            with open_queue(path) as db:
                record_event(db, 'tt6517102:1:2', 'start', 0, 1000)
                record_event(db, 'tt6517102:1:2', 'stop', 1000, 1000)
            with (
                patch('watching.simkl.fetch_episodes', return_value=[{
                    'type': 'episode', 'season': 1, 'episode': 2, 'title': 'Necropolis',
                }]),
                patch('watching.simkl.fetch_activities', return_value={'all': stamp}),
                patch('watching.simkl.fetch_all_items', return_value=history),
                patch('watching.management.commands.nuvio_bridge.submit_episode') as submit,
            ):
                audit = StringIO()
                call_command('nuvio_bridge', '--queue', str(path), 'audit', stdout=audit)
                self.assertIn('Ya vistos en Simkl: 1. Para revisión: 0.', audit.getvalue())
                call_command('nuvio_bridge', '--queue', str(path), 'confirm', '1')
                with open_queue(path) as db:
                    self.assertIsNone(db.execute('SELECT confirmed_at FROM candidates').fetchone()[0])
                call_command('nuvio_bridge', '--queue', str(path), 'confirm', '1', '--apply')
                submit.assert_not_called()
                with open_queue(path) as db:
                    self.assertIsNotNone(db.execute('SELECT confirmed_at FROM candidates').fetchone()[0])

    @staticmethod
    def get(url):
        with urlopen(url, timeout=2) as response:
            return response.read()
