import json
import os
import threading
import time
from collections import Counter, defaultdict
from datetime import timedelta

from django.conf import settings
from django.db.models import Count, Max
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.http import JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.utils import timezone

from Bookshelf.http_utils import is_ajax, tanda

from .models import SimklSyncState, WatchedItem

# Ventana de actividad para el listón "Viendo": una serie con episodios pendientes que
# no se toca en tres semanas deja de contar como en curso.
WATCHING_WINDOW_DAYS = 21


def _group_by_media(items):
    """Agrupa los eventos por obra (tmdb_id): una tarjeta por serie/película.

    Se agrupa por TMDB y no por el id de la fuente porque el historial viene de dos
    épocas (Trakt hasta julio 2026, Simkl desde agosto) y TMDB es el único id que
    ambas comparten.

    El queryset llega ordenado por (-watched_at, -season, -episode), así que el
    primer evento de cada obra es el más reciente; ante fechas empatadas gana el
    episodio más alto (para que 'latest' sea el finale, no un episodio arbitrario).
    """
    shows = {}
    movies = {}
    for item in items:
        watched_year = timezone.localtime(item.watched_at).year
        if item.media_type == 'episode':
            episode_key = (item.season, item.episode)
            entry = shows.get(item.tmdb_id)
            if entry is None:
                shows[item.tmdb_id] = {
                    'latest': item,
                    'plays': 1,
                    'episode_keys': {episode_key},
                    'episode_count': 1,
                    'episode_total': item.total_episodes or 1,
                    'watched_years': {watched_year},
                    'part_titles': set(),
                    'has_legacy_rows': False,
                }
                entry = shows[item.tmdb_id]
            else:
                entry['plays'] += 1
                entry['episode_keys'].add(episode_key)
                entry['episode_count'] = len(entry['episode_keys'])
                entry['episode_total'] = max(
                    entry['episode_total'],
                    item.total_episodes or entry['episode_count'],
                )
                entry['watched_years'].add(watched_year)
            if item.part_title:
                entry['part_titles'].add(item.part_title)
            else:
                entry['has_legacy_rows'] = True
            continue

        bucket = movies
        entry = bucket.get(item.tmdb_id)
        if entry is None:
            bucket[item.tmdb_id] = {'latest': item, 'plays': 1, 'watched_years': {watched_year}}
        else:
            entry['plays'] += 1
            entry['watched_years'].add(watched_year)
    return list(shows.values()), list(movies.values())


def _arc_label(part_title, part_titles, work_title):
    """Lo que distingue a un arco de los demás de la misma obra.

    Las fichas de Simkl repiten el nombre de la franquicia en cualquier posición
    ("JoJo no Kimyou na Bouken: Stone Ocean", "Steel Ball Run: JoJo no Kimyou na
    Bouken"), así que se parte por ': ' y se descarta lo que comparten.
    """
    split = lambda title: [s.strip() for s in title.split(': ') if s.strip()]
    counts = Counter(s.casefold() for title in part_titles for s in set(split(title)))
    shared = {s for s, n in counts.items() if n > 1} | {work_title.casefold()}
    return ': '.join(s for s in split(part_title) if s.casefold() not in shared)


def _apply_arcs(show_cards):
    """Arco y carátula de la parte más reciente, en el anime que Simkl parte en varias.

    El arco solo se nombra si hay al menos dos fichas con nombre distinto. La carátula
    cambia también cuando la otra parte es el historial de Trakt (Re:Zero): basta con
    que la obra tenga más de una. Si la del arco aún no está en disco, se queda la de
    TMDB en vez de pintar el hueco.
    """
    posters_dir = os.path.join(settings.MEDIA_ROOT, 'Posters')
    for card in show_cards:
        latest = card['latest']
        card['poster_name'] = latest.poster_name
        card['arc'] = ''
        if not latest.part_title:
            continue
        titles = card['part_titles']
        if len(titles) > 1:
            card['arc'] = _arc_label(latest.part_title, titles, latest.title)
        parts = len(titles) + (1 if card['has_legacy_rows'] else 0)
        name = latest.part_poster_name
        if parts > 1 and name and os.path.exists(os.path.join(posters_dir, name)):
            card['poster_name'] = name


# Tarjetas ya agrupadas, guardadas en memoria del proceso. Medido en la Pi con
# 2.360 filas: traerlas cuesta 403 ms y agruparlas 190 ms, y eso se pagaba en
# cada petición, también en cada tanda del scroll. La huella son 5 ms.
#
# Va en una variable del módulo y no en el caché de Django porque LocMem
# serializa con pickle en cada lectura, y aquí son cientos de modelos.
#
# Quien escribe el historial es el sync, que es OTRO proceso: no puede avisar a
# este. Por eso la huella se consulta en cada petición, y el plazo cubre lo que
# la huella no ve (una nota o una sinopsis cambiadas sin filas nuevas).
CARDS_CACHE_TTL = 600
_cards_cache = {'huella': None, 'hasta': 0.0, 'cards': None}
_cards_lock = threading.Lock()


