from datetime import date, datetime, timezone
from unittest.mock import patch

from django.test import TestCase, override_settings

from .hardcover import INITIAL_CURSOR, public_library_changes, refresh_hardcover_books
from .models import Book, HardcoverSyncState


def entry(id, status, *, old_id=None, finished=None, title=None):
    return {'id': id, 'status_id': status, 'rating': 4.5, 'privacy_setting_id': 1,
            'book': {'id': id, 'title': title or f'Libro {id}', 'slug': f'libro-{id}',
                     'rating': 4.2, 'cached_contributors': [
                         {'author': {'name': 'Autor'}, 'contributor_role_name': 'Author'}]},
            'edition': {'book_mappings': [{'external_id': old_id}] if old_id else []},
            'user_book_reads': [{'finished_at': finished, 'finished_at_precision': 1}] if finished else []}


@override_settings(HARDCOVER_USERNAME='lector', HARDCOVER_API_TOKEN='test',
                   HARDCOVER_SYNC_FROM='2026-12-21')
class HardcoverSyncTests(TestCase):
    @override_settings(HARDCOVER_API_TOKEN='')
    def test_missing_api_token_fails_without_request(self):
        from .tasks import update_books_cron

        with patch('home_page.hardcover._query') as query, self.assertLogs('home_page.tasks', level='ERROR') as logs:
            self.assertFalse(update_books_cron())
        query.assert_not_called()
        self.assertIn('Falta configurar HARDCOVER_API_TOKEN', logs.output[0])
        self.assertFalse(HardcoverSyncState.objects.exists())

    def sync(self, rows):
        with patch('home_page.hardcover.public_library_changes', return_value=(rows, INITIAL_CURSOR)):
            with patch('home_page.hardcover.download_as_webp'):
                refresh_hardcover_books()

    def test_preserves_history_links_existing_and_adds_recent_reading(self):
        old = Book.objects.create(title='Mi edición', author='Autor', goodreads_id='77',
                                  book_link='/book/show/77', date_read=date(2022, 1, 1),
                                  my_rating=4, public_rating='3.8')
        self.sync([entry(10, 3, old_id='77', finished='2021-01-01'),
                   entry(11, 3, finished='2020-01-01'), entry(12, 2)])
        old.refresh_from_db()
        self.assertEqual((old.hardcover_id, old.title, old.date_read, old.my_rating),
                         (10, 'Mi edición', date(2022, 1, 1), 4))
        self.assertEqual(Book.objects.count(), 2)
        new = Book.objects.get(hardcover_id=12)
        self.assertTrue(new.is_reading)
        self.assertIsNone(new.date_read)
        self.sync([entry(10, 3, old_id='77', finished='2021-01-01'),
                   entry(12, 3, finished='2026-12-23')])
        new.refresh_from_db()
        self.assertFalse(new.is_reading)
        self.assertEqual(new.date_read, date(2026, 12, 23))
        self.assertEqual(new.my_rating, 4.5)
        self.sync([entry(12, 3, finished='2026-12-23')])
        self.assertEqual(Book.objects.count(), 2)

    def test_does_not_assume_disappearance_means_completed(self):
        self.sync([entry(12, 2)])
        self.sync([])
        book = Book.objects.get(hardcover_id=12)
        self.assertTrue(book.is_reading)
        self.assertIsNone(book.date_read)

    def test_cursor_paginates_entries_with_same_timestamp(self):
        timestamp = '2026-12-22T12:00:00+00:00'
        first = dict(entry(12, 2), updated_at=timestamp)
        second = dict(entry(13, 2), updated_at=timestamp)
        pages = [{'me': [{'id': 7, 'username': 'lector', 'user_books': rows}]}
                 for rows in ([first], [second], [])]
        with patch('home_page.hardcover.PAGE_SIZE', 1), patch('home_page.hardcover._query', side_effect=pages) as query:
            rows, cursor = public_library_changes(INITIAL_CURSOR)
        self.assertEqual(rows, [first, second])
        self.assertEqual(cursor, (datetime.fromisoformat(timestamp), 13))
        self.assertEqual(query.call_args_list[1].args[1]['afterId'], 12)
        self.assertEqual(query.call_args_list[2].args[1]['afterId'], 13)

    def test_incremental_sync_commits_cursor_and_checks_once_if_unchanged(self):
        timestamp = '2026-12-22T12:00:00+00:00'
        row = dict(entry(12, 2), updated_at=timestamp)
        with patch('home_page.hardcover._query', return_value={'me': [{'id': 7, 'username': 'lector', 'user_books': [row]}]}):
            refresh_hardcover_books()
        state = HardcoverSyncState.objects.get(username='lector')
        self.assertEqual((state.last_remote_update, state.last_remote_entry_id),
                         (datetime.fromisoformat(timestamp), 12))
        empty = {'me': [{'id': 7, 'username': 'lector', 'user_books': []}]}
        with patch('home_page.hardcover._query', return_value=empty) as query:
            refresh_hardcover_books()
        query.assert_called_once()
        self.assertEqual(query.call_args.args[1]['afterId'], 12)
        self.assertEqual(Book.objects.count(), 1)

    def test_out_of_order_page_does_not_advance_cursor(self):
        cursor = datetime(2026, 12, 22, tzinfo=timezone.utc)
        state = HardcoverSyncState.objects.create(username='lector', last_remote_update=cursor,
                                                   last_remote_entry_id=12)
        row = dict(entry(12, 2), updated_at=cursor.isoformat())
        with patch('home_page.hardcover._query', return_value={'me': [{'id': 7, 'username': 'lector', 'user_books': [row]}]}):
            with self.assertRaisesMessage(ValueError, 'fuera de orden'):
                refresh_hardcover_books()
        state.refresh_from_db()
        self.assertEqual((state.last_remote_update, state.last_remote_entry_id), (cursor, 12))
        self.assertFalse(Book.objects.exists())
