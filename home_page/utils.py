from bs4 import BeautifulSoup
import feedparser
import requests
import io
import os
import tempfile
from datetime import timezone as dt_timezone
from email.utils import parsedate_to_datetime
from PIL import Image
import re
import logging
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from django.utils import timezone
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from Bookshelf.html_sanitizer import sanitize_html
from Bookshelf.http_utils import is_http_url
from . import cover_colors
from .models import Book

logger = logging.getLogger(__name__)
MAX_COVER_IMAGE_BYTES = 10 * 1024 * 1024
_SHOW_ID_RE = re.compile(r'/show/(\d+)(?:[.\-/]|$)')


def modify_cover_url(cover_url):
    return re.sub(r'(_SX\d+_SY\d+_|_SY\d+_SX\d+_|_SX\d+_|_SY\d+_)', '_SY700_', cover_url)


def convert_to_webp(source, destination_path):
    """Reduce la imagen a 300x450 como mucho y la guarda en webp de forma atómica.

    `source` puede ser una ruta o un fichero en memoria. Los fallos se
    propagan: quien llama decide cómo registrarlos.
    """
    dest_dir = os.path.dirname(os.path.abspath(destination_path))
    os.makedirs(dest_dir, exist_ok=True)
    tmp_path = None
    try:
        with Image.open(source) as img:
            img.thumbnail((300, 450), Image.Resampling.LANCZOS)
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            with tempfile.NamedTemporaryFile(
                dir=dest_dir, prefix='.webp.', suffix='.tmp', delete=False,
            ) as tmp:
                tmp_path = tmp.name
                img.save(tmp, 'WEBP')
        # El temporal se crea con 0600. Nginx necesita leer la imagen publicada.
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, destination_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def download_as_webp(url, file_path, *, error_label):
    """Descarga una imagen y la deja convertida a webp en `file_path`.

    La usan las portadas de libros y las caratulas de la seccion TV. La imagen
    se convierte en memoria: antes se escribía un JPG temporal en la SD solo
    para volver a leerlo. Un fallo se registra sin tumbar la sincronización
    entera (una imagen que falta se vuelve a intentar en la siguiente pasada) y
    no anota color de una imagen que no se llegó a guardar.
    """
    if not is_http_url(url):
        logger.warning("URL de imagen rechazada para %s: %r", error_label, url)
        return
    try:
        response = requests.get(
            url,
            timeout=30,
            headers={'User-Agent': 'Mozilla/5.0 (compatible; johanfer-bookshelf/1.0)'},
        )
        response.raise_for_status()
        content = response.content
        if isinstance(content, (bytes, bytearray)) and len(content) > MAX_COVER_IMAGE_BYTES:
            logger.warning("Imagen demasiado grande (>10 MB) para %s", error_label)
            return
        convert_to_webp(io.BytesIO(content), file_path)
        # El color medio pinta el hueco de la tarjeta mientras carga la imagen.
        cover_colors.remember(file_path)
    except Exception:
        logger.exception("Error descargando %s", error_label)

def parse_rss_datetime(value):
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
        if parsed and timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed, dt_timezone.utc)
        return parsed
    except Exception:
        return None


def parse_rss_date(value):
    parsed = parse_rss_datetime(value)
    return parsed.date() if parsed else None


def parse_positive_int(value):
    try:
        parsed = int(str(value or "").strip())
        return parsed if parsed > 0 else None
    except (TypeError, ValueError):
        return None


def normalize_goodreads_book_link(entry):
    summary = entry.get("summary") or ""
    if summary:
        soup = BeautifulSoup(summary, "html.parser")
        link = soup.find("a", href=re.compile(r"/book/show/"))
        if link and link.get("href"):
            href = link["href"].split("?", 1)[0]
            match = re.search(r"https?://www\.goodreads\.com(?P<path>/book/show/[^\"'#?]+)", href)
            if match:
                return match.group("path")
            if href.startswith("/book/show/"):
                return href

    book_id = (entry.get("book_id") or "").strip()
    if book_id:
        return f"/book/show/{book_id}"

    return (entry.get("link") or "").split("?", 1)[0]


def _extract_show_id(book_link):
    match = _SHOW_ID_RE.search(book_link or '')
    return match.group(1) if match else None


def _build_book_index():
    by_gid = {}
    by_link = {}
    by_show_id = {}
    for book in Book.objects.all():
        if book.goodreads_id:
            by_gid.setdefault(book.goodreads_id, book)
        if book.book_link:
            by_link.setdefault(book.book_link, book)
            show_id = _extract_show_id(book.book_link)
            if show_id:
                by_show_id.setdefault(show_id, book)
    return by_gid, by_link, by_show_id


def _register_book_in_index(index, book):
    if index is None:
        return
    by_gid, by_link, by_show_id = index
    if book.goodreads_id:
        by_gid[book.goodreads_id] = book
    if book.book_link:
        by_link[book.book_link] = book
        show_id = _extract_show_id(book.book_link)
        if show_id:
            by_show_id[show_id] = book


