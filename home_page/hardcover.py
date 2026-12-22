"""Sincronización de la biblioteca pública desde la API oficial de Hardcover."""
from datetime import date, datetime, timezone as datetime_timezone
from decimal import Decimal
import logging
import os
import re
import unicodedata

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import Book, HardcoverSyncState
from .utils import download_as_webp

logger = logging.getLogger(__name__)

API_URL = 'https://api.hardcover.app/v1/graphql'
PAGE_SIZE = 100
READING, READ = 2, 3
INITIAL_CURSOR = (datetime(1970, 1, 1, tzinfo=datetime_timezone.utc), 0)

LIBRARY_QUERY = '''query LibraryChanges($after: timestamptz!, $afterId: Int!, $limit: Int!) {
  me {
    id username
    user_books(where: {privacy_setting_id: {_eq: 1}, _or: [
      {updated_at: {_gt: $after}},
      {updated_at: {_eq: $after}, id: {_gt: $afterId}}
    ]}, order_by: [{updated_at: asc}, {id: asc}], limit: $limit) {
      id updated_at status_id rating privacy_setting_id
      book {
        id title slug rating pages release_year cached_image cached_contributors
        book_mappings(where: {platform: {name: {_eq: "goodreads"}}}) { external_id }
      }
      edition {
        title isbn_10 isbn_13 pages release_year cached_image cached_contributors
        book_mappings(where: {platform: {name: {_eq: "goodreads"}}}) { external_id }
      }
      user_book_reads { finished_at finished_at_precision }
    }
  }
}'''


