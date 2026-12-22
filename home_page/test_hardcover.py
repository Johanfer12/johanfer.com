from datetime import date
from unittest.mock import patch

from django.test import TestCase, override_settings

from .hardcover import public_library, refresh_hardcover_books
from .models import Book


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
    def sync(self, rows):
        with patch('home_page.hardcover.public_library', return_value=rows):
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

    def test_truncated_api_snapshot_is_rejected(self):
        page = {'user_books': [entry(12, 2)], 'user_books_aggregate': {'aggregate': {'count': 2}}}
        empty = {'user_books': [], 'user_books_aggregate': {'aggregate': {'count': 2}}}
        with patch('home_page.hardcover._query', side_effect=[{'me': [{'id': 7, 'username': 'lector'}]}, page, empty]):
            with self.assertRaisesMessage(ValueError, 'cambió durante la consulta'):
                public_library()
