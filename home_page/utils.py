from bs4 import BeautifulSoup
import requests
import io
import os
import tempfile
from PIL import Image
import re
import logging
from django.conf import settings
from django.utils import timezone
from django.db import transaction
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


def _extract_show_id(book_link):
    match = _SHOW_ID_RE.search(book_link or '')
    return match.group(1) if match else None


def find_existing_book(goodreads_id, book_link):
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


def _goodreads_page(path):
    response = requests.get(
        'https://www.goodreads.com' + path, timeout=15,
        headers={'User-Agent': 'Mozilla/5.0 (compatible; johanfer-bookshelf/1.0)'},
    )
    response.raise_for_status()
    if response.headers.get('x-amzn-waf-action') in {'challenge', 'captcha'}:
        raise ValueError(f'Goodreads exige verificación antirrobots (HTTP {response.status_code})')
    if response.status_code != 200 or not response.content.strip():
        raise ValueError(f'Goodreads devolvió una página incompleta (HTTP {response.status_code})')
    return BeautifulSoup(response.content, 'html.parser')


def _profile_book(link, image, author=None):
    path = link['href'].split('?')[0]
    gid = _extract_show_id(path)
    if not gid or not path.startswith('/book/show/') or not image:
        raise ValueError('Ficha de Goodreads incompleta')
    if author:
        title = link.get_text(strip=True)
        name = author.get_text(strip=True)
    else:
        title, _, name = image.get('alt', '').rpartition(' by ')
    cover = image.get('src', '')
    if not title or not name or not re.match(r'https://(?:i\.gr-assets\.com|images\.gr-assets\.com)/', cover):
        raise ValueError(f'Datos incompletos del libro {gid}')
    return dict(goodreads_id=gid, book_link=path, title=title,
                author=' '.join(name.split()), cover_link=cover)


def public_readings(user):
    """Valida el perfil antes de cambiar marcas. El resumen anual va de antiguo a reciente."""
    if not re.fullmatch(r'\d+(?:-[\w-]+)?', user):
        raise ValueError('GOODREADS_USER_ID inválido')
    uid = user.split('-')[0]
    profile = _goodreads_page('/user/show/' + user)
    shelf = profile.select_one(f'#shelves a[href="/review/list/{uid}?shelf=currently-reading"]')
    count = re.search(r'\((\d+)\)', shelf.get_text()) if shelf else None
    current = {}
    for row in profile.select('#currentlyReadingReviews .Updates'):
        link = row.select_one('a.bookTitle[href]')
        if not link:
            raise ValueError('Falta el enlace del libro en curso')
        data = _profile_book(link, row.select_one('.firstcol img'), row.select_one('.authorName'))
        current[data['goodreads_id']] = data
    if not count or int(count[1]) != len(current):
        raise ValueError('Perfil privado o lista de lecturas incompleta')

    year_link = profile.find('a', href=re.compile(
        rf'^(?:https://www\.goodreads\.com)?/user/year_in_books/(\d{{4}})/{uid}$'
    ))
    if not year_link:
        raise ValueError('Goodreads no muestra el resumen anual')
    path = year_link['href'].removeprefix('https://www.goodreads.com')
    annual = _goodreads_page(path)
    links = annual.select('.bookCovers a[href^="/book/show/"]')
    if not links:
        raise ValueError('Resumen anual vacío o no disponible')
    finished = [_profile_book(a, a.find('img')) for a in links]
    return current, finished


def refresh_books_data():
    current, finished = public_readings(settings.GOODREADS_USER_ID)
    today = timezone.localdate()
    covers = []
    changes = 0
    with transaction.atomic():
        # Primero los terminados. Nunca sobrescribir fechas, notas ni metadatos
        # históricos, ni deducir una finalización por una desaparición.
        recent = {item['goodreads_id']: item for item in finished}
        annual_ids = list(recent)
        recent.update(current)
        existing = {gid: find_existing_book(gid, data['book_link'])
                    for gid, data in recent.items()}
        # Un hueco anterior al último terminado conocido no es una novedad.
        last_known = max((i for i, gid in enumerate(annual_ids)
                          if existing[gid] and existing[gid].date_read),
                         default=-1)
        for i, (gid, data) in enumerate(recent.items()):
            reading = gid in current
            book = existing[gid]
            if not reading and i <= last_known and not book:
                continue
            if book is None:
                book = Book.objects.create(**data, my_rating=0, public_rating='',
                                           is_reading=reading, date_read=None if reading else today)
                changes += 1
            else:
                fields = []
                if book.is_reading != reading:
                    book.is_reading = reading
                    fields.append('is_reading')
                if not reading and book.date_read is None:
                    book.date_read = today
                    fields.append('date_read')
                if fields:
                    book.save(update_fields=fields)
                    changes += 1
            covers.append(book)
        stale = Book.objects.filter(is_reading=True).exclude(pk__in=[b.pk for b in covers])
        if stale.exists():
            changes += stale.update(is_reading=False)

    for book in covers:
        dest = os.path.join(settings.MEDIA_ROOT, 'Covers', f'{book.pk}.webp')
        if book.cover_link and not os.path.exists(dest):
            download_as_webp(modify_cover_url(book.cover_link), dest,
                             error_label=f'portada del libro {book.pk}')
    logger.info('Perfil Goodreads: %s en curso, %s en el resumen, %s cambios',
                len(current), len(finished), changes)