def _query(query, variables=None):
    response = requests.post(
        API_URL, json={'query': query, 'variables': variables or {}},
        headers={'Authorization': f'Bearer {settings.HARDCOVER_API_TOKEN}',
                 'User-Agent': 'johanfer.com-bookshelf/1.0'}, timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get('errors') or not isinstance(payload.get('data'), dict):
        raise ValueError('Hardcover no devolvió los datos solicitados')
    return payload['data']


def public_library_changes(cursor):
    """Consulta solo entradas modificadas después del último cursor confirmado."""
    rows = []
    while True:
        me = _query(LIBRARY_QUERY, {'after': cursor[0].isoformat(), 'afterId': cursor[1],
                                    'limit': PAGE_SIZE})['me']
        if len(me) != 1 or me[0]['username'] != settings.HARDCOVER_USERNAME:
            raise ValueError('La clave de Hardcover pertenece a otra cuenta')
        page = me[0]['user_books']
        if len(page) > PAGE_SIZE:
            raise ValueError('Página de Hardcover demasiado grande')
        for row in page:
            next_cursor = (datetime.fromisoformat(row['updated_at']), row['id'])
            if next_cursor <= cursor:
                raise ValueError('Entradas de Hardcover fuera de orden')
            cursor = next_cursor
            rows.append(row)
        if len(page) < PAGE_SIZE:
            return rows, cursor


def public_library():
    return public_library_changes(INITIAL_CURSOR)[0]


def _goodreads_ids(data):
    return {str(item['external_id']) for item in data.get('book_mappings', [])}


def _normalize(value):
    # Unifica acentos, puntuación y sufijos editoriales de Goodreads.
    text = re.sub(r'\s*\([^)]*\)\s*$', '', value or '')
    text = unicodedata.normalize('NFKD', text.casefold())
    return ''.join(c for c in text if c.isalnum())


def _authors(book, edition):
    contributors = edition.get('cached_contributors') or book.get('cached_contributors') or []
    authors = [item['author']['name'] for item in contributors
               if item.get('author') and item.get('contributor_role_name') == 'Author']
    if not authors:
        authors = [item['author']['name'] for item in contributors
                   if item.get('author') and item.get('primary')]
    return authors


def _find_local(row, local):
    book, edition = row['book'], row.get('edition') or {}
    isbn = {edition.get('isbn_10'), edition.get('isbn_13')} - {None, ''}
    edition_ids = _goodreads_ids(edition)
    work_ids = _goodreads_ids(book)
    titles = {_normalize(book.get('title')), _normalize(edition.get('title'))} - {''}
    authors = {_normalize(name) for name in _authors(book, edition)}
    matches = (
        [b for b in local if b.hardcover_id == book['id']],
        [b for b in local if not b.hardcover_id and b.goodreads_id in edition_ids],
        [b for b in local if not b.hardcover_id and b.isbn in isbn],
        [b for b in local if not b.hardcover_id and b.goodreads_id in work_ids],
        [b for b in local if not b.hardcover_id and _normalize(b.title) in titles
         and _normalize(b.author) in authors],
    )
    for candidates in matches:
        if candidates:
            if len(candidates) > 1:
                logger.warning('Coincidencia ambigua de Hardcover para %s', book['id'])
                return None, True
            return candidates[0], False
    return None, False


def _finished_date(row):
    # En las importaciones antiguas la precisión puede ser nula aunque el CSV
    # contenga un día concreto. Un mes/año parcial no es una fecha exacta.
    complete = [date.fromisoformat(read['finished_at']) for read in row['user_book_reads']
                if read.get('finished_at') and read.get('finished_at_precision') in (None, 1)]
    return max(complete, default=None)


def _rating(value):
    return Decimal(str(value or 0))


def _new_book(row, reading, finished):
    book, edition = row['book'], row.get('edition') or {}
    title = edition.get('title') or book.get('title')
    author = ', '.join(_authors(book, edition))
    if not title or not author or not book.get('slug'):
        raise ValueError(f'Ficha Hardcover incompleta: {book["id"]}')
    cover = edition.get('cached_image') or book.get('cached_image') or {}
    return Book.objects.create(
        hardcover_id=book['id'], title=title[:200], author=author[:200],
        book_link=f'https://hardcover.app/books/{book["slug"]}',
        cover_link=cover.get('url') or '', is_reading=reading, date_read=finished,
        my_rating=_rating(row['rating']), public_rating=str(book.get('rating') or ''),
        isbn=edition.get('isbn_13') or edition.get('isbn_10'),
        num_pages=edition.get('pages') or book.get('pages'),
        published_year=edition.get('release_year') or book.get('release_year'),
    )


def refresh_hardcover_books():
    if not settings.HARDCOVER_API_TOKEN:
        raise ValueError('Falta configurar HARDCOVER_API_TOKEN')
    state, _ = HardcoverSyncState.objects.get_or_create(username=settings.HARDCOVER_USERNAME)
    initial_cursor = (state.last_remote_update, state.last_remote_entry_id) if state.last_remote_update else INITIAL_CURSOR
    rows, cursor = public_library_changes(initial_cursor)
    today = timezone.localdate()
    linked = updated = created = ignored = 0
    with transaction.atomic():
        state = HardcoverSyncState.objects.select_for_update().get(pk=state.pk)
        saved_cursor = (state.last_remote_update, state.last_remote_entry_id) if state.last_remote_update else INITIAL_CURSOR
        if saved_cursor != initial_cursor:
            logger.info('Hardcover: otra sincronización ya avanzó el cursor')
            return
        local = list(Book.objects.all())
        # El histórico de Goodreads se conserva. Solo se incorporan lecturas
        # nuevas a partir del cambio de proveedor, además de las que estén en curso.
        cutoff = (date.fromisoformat(settings.HARDCOVER_SYNC_FROM)
                  if settings.HARDCOVER_SYNC_FROM else
                  max((b.date_read for b in local if b.date_read), default=today))
        for row in rows:
            if row['privacy_setting_id'] != 1:
                raise ValueError('Hardcover devolvió una lectura no pública')
            reading = row['status_id'] == READING
            finished = _finished_date(row) if row['status_id'] == READ else None
            book, ambiguous = _find_local(row, local)
            if ambiguous:
                ignored += 1
                continue
            if book is None:
                if not reading and (finished is None or finished < cutoff):
                    ignored += 1
                    continue
                book = _new_book(row, reading, finished if not reading else None)
                local.append(book)
                created += 1
                continue
            if not reading and row['status_id'] != READ and not book.hardcover_id:
                continue
            fields = []
            if not book.hardcover_id:
                book.hardcover_id = row['book']['id']
                fields.append('hardcover_id')
                linked += 1
            if book.is_reading != reading:
                book.is_reading = reading
                fields.append('is_reading')
            if row['status_id'] == READ and book.date_read is None:
                book.date_read = finished or today
                fields.append('date_read')
            if row['status_id'] == READ and book.date_read and book.date_read >= cutoff and row['rating'] is not None:
                rating = _rating(row['rating'])
                if book.my_rating != rating:
                    book.my_rating = rating
                    fields.append('my_rating')
            if fields:
                book.save(update_fields=fields)
                if set(fields) - {'hardcover_id'}:
                    updated += 1
        if cursor != initial_cursor:
            state.last_remote_update, state.last_remote_entry_id = cursor
            state.save(update_fields=['last_remote_update', 'last_remote_entry_id'])

    # Reintenta portadas pendientes desde los datos locales, sin consultar la API.
    for book in Book.objects.filter(hardcover_id__isnull=False).exclude(cover_link=''):
        path = os.path.join(settings.MEDIA_ROOT, 'Covers', f'{book.pk}.webp')
        if book.cover_link and not os.path.exists(path):
            download_as_webp(book.cover_link, path, error_label=f'portada del libro {book.pk}')
    logger.info('Hardcover: %s entradas modificadas, %s vinculadas, %s nuevas, %s actualizadas, %s omitidas',
                len(rows), linked, created, updated, ignored)