def _cards_fingerprint():
    filas = WatchedItem.objects.aggregate(
        total=Count('id'), ultimo=Max('id'), creado=Max('created_at'),
    )
    estado = (
        SimklSyncState.objects
        .filter(pk=1)
        .values_list('last_synced_at', 'pending_ids')
        .first()
    )
    synced_at, pending_raw = estado if estado else (None, '')
    return filas['total'], filas['ultimo'], filas['creado'], synced_at, pending_raw or ''


def _parse_pending_ids(raw):
    if not raw:
        return frozenset()
    return frozenset(int(x) for x in raw.split(',') if x.strip().isdigit())


def _build_cards():
    # Orden por fecha desc; en empate (p.ej. una temporada marcada de golpe con la
    # misma fecha) gana el episodio más alto, para que "Último" sea el finale real.
    # Se difiere `overview` en el barrido general (solo se lee para la fila más
    # reciente de cada obra, evitando cargar miles de sinopsis repetidas).
    items = list(WatchedItem.objects.defer('overview').order_by('-watched_at', '-season', '-episode'))
    show_cards, movie_cards = _group_by_media(items)
    latest_ids = [card['latest'].pk for card in show_cards] + [card['latest'].pk for card in movie_cards]
    overviews = (
        dict(WatchedItem.objects.filter(pk__in=latest_ids).values_list('pk', 'overview'))
        if latest_ids else {}
    )
    for card in show_cards:
        card['latest'].overview = overviews.get(card['latest'].pk, '')
    _apply_arcs(show_cards)
    for card in movie_cards:
        card['latest'].overview = overviews.get(card['latest'].pk, '')
        card['poster_name'] = card['latest'].poster_name
    return show_cards, movie_cards


def _grouped_cards():
    """Series y películas agrupadas, como COPIAS que la vista puede modificar.

    Cada petición les añade `is_watching` y `needs_rating`, y este último solo
    con la sesión iniciada: sobre los diccionarios compartidos, el aviso de una
    visita mía se le quedaría pegado a la siguiente visita anónima.
    """
    huella = _cards_fingerprint()
    with _cards_lock:
        vigente = (
            _cards_cache['cards'] is not None
            and _cards_cache['huella'] == huella
            and time.monotonic() < _cards_cache['hasta']
        )
        cards = _cards_cache['cards'] if vigente else None
    if cards is None:
        cards = _build_cards()
        with _cards_lock:
            _cards_cache.update(
                huella=huella, hasta=time.monotonic() + CARDS_CACHE_TTL, cards=cards,
            )
    show_cards, movie_cards = cards
    return [dict(c) for c in show_cards], [dict(c) for c in movie_cards], _parse_pending_ids(huella[4])


@receiver([post_save, post_delete], sender=WatchedItem)
@receiver([post_save, post_delete], sender=SimklSyncState)
def clear_cards_cache(**kwargs):
    """Un cambio hecho en este mismo proceso (el admin) se ve al momento."""
    with _cards_lock:
        _cards_cache.update(huella=None, hasta=0.0, cards=None)
        _stats_cache.update(huella=None, hasta=0.0, context=None)


def _sort_cards(cards, orden):
    """Ordena las tarjetas por fecha de última vista o por mi nota."""
    if orden == 'fecha_asc':
        cards.sort(key=lambda c: c['latest'].watched_at)
    elif orden == 'nota_desc':
        cards.sort(key=lambda c: (c['latest'].user_rating or 0, c['latest'].watched_at), reverse=True)
    elif orden == 'nota_asc':
        # Sin nota (None) al final también en ascendente
        cards.sort(key=lambda c: (c['latest'].user_rating or 11, c['latest'].watched_at))
    else:  # fecha_desc (orden por defecto)
        cards.sort(key=lambda c: c['latest'].watched_at, reverse=True)