def find_existing_book(goodreads_id, book_link, *, index=None):
    if index is not None:
        by_gid, by_link, by_show_id = index
        if goodreads_id and goodreads_id in by_gid:
            return by_gid[goodreads_id]
        if book_link and book_link in by_link:
            return by_link[book_link]
        if goodreads_id and goodreads_id in by_show_id:
            return by_show_id[goodreads_id]
        return None

    if goodreads_id:
        exact = Book.objects.filter(goodreads_id=goodreads_id).first()
        if exact is not None:
            return exact
    if book_link:
        exact_link = Book.objects.filter(book_link=book_link).first()
        if exact_link is not None:
            return exact_link
    if goodreads_id:
        # Borde explícito tras el ID: evita que /show/1234 coincida con /show/12345.
        pattern = re.compile(rf'/show/{re.escape(goodreads_id)}(?:[.\-/]|$)')
        for candidate in Book.objects.filter(book_link__contains=f"/show/{goodreads_id}"):
            if pattern.search(candidate.book_link or ''):
                return candidate
    return None


def build_rss_page_url(rss_url, page_number, per_page):
    parts = urlsplit(rss_url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["page"] = str(page_number)
    query["per_page"] = str(per_page)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def build_shelf_url(rss_url, shelf):
    """Devuelve la URL del RSS apuntando a otra estantería de Goodreads."""
    parts = urlsplit(rss_url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["shelf"] = shelf
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def fetch_feed_with_timeout(url, timeout=15):
    """Descarga un feed con timeout explícito; feedparser no lo soporta nativamente."""
    response = requests.get(
        url,
        timeout=timeout,
        headers={'User-Agent': 'Mozilla/5.0 (compatible; johanfer-bookshelf/1.0)'},
    )
    response.raise_for_status()
    return feedparser.parse(response.content)


def fetch_goodreads_rss_entries(rss_url):
    per_page = max(1, min(int(getattr(settings, "GOODREADS_RSS_PER_PAGE", 200) or 200), 200))
    entries = []
    seen_ids = set()

    for page_number in range(1, 100):
        page_url = build_rss_page_url(rss_url, page_number, per_page)
        try:
            feed = fetch_feed_with_timeout(page_url)
        except requests.RequestException:
            logger.exception("Error descargando Goodreads RSS (página %s); se procesa lo recolectado.", page_number)
            break
        if getattr(feed, "bozo", False):
            logger.warning("Goodreads RSS no pudo parsearse correctamente: %s", getattr(feed, "bozo_exception", ""))

        page_entries = getattr(feed, "entries", []) or []
        if not page_entries:
            break

        new_entries = []
        for entry in page_entries:
            entry_key = (entry.get("book_id") or entry.get("id") or entry.get("link") or "").strip()
            if entry_key and entry_key in seen_ids:
                continue
            if entry_key:
                seen_ids.add(entry_key)
            new_entries.append(entry)

        if not new_entries:
            break

        entries.extend(new_entries)
        if len(page_entries) < per_page:
            break

    return entries


def download_cover_as_webp(cover_url, book_id, folder_path):
    if not cover_url or not book_id:
        return

    download_as_webp(
        modify_cover_url(cover_url),
        os.path.join(folder_path, f"{book_id}.webp"),
        error_label=f"portada RSS del libro {book_id}",
    )


def _aplicar_campos_rss(book, entry, book_link, **extra):
    """Vuelca en `book` los campos de una entrada del RSS de Goodreads.

    Comparten la asignación la estantería "leyendo ahora" y la de leídos;
    lo propio de cada una (calificación, fecha de lectura, `is_reading`) llega
    en `extra`. Se compara contra el valor ya normalizado (HTML saneado, fechas
    parseadas) para que un libro que no cambió no cuente como cambiado.

    Devuelve la lista de campos que cambiaron, apta para
    `save(update_fields=...)`.
    """
    rss_description = entry.get("book_description")
    valores = {
        "title": (entry.get("title") or "").strip(),
        "author": (entry.get("author_name") or "").strip() or "Autor desconocido",
        "cover_link": (
            entry.get("book_large_image_url")
            or entry.get("book_medium_image_url")
            or entry.get("book_image_url")
            or ""
        ).strip(),
        "public_rating": (entry.get("average_rating") or "0.0").strip(),
        "book_link": book_link,
        "description": sanitize_html(rss_description) if rss_description else book.description,
        "goodreads_id": (entry.get("book_id") or "").strip() or book.goodreads_id,
        "isbn": (entry.get("isbn") or "").strip() or book.isbn,
        "num_pages": parse_positive_int(entry.get("num_pages")) or book.num_pages,
        "published_year": parse_positive_int(entry.get("book_published")) or book.published_year,
        "goodreads_date_added": (
            parse_rss_datetime(entry.get("user_date_added")) or book.goodreads_date_added
        ),
        **extra,
    }
    cambiados = []
    for campo, valor in valores.items():
        if getattr(book, campo) != valor:
            setattr(book, campo, valor)
            cambiados.append(campo)
    return cambiados


def _guardar_libro(book, is_new, cambiados):
    """Guarda solo lo que cambió: cada noche pasan ~270 libros por aquí y casi
    ninguno trae novedades, así que un `save()` completo serían escrituras en
    balde. Devuelve True si se escribió algo."""
    if is_new:
        book.save()
        return True
    if cambiados:
        book.save(update_fields=cambiados)
        return True
    return False


def sync_currently_reading(rss_url, folder_path):
    """Sincroniza la estantería currently-reading: marca is_reading y crea
    los libros en curso que aún no existan (sin fecha ni calificación).

    Devuelve la lista de ids marcados, o None si el feed no pudo leerse
    (en ese caso no se tocan los flags existentes).
    """
    reading_url = build_shelf_url(rss_url, "currently-reading")
    try:
        feed = fetch_feed_with_timeout(reading_url)
    except requests.RequestException:
        logger.exception("Error descargando shelf currently-reading; se conservan los flags actuales.")
        return None

    reading_ids = []
    for entry in getattr(feed, "entries", []) or []:
        goodreads_id = (entry.get("book_id") or "").strip() or None
        title = (entry.get("title") or "").strip()
        if not title:
            continue
        try:
            book_link = normalize_goodreads_book_link(entry)
            with transaction.atomic():
                book = find_existing_book(goodreads_id, book_link)
                is_new = book is None
                if is_new:
                    book = Book(my_rating=0, date_read=None)

                cambiados = _aplicar_campos_rss(book, entry, book_link, is_reading=True)
                _guardar_libro(book, is_new, cambiados)

            if book.cover_link:
                cover_path = os.path.join(folder_path, f"{book.id}.webp")
                if is_new or not os.path.exists(cover_path):
                    download_cover_as_webp(book.cover_link, book.id, folder_path)

            reading_ids.append(book.id)
            if is_new:
                logger.info("Libro en curso creado desde RSS: %s", title)
        except Exception:
            logger.exception("Error procesando libro en curso RSS: %s", title or goodreads_id)
            continue

    return reading_ids


def refresh_books_data():
    folder_path = os.path.join(settings.MEDIA_ROOT, "Covers")
    if not os.path.exists(folder_path):
        os.makedirs(folder_path)

    rss_url = settings.GOODREADS_RSS_URL

    # Estantería "leyendo ahora": marcar en curso y limpiar los que salieron
    reading_ids = sync_currently_reading(rss_url, folder_path)
    if reading_ids is not None:
        Book.objects.filter(is_reading=True).exclude(id__in=reading_ids).update(is_reading=False)

    entries = fetch_goodreads_rss_entries(rss_url)
    if not entries:
        logger.warning("Goodreads RSS no devolvió libros. Se conserva la información guardada.")
        return

    created = 0
    updated = 0
    unchanged = 0
    book_index = _build_book_index()

    for entry in reversed(entries):
        goodreads_id = (entry.get("book_id") or "").strip() or None
        title = (entry.get("title") or "").strip()
        try:
            book_link = normalize_goodreads_book_link(entry)
            date_read = parse_rss_date(entry.get("user_read_at"))

            if not title or not date_read:
                logger.warning("Libro RSS omitido por falta de título o fecha: %s", title or goodreads_id)
                continue

            with transaction.atomic():
                book = find_existing_book(goodreads_id, book_link, index=book_index)
                is_new = book is None
                if is_new:
                    book = Book()

                cambiados = _aplicar_campos_rss(
                    book,
                    entry,
                    book_link,
                    my_rating=parse_positive_int(entry.get("user_rating")) or 0,
                    date_read=date_read,
                    is_reading=False,  # está en la estantería "read": terminado
                )
                escrito = _guardar_libro(book, is_new, cambiados)
                _register_book_in_index(book_index, book)

            # La descarga va fuera de la transacción para no mantener
            # bloqueada la BD (SQLite) durante peticiones de red.
            if book.cover_link:
                cover_path = os.path.join(folder_path, f"{book.id}.webp")
                if is_new or not os.path.exists(cover_path):
                    download_cover_as_webp(book.cover_link, book.id, folder_path)

            if is_new:
                created += 1
                logger.info("Libro creado desde RSS: %s", title)
            elif escrito:
                updated += 1
            else:
                unchanged += 1
        except Exception:
            logger.exception("Error procesando libro RSS: %s", title or goodreads_id)
            continue

    logger.info(
        "Goodreads RSS procesado: creados=%s, actualizados=%s, sin cambios=%s, items=%s",
        created, updated, unchanged, len(entries),
    )