def watching(request):
    tipo = request.GET.get('tipo', 'series')
    if tipo not in ('series', 'peliculas'):
        tipo = 'series'
    orden = request.GET.get('orden', 'fecha_desc')
    if orden not in ('fecha_desc', 'fecha_asc', 'nota_desc', 'nota_asc'):
        orden = 'fecha_desc'
    query = (request.GET.get('q') or '').strip()

    show_cards, movie_cards, pending_works = _grouped_cards()

    # "Viendo" = le quedan episodios por delante del último que vi (los calcula el sync
    # con el catálogo de Simkl) y lo vi hace poco. Hacen falta las dos condiciones: sin
    # la ventana, el listón resucitaría en cuanto Simkl añada los episodios de una
    # temporada anunciada; sin los pendientes, lo llevaría todo lo recién terminado.
    watching_cutoff = timezone.now() - timedelta(days=WATCHING_WINDOW_DAYS)
    for card in show_cards:
        card['is_watching'] = (
            card['latest'].tmdb_id in pending_works
            and card['latest'].watched_at >= watching_cutoff
        )

    # Aviso de pendiente por calificar: es una tarea del dueño del historial, así
    # que solo se calcula con la sesión iniciada. Lo que aún se está viendo queda
    # fuera: la nota se pone al terminar, y marcarlo antes sería pedir algo que
    # todavía no toca.
    if request.user.is_authenticated:
        for card in show_cards + movie_cards:
            card['needs_rating'] = not card['latest'].user_rating and not card.get('is_watching')

    if tipo == 'peliculas':
        cards, watch_label, watch_noun = movie_cards, 'películas', 'película'
    else:
        cards, watch_label, watch_noun = show_cards, 'series', 'serie'
    if query:
        needle = query.lower()
        year = int(query) if query.isascii() and query.isdigit() else None
        cards = [
            c for c in cards
            if needle in c['latest'].title.lower()
            or (year is not None and year in c.get('watched_years', ()))
        ]
    _sort_cards(cards, orden)

    total_watched = len(cards)
    page_obj, has_next = tanda(request, cards, total_watched)

    if is_ajax(request):
        # Tarjetas ya renderizadas con el mismo include que la página (ver
        # watch_item.html); antes iba un JSON que watching_scroll.js rearmaba.
        html = render_to_string('watch_items.html', {'cards': page_obj}, request=request)
        return JsonResponse({
            'html': html,
            'has_next': has_next,
            'total_watched': total_watched,
            'query': query,
        })

    return render(request, 'watching.html', {
        'cards': page_obj,
        'has_next': has_next,
        'active_tipo': tipo,
        'active_orden': orden,
        'watch_label': watch_label,
        'watch_noun': watch_noun,
        'total_watched': total_watched,
        'current_query': query,
    })


def _stars_label(rating):
    """Nota 1-10 (misma escala en Trakt y Simkl) -> estrellas del sitio, ej. 7 -> ★★★½."""
    five_star = rating / 2
    label = '★' * int(five_star)
    if five_star % 1:
        label += '½'
    return label


# Las estadísticas se guardan igual que las tarjetas (misma huella, mismo
# plazo): cambian una vez al día, con el sync, y calcularlas costaba ~630 ms en
# la Pi en cada visita.
_stats_cache = {'huella': None, 'hasta': 0.0, 'context': None}


def watching_stats(request):
    huella = _cards_fingerprint()
    with _cards_lock:
        if (_stats_cache['context'] is not None and _stats_cache['huella'] == huella
                and time.monotonic() < _stats_cache['hasta']):
            return render(request, 'watching_stats.html', _stats_cache['context'])
    context = _build_stats_context()
    with _cards_lock:
        _stats_cache.update(huella=huella, hasta=time.monotonic() + CARDS_CACHE_TTL, context=context)
    return render(request, 'watching_stats.html', context)


def _build_stats_context():
    # El historial personal es pequeño: se agrupa en Python, lo que además
    # permite usar la zona horaria local (SQLite no convierte fechas solo).
    # Solo las columnas que hacen falta: crear 2.372 modelos completos (con la
    # sinopsis) era la mitad del coste. Y la zona se lee una vez: localtime()
    # la vuelve a buscar en cada fila.
    zona = timezone.get_current_timezone()
    shows_by_year = defaultdict(set)
    movies_by_year = defaultdict(set)
    work_ratings = {}  # una obra (tipo, tmdb_id) -> mi nota
    release_years = {}  # una obra (tipo, tmdb_id) -> año de estreno

    filas = WatchedItem.objects.values_list(
        'media_type', 'tmdb_id', 'year', 'user_rating', 'watched_at',
    ).order_by('-watched_at')  # el de siempre (Meta): gana la nota más reciente
    for media_type, tmdb_id, year, user_rating, watched_at in filas:
        work_key = (media_type == 'episode', tmdb_id)
        if year:
            release_years.setdefault(work_key, year)
        if user_rating:
            work_ratings.setdefault(work_key, user_rating)
        local_dt = watched_at.astimezone(zona)
        # Trakt marca con el epoch Unix (1969/1970 local) lo visto sin fecha
        # conocida: fuera de las estadísticas temporales.
        if local_dt.year <= 1970:
            continue
        if media_type == 'episode':
            shows_by_year[local_dt.year].add(tmdb_id)
        else:
            movies_by_year[local_dt.year].add(tmdb_id)

    years = sorted(set(shows_by_year) | set(movies_by_year))
    rating_counts = Counter(work_ratings.values())
    ratings = sorted(rating_counts)
    decade_counts = Counter((year // 10) * 10 for year in release_years.values())
    decades = sorted(decade_counts)

    context = {
        'years_labels': json.dumps(years),
        'shows_per_year': json.dumps([len(shows_by_year.get(year, ())) for year in years]),
        'movies_per_year': json.dumps([len(movies_by_year.get(year, ())) for year in years]),
        'ratings_labels': json.dumps([_stars_label(rating) for rating in ratings]),
        'ratings_values': json.dumps([rating_counts[rating] for rating in ratings]),
        'decades_labels': json.dumps([f'{decade}s' for decade in decades]),
        'decades_values': json.dumps([decade_counts[decade] for decade in decades]),
    }
    return context
