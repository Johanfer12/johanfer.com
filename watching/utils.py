import logging
import os
from datetime import datetime, timezone

import requests
from django.conf import settings
from django.db import transaction
from django.db.models import Count

from home_page.utils import download_as_webp

from . import simkl
from .anime_mapping import SERIES_ANIME_MAPPINGS, UnresolvedEpisode, resolve_series_anime
from .models import SimklSyncState, WatchedItem

logger = logging.getLogger(__name__)

TMDB_API_BASE = 'https://api.themoviedb.org/3'
TMDB_IMAGE_BASE = 'https://image.tmdb.org/t/p/w342'

# Ids que Simkl declara mal y que ningún rescate automático resuelve. Se usan SOLO
# para pedir metadatos a TMDB: la identidad de la obra (`dedup_key`, `poster_name`)
# sigue colgando del id original, así que no hay filas que migrar ni carátulas que
# renombrar. El archivo se llama igual que antes, solo cambia su contenido.
#
# ('tv', 329809): Simkl da ese id para "Bleach: Sennen Kessen Hen", pero en TMDB no
# es una serie —/tv/329809 responde 404— sino la película francesa "Courted" (2015).
# TMDB no tiene entrada propia para Thousand-Year Blood War: la modela como la
# temporada 2 de tv/30984 (Bleach). Se comprobó que no hay salida automática: ni
# find por imdb (tt14986406) ni find por tvdb (458864) devuelven nada, y buscar por
# título tampoco pasa de tv/30984. De ahí que la corrección vaya a mano.
TMDB_METADATA_OVERRIDES = {
    ('tv', 329809): 30984,
}

# Entradas de Simkl que son la continuación de una obra que ya tenemos, y que por su
# id de TMDB abrirían una tarjeta aparte. Clave: id de Simkl -> id de TMDB de la obra.
# Esto SÍ cambia la identidad (`dedup_key`, `poster_name`), al revés que
# TMDB_METADATA_OVERRIDES.
#
# 2671730 ("Bleach: Sennen Kessen Hen - Kashin Tan"): Simkl parte el anime por cour y
# este declara tmdb 30984, que es Bleach entero, mientras que los 13 episodios que ya
# tenemos cuelgan de 329809. Sin esto saldría una segunda tarjeta "Bleach" en cuanto se
# viera un episodio. La numeración encaja sola porque ambos cours comparten temporada en
# TVDB: los que hay son S17E01-13 y los nuevos son S17E41-48.
#
# 2743422 ("Re:Zero kara Hajimeru Isekai Seikatsu", cour de 2026): declara tmdb 328061,
# que en TMDB no es una serie sino la película "Ariana" (2003) —/tv/328061 responde 404—,
# así que la obra salía en una tarjeta aparte, con el título japonés y sin carátula ni
# sinopsis. La serie ya está aquí desde Trakt bajo tmdb 65942. La salida automática
# tampoco existe: su imdb (tt36501927) resuelve en TMDB a un *episodio*, no a una serie,
# así que `find` deja `tv_results` vacío.
#
# 41213 ("Devil May Cry", el anime de 2007): los episodios que hay aquí son de la serie
# de Netflix de 2025 (tmdb 235930). Nuvio la reprodujo desde su ficha de Kitsu
# (kitsu:48010), pero Simkl no cataloga esa serie como anime sino como serie normal
# (tv/2266327) y no conoce ese id de Kitsu, así que Nuvio acabó en el único anime con
# el mismo nombre. Va también en SIMKL_MISMATCHED_ENTRIES.
#
# 2829490 ("Black Clover 2nd Season", 2026): declara tmdb 336735, que TMDB no conoce
# (/tv/336735 responde 404). TMDB la modela como la temporada 2 de tv/73223, desde el
# 03/10/2026, y Simkl ya da esa misma numeración por TVDB (S02E01...), así que encaja sola.
#
# 1877780 ("JoJo no Kimyou na Bouken: Stone Ocean (Part 2)"): declara tmdb 285382, que
# TMDB no conoce. Las partes 1 y 3 ya cuelgan de JoJo (45790) y la 2 trae la numeración
# de TVDB que las enlaza (S05E13-24), así que solo le faltaba la identidad.
SIMKL_WORK_OVERRIDES = {
    1300367: 329809,  # Mantener la identidad histórica cuando Simkl corrige TMDB.
    2671730: 329809,
    2743422: 65942,
    41213: 235930,
    2829490: 73223,
    1877780: 45790,
}

# Fichas de Simkl que recibieron episodios de OTRA obra. Al contrario que un cour, su
# nombre, su carátula, los títulos de sus episodios y sus contadores son los de la obra
# equivocada, así que de ellas solo se toman la numeración y la fecha. La ficha real
# aporta el resto cuando lleguen episodios suyos.
SIMKL_MISMATCHED_ENTRIES = {41213}

# Cada entrada: clave en la respuesta de Simkl, tipo de medio del modelo, si es anime.
SIMKL_GROUPS = (
    ('shows', 'episode', False),
    ('anime', 'episode', True),
    ('movies', 'movie', False),
)



# --- TMDB ----------------------------------------------------------------------

def fetch_tmdb_media_details(tmdb_type, tmdb_id):
    """Metadatos de TMDB: textos en español pero carátula en inglés. tmdb_type: 'movie' | 'tv'.

    Devuelve None —y no {}— cuando TMDB no conoce el id, para que el llamador pueda
    distinguir "nos dieron un id inválido", que no se arregla solo, de "la consulta
    falló esta vez", que se arregla en la pasada siguiente.
    """
    api_key = getattr(settings, 'TMDB_API_KEY', None)
    if not api_key or not tmdb_id:
        return {}
    try:
        response = requests.get(
            f"{TMDB_API_BASE}/{tmdb_type}/{tmdb_id}",
            params={
                'api_key': api_key,
                'language': 'es-ES',
                # Trae también el listado de imágenes en inglés (y sin idioma) para
                # elegir la carátula original en vez de la localizada al español.
                'append_to_response': 'images',
                'include_image_language': 'en,null',
            },
            timeout=15,
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        payload = response.json() or {}
        poster_path = _pick_english_poster(payload)
        return {
            'overview': (payload.get('overview') or '').strip(),
            'public_rating': _normalize_tmdb_rating(payload.get('vote_average')),
            'available_episodes': payload.get('number_of_episodes'),
            'poster_url': f"{TMDB_IMAGE_BASE}{poster_path}" if poster_path else None,
        }
    except Exception:
        logger.exception("Error consultando metadatos en TMDB (%s %s)", tmdb_type, tmdb_id)
        return {}


def fetch_tmdb_id_by_imdb(imdb_id, expected_type=None):
    """Resuelve un id de IMDB a TMDB. Devuelve (tmdb_id, tmdb_type) o (None, None).

    Solo se usa cuando Simkl no trae `ids.tmdb`, que es raro. Con `expected_type` se
    exige que la coincidencia esté en el espacio que toca: los dos espacios de ids son
    independientes, así que un id de película colocado en una serie da un 404 en /tv/ y
    deja la obra sin carátula ni sinopsis.
    """
    api_key = getattr(settings, 'TMDB_API_KEY', None)
    if not api_key or not imdb_id:
        return None, None
    try:
        response = requests.get(
            f"{TMDB_API_BASE}/find/{imdb_id}",
            params={'api_key': api_key, 'external_source': 'imdb_id'},
            timeout=15,
        )
        response.raise_for_status()
        payload = response.json() or {}
    except Exception:
        logger.exception("Error resolviendo %s en TMDB", imdb_id)
        return None, None

    for key, tmdb_type in (('tv_results', 'tv'), ('movie_results', 'movie')):
        if expected_type and tmdb_type != expected_type:
            continue
        results = payload.get(key) or []
        if results and results[0].get('id'):
            return results[0]['id'], tmdb_type
    return None, None


def _pick_english_poster(payload):
    """Elige la carátula en inglés; si no hay, la neutral, y por último la localizada."""
    posters = (payload.get('images') or {}).get('posters') or []
    # TMDB devuelve los pósters ordenados por votos; 'en' primero, luego sin idioma.
    for wanted in ('en', None):
        for poster in posters:
            if poster.get('iso_639_1') == wanted and poster.get('file_path'):
                return poster['file_path']
    return payload.get('poster_path')


def _normalize_tmdb_rating(value):
    if value is None:
        return None
    try:
        return round(float(value), 1)
    except (TypeError, ValueError):
        return None


def _get_tmdb_metadata(cache, tmdb_type, tmdb_id, title=''):
    """Metadatos de la obra, pidiéndolos por el id corregido si hay override.

    Si TMDB no conoce el id se avisa por WARNING nombrando la obra. Antes esto se
    degradaba en silencio: la obra se quedaba sin carátula ni sinopsis y lo único que
    lo delataba era una traza de 404 en el log del cron, que ni existía hasta hace poco.
    """
    if not tmdb_id:
        return {}
    lookup_id = TMDB_METADATA_OVERRIDES.get((tmdb_type, tmdb_id), tmdb_id)
    key = (tmdb_type, lookup_id)
    if key not in cache:
        details = fetch_tmdb_media_details(tmdb_type, lookup_id)
        if details is None:
            logger.warning(
                "TMDB no conoce %s/%s (%r): la obra se queda sin carátula ni sinopsis. "
                "Si el id lo da mal la fuente, añádelo a TMDB_METADATA_OVERRIDES.",
                tmdb_type, lookup_id, title or '?',
            )
            details = {}
        cache[key] = details
    return cache[key]


def metadata_for_work(cache, media_type, tmdb_id, title=''):
    """Metadatos de una obra del modelo, traduciendo `media_type` al espacio de TMDB.

    `cache` es un dict que el llamador reutiliza entre obras para no pedir dos veces la
    misma ficha; el anime llega partido por temporada y varias entradas caen en la misma.
    """
    tmdb_type = 'tv' if media_type == 'episode' else 'movie'
    return _get_tmdb_metadata(cache, tmdb_type, tmdb_id, title)


# --- Pósters -------------------------------------------------------------------

SIMKL_POSTER_BASE = 'https://simkl.in/posters/'


def simkl_poster_url(poster_path):
    """'20/2077…' -> URL de la carátula. `_m` mide 340x510, lo mismo que la w342 de TMDB."""
    return f"{SIMKL_POSTER_BASE}{poster_path}_m.webp" if poster_path else None


def download_poster(poster_url, file_name, force=False):
    safe_name = os.path.basename(file_name or '')
    if not safe_name or safe_name != file_name:
        logger.warning("Nombre de póster rechazado: %r", file_name)
        return
    folder = os.path.join(settings.MEDIA_ROOT, 'Posters')
    os.makedirs(folder, exist_ok=True)
    file_path = os.path.join(folder, safe_name)
    if os.path.exists(file_path) and not force:
        return
    download_as_webp(poster_url, file_path, error_label=f"póster {safe_name}")


# --- Sincronización con Simkl --------------------------------------------------

def _parse_stamp(value):
    """'2026-08-01T20:08:30Z' -> datetime con tzinfo UTC. None si no se puede."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        logger.warning("Fecha ilegible de Simkl: %r", value)
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _episode_index(cache, simkl_id, is_anime):
    """Índice de episodios de una obra, desde Simkl.

    Devuelve {(temporada, episodio) del listado: {'title', 'season', 'episode'}}, donde
    `season`/`episode` son la ubicación real dentro de la obra agrupada.

    Hace falta porque Simkl parte el anime por temporada y numera en absoluto: la
    segunda temporada de una serie es otra entrada cuyos episodios empiezan en 1. Cada
    episodio declara su equivalencia en TVDB, que es la numeración que ya usan los
    registros heredados de Trakt, así que se usa esa para ubicarlos.
    """
    if not simkl_id:
        return {}
    cache_key = (simkl_id, is_anime)
    if cache_key in cache:
        return cache[cache_key]

    index = {}
    try:
        for episode in simkl.fetch_episodes(simkl_id, is_anime=is_anime):
            number = episode.get('episode')
            # Los specials repiten la numeración de los episodios normales (una serie
            # con 8 capítulos devuelve además 8 "Mini-Episode N"): si se indexaran,
            # pisarían al episodio real y se perdería su equivalencia con TVDB.
            if not number or episode.get('type') != 'episode':
                continue
            listed_season = 1 if is_anime else (episode.get('season') or 1)
            tvdb = episode.get('tvdb') or {}
            index[(listed_season, number)] = {
                'title': (episode.get('title') or '').strip(),
                'season': tvdb.get('season') or episode.get('season') or listed_season,
                'episode': tvdb.get('episode') or number,
                'aired': episode.get('aired'),
                'date': episode.get('date'),
            }
    except requests.RequestException:
        logger.warning("No se pudo traer el índice de episodios de simkl %s", simkl_id)
        raise

    cache[cache_key] = index
    return index


def _resolve_tmdb_id(ids, is_anime):
    """Saca el id de TMDB de una obra, insistiendo si el listado no lo trae.

    `/sync/all-items` devuelve los ids abreviados y las secuelas de anime suelen llegar
    sin `tmdb`; la ficha completa sí lo tiene. Antes esas obras se descartaban y la
    serie se quedaba sin sus episodios nuevos.
    """
    raw = ids.get('tmdb')
    if not raw and ids.get('simkl'):
        try:
            detail_ids = (simkl.fetch_detail(ids['simkl'], is_anime=is_anime) or {}).get('ids') or {}
        except requests.RequestException:
            logger.warning("No se pudo consultar la ficha de simkl %s", ids.get('simkl'))
            raise
        raw = detail_ids.get('tmdb')
        if raw:
            logger.info("TMDB %s recuperado de la ficha de simkl %s", raw, ids['simkl'])

    try:
        return int(raw) if raw else None
    except (TypeError, ValueError):  # en anime llega como string
        return None


def _detail_url(media_type, ids, is_anime=False):
    """Ficha en Simkl. El anime vive bajo /anime/, no bajo /tv/."""
    slug = ids.get('slug') or ''
    simkl_id = ids.get('simkl')
    if not simkl_id:
        return ''
    if is_anime:
        kind = 'anime'
    else:
        kind = 'movies' if media_type == 'movie' else 'tv'
    return f"https://simkl.com/{kind}/{simkl_id}/{slug}/" if slug else f"https://simkl.com/{kind}/{simkl_id}/"


def _series_anime_mappings():
    mappings = dict(SERIES_ANIME_MAPPINGS)
    mappings.update(getattr(settings, 'WATCHING_SERIES_ANIME_MAPPINGS', {}))
    return mappings


def _work_rows(item, media_type, episode_index):
    """Expande un ítem de Simkl a los eventos que le corresponden en el modelo.

    Devuelve [(season, episode, watched_at, título del episodio)]; para películas,
    [(None, None, fecha, '')]. La temporada y el número salen del índice cuando existe,
    que es lo que reubica las secuelas de anime en su temporada real.
    """
    if media_type == 'movie':
        watched_at = _parse_stamp(item.get('last_watched_at'))
        if item.get('anime_type') == 'movie' and item.get('show'):
            # Simkl puede agrupar futuras entregas en esta ficha. El ID de TMDB
            # corresponde a la primera película; su marca explícita da la fecha.
            watched_at = next((
                _parse_stamp(episode.get('watched_at'))
                for season in item.get('seasons') or [] if season.get('number') == 1
                for episode in season.get('episodes') or [] if episode.get('number') == 1
            ), None)
        return [(None, None, watched_at, '')] if watched_at else []

    rows = []
    ids = (item.get('show') or {}).get('ids') or {}
    translated_catalogs = {}
    def catalog(sid, is_anime=True):
        if sid not in translated_catalogs:
            translated_catalogs[sid] = simkl.fetch_episodes(sid, is_anime=is_anime)
        return translated_catalogs[sid]
    for season in item.get('seasons') or []:
        listed_season = season.get('number')
        for episode in season.get('episodes') or []:
            watched_at = _parse_stamp(episode.get('watched_at'))
            listed_episode = episode.get('number')
            if listed_season is None or not listed_episode or not watched_at:
                continue
            placement = episode_index.get((listed_season, listed_episode)) or {}
            # La equivalencia explícita del evento manda sobre su categoría y catálogo.
            placement = dict(placement, **(episode.get('tvdb') or {}))
            mappings = _series_anime_mappings()
            if not episode.get('tvdb') and (ids.get('imdb'), listed_season) in mappings:
                try:
                    target = resolve_series_anime(ids['imdb'], listed_season, listed_episode, catalog)
                    placement = {'season': target.season, 'episode': target.episode}
                except UnresolvedEpisode as exc:
                    logger.warning("Episodio sin resolver en mapeo de anime (%s): se omite.", exc)
                    continue
            rows.append((
                placement.get('season') or listed_season,
                placement.get('episode') or listed_episode,
                watched_at,
                placement.get('title') or '',
            ))
    return rows


def refresh_watching_from_simkl(full=False):
    """Sincroniza el historial desde Simkl.

    Gatea con /sync/activities: si Simkl no reporta cambios, no descarga nada (la
    documentación advierte que pedir /sync/all-items en un timer puede costar la
    suspensión de la app). Con `full=True` ignora el gate y pide todo, que es la
    única forma de saber qué se borró del otro lado.

    Nunca toca la fecha de los registros heredados de Trakt: para lo ya visto, las
    fechas de Trakt son las reales y las de Simkl pueden venir de una importación.
    """
    state = SimklSyncState.load()
    activities = simkl.fetch_activities()
    stamp = activities.get('all')
    needs_baseline = bool(state.pending_ids and not state.entry_pending)

    if not full and not needs_baseline and stamp and stamp == state.last_activity_at:
        logger.info("Simkl sin cambios desde %s: no se descarga nada.", stamp)
        return 0

    date_from = None if full or needs_baseline else (state.last_activity_at or None)
    payload = simkl.fetch_all_items(date_from=date_from)

    prepared, skipped = _prepare_sync_items(payload)
    rating_changes = ()
    previous_activity = _parse_stamp(state.last_activity_at)
    if previous_activity and any(
        rated_at and rated_at > previous_activity
        for rated_at in (
            _parse_stamp((activities.get(group) or {}).get('rated_at'))
            for group in ('tv_shows', 'anime', 'movies')
        )
    ):
        rating_changes, rating_skipped = _prepare_sync_items(
            simkl.fetch_ratings(state.last_activity_at), ratings_only=True,
        )
        if rating_skipped:
            logger.warning('Se omitieron %s calificaciones sin identidad de TMDB.', rating_skipped)
    return _apply_sync_items(prepared, skipped, state, stamp, full, date_from, rating_changes)


def _prepare_sync_items(payload, *, ratings_only=False):
    """Resolver catálogos y metadatos sin mantener bloqueada la base de datos."""
    prepared = []
    skipped = 0
    tmdb_cache = {}
    episode_cache = {}
    existing_keys = set() if ratings_only else set(WatchedItem.objects.values_list('dedup_key', flat=True))
    movies_by_tmdb = {}
    for tid, imdb, mtitle in WatchedItem.objects.filter(media_type='movie').values_list('tmdb_id', 'imdb_id', 'title'):
        if tid:
            movies_by_tmdb[tid] = (imdb or '', (mtitle or '').strip().casefold())
    stable_ids = {}
    for sid, tid in WatchedItem.objects.filter(media_type='episode', simkl_id__isnull=False).values_list('simkl_id', 'tmdb_id'):
        stable_ids.setdefault(sid, set()).add(tid)
    anime_mappings = _series_anime_mappings()

    for group_key, group_media_type, is_anime in SIMKL_GROUPS:
        for item in payload.get(group_key) or []:
            media = item.get('show') or item.get('movie') or {}
            ids = media.get('ids') or {}
            # Algunas integraciones devuelven anime dentro de shows.
            item_is_anime = group_media_type == 'episode' and (
                is_anime or bool(item.get('anime_type') or item.get('mapped_tvdb_seasons'))
                or any(ids.get(key) for key in ('mal', 'anilist', 'anidb', 'kitsu'))
            )
            media_type = 'movie' if item_is_anime and item.get('anime_type') == 'movie' else group_media_type
            tmdb_type = 'movie' if media_type == 'movie' else 'tv'

            previous = stable_ids.get(ids.get('simkl'), set()) if media_type == 'episode' else set()
            tmdb_id = (SIMKL_WORK_OVERRIDES.get(ids.get('simkl')) if media_type == 'episode' else None)
            if media_type == 'episode':
                translated_ids = {SIMKL_WORK_OVERRIDES[m['simkl_id']]
                                  for (identifier, season), m in anime_mappings.items()
                                  if identifier == ids.get('imdb') and m['simkl_id'] in SIMKL_WORK_OVERRIDES
                                  and any(s.get('number') == season for s in item.get('seasons') or [])}
                if len(translated_ids) == 1:
                    tmdb_id = next(iter(translated_ids))
            tmdb_id = tmdb_id or (next(iter(previous)) if len(previous) == 1 else None)
            tmdb_id = tmdb_id or _resolve_tmdb_id(ids, item_is_anime)
            if not tmdb_id:
                tmdb_id, _ = fetch_tmdb_id_by_imdb(ids.get('imdb'), expected_type=tmdb_type)
            if tmdb_id and media_type == 'episode' and tmdb_id in movies_by_tmdb:
                # Es una película que Simkl cataloga como serie de un episodio.
                # Los espacios de IDs de película y serie en TMDB son distintos:
                # solo descartar si coincide realmente con la película (mismo imdb
                # o serie de <=1 episodio con el mismo título).
                movie_imdb, movie_title = movies_by_tmdb[tmdb_id]
                item_imdb = (ids.get('imdb') or '').strip()
                item_title = (media.get('title') or '').strip().casefold()
                same_imdb = bool(item_imdb and movie_imdb and item_imdb == movie_imdb)
                single_ep_same_title = (
                    (item.get('total_episodes_count') or 0) <= 1
                    and bool(item_title and movie_title and item_title == movie_title)
                )
                if same_imdb or single_ep_same_title:
                    continue
            if not tmdb_id:
                logger.warning(
                    "Sin id de TMDB para %r (simkl=%s, imdb=%s): se omite.",
                    media.get('title'), ids.get('simkl'), ids.get('imdb'),
                )
                skipped += 1
                continue

            if ratings_only:
                prepared.append((group_key, media_type, item_is_anime, item, media, ids,
                                 tmdb_id, {}, [], {}))
                continue
            episode_index = (
                _episode_index(episode_cache, ids.get('simkl'), item_is_anime)
                if media_type == 'episode' else {}
            )
            rows = _work_rows(item, media_type, episode_index)
            if ids.get('simkl') in SIMKL_MISMATCHED_ENTRIES:
                rows = [(season, episode, watched_at, '') for season, episode, watched_at, _ in rows]
            has_new_rows = any(
                WatchedItem.build_dedup_key(media_type, tmdb_id, season, episode) not in existing_keys
                for season, episode, _, _ in rows
            )
            needs_available = media_type == 'episode' and not item.get('total_episodes_count')
            metadata = (
                _get_tmdb_metadata(tmdb_cache, tmdb_type, tmdb_id, (media.get('title') or '').strip())
                if rows and (has_new_rows or needs_available) else {}
            )
            prepared.append((group_key, media_type, item_is_anime, item, media, ids,
                             tmdb_id, episode_index, rows, metadata))
    return prepared, skipped


@transaction.atomic
def _apply_sync_items(prepared, skipped, state, stamp, full, date_from, rating_changes=()):
    _repair_work_identities()

    existing = {
        item.dedup_key: item
        for item in WatchedItem.objects.only(
            'id', 'dedup_key', 'watched_at', 'source', 'user_rating', 'episode_title',
            'tmdb_id', 'simkl_id', 'part_title', 'part_poster',
        )
    }
    # Título ya establecido para cada obra. Simkl nombra distinto que Trakt (sobre todo
    # el anime: "Youjo Senki II" por "Saga of Tanya the Evil"), y como la tarjeta toma el
    # título del evento más reciente, un episodio nuevo le cambiaría el nombre a la serie.
    # Lo mismo con el año de estreno, que alimenta el gráfico de décadas.
    known_works = {
        (mtype, tmdb_id): (title, year)
        for mtype, tmdb_id, title, year in WatchedItem.objects.exclude(tmdb_id__isnull=True)
        .order_by('watched_at')
        .values_list('media_type', 'tmdb_id', 'title', 'year')
    }
    created = 0
    updated = 0
    seen_keys = set()
    queued_posters = set()
    touched_works = {}  # (media_type, tmdb_id) -> datos de la obra en Simkl
    entry_pending = {} if date_from is None else dict(state.entry_pending)
    touched_pending = {}
    for group_key, media_type, item_is_anime, item, media, ids, tmdb_id, episode_index, rows, metadata in prepared:
        # Antes del corte por `rows`: el cour que se está emitiendo aún no tiene
        # ningún episodio visto, y es justo el que dice que la obra sigue en curso.
        if media_type == 'episode':
            entry_key = str(ids.get('simkl') or f'{group_key}:{tmdb_id}')
            last_pending = _last_pending_episode(item, episode_index) if item.get('status') == 'watching' else None
            previous_pending = touched_pending.get(entry_key, {}).get('last_pending')
            last_pending = max(filter(None, (last_pending, previous_pending)), default=None)
            touched_pending[entry_key] = {
                'tmdb_id': tmdb_id, 'pending': last_pending is not None, 'last_pending': last_pending,
            }

        if not rows:
            continue

        mismatched = ids.get('simkl') in SIMKL_MISMATCHED_ENTRIES
        # Se acumula: varias entradas de Simkl pueden mapear a una sola obra nuestra
        # (el anime viene partido por temporada). Si se sobrescribiera, los
        # contadores de una secuela pasarían por los de la serie entera.
        work = touched_works.setdefault((media_type, tmdb_id), {
            'watched_episodes_count': 0, 'available_episodes': 0,
            'entries': {},
        })
        if not mismatched:
            entry = work['entries'].setdefault(ids.get('simkl') or (group_key, str(ids)), [0, 0])
            entry[0] = max(entry[0], item.get('watched_episodes_count') or 0)
            entry[1] = max(entry[1], _available_episodes(item, metadata) or 0)
            work['watched_episodes_count'] = sum(e[0] for e in work['entries'].values())
            work['available_episodes'] = sum(e[1] for e in work['entries'].values())

        known_title, known_year = known_works.get((media_type, tmdb_id), (None, None))
        # El arco solo tiene sentido en anime: una serie normal es una sola ficha en
        # Simkl, y su carátula de Simkl no debe reemplazar a la de TMDB.
        part = ('', '')
        if media_type == 'episode' and item_is_anime and not mismatched:
            part = ((media.get('title') or '').strip(), media.get('poster') or '')

        for season, episode, watched_at, episode_title in rows:
            dedup_key = WatchedItem.build_dedup_key(media_type, tmdb_id, season, episode)
            seen_keys.add(dedup_key)
            known = existing.get(dedup_key)

            if known is not None:
                # Solo se corrige lo que vino de Simkl: los registros de Trakt
                # conservan su fecha, que es la real, y no pertenecen a ningún arco.
                if known.source != 'simkl':
                    continue
                fields = []
                if known.watched_at != watched_at:
                    known.watched_at = watched_at
                    fields.append('watched_at')
                    updated += 1
                # Rellena el arco de lo guardado antes de que existiera el campo, y lo
                # sigue si Simkl cambia la carátula.
                if (known.part_title, known.part_poster) != part:
                    known.part_title, known.part_poster = part
                    fields += ['part_title', 'part_poster']
                if fields:
                    known.save(update_fields=fields)
                _queue_part_poster(known, queued_posters)
                continue

            watched = WatchedItem.objects.create(
                dedup_key=dedup_key,
                source='simkl',
                media_type=media_type,
                title=known_title or (media.get('title') or '').strip() or 'Sin título',
                episode_title=episode_title,
                season=season,
                episode=episode,
                year=known_year or media.get('year'),
                overview=metadata.get('overview', ''),
                public_rating=metadata.get('public_rating'),
                watched_at=watched_at,
                tmdb_id=tmdb_id,
                imdb_id=ids.get('imdb') or '',
                simkl_id=ids.get('simkl'),
                detail_url=_detail_url(media_type, ids, item_is_anime),
                part_title=part[0],
                part_poster=part[1],
            )
            existing[dedup_key] = watched
            created += 1

            poster_path = os.path.join(settings.MEDIA_ROOT, 'Posters', watched.poster_name)
            if (
                watched.poster_name not in queued_posters
                and not os.path.exists(poster_path)
                and metadata.get('poster_url')
            ):
                queued_posters.add(watched.poster_name)
                transaction.on_commit(lambda url=metadata['poster_url'], name=watched.poster_name: download_poster(url, name))
            _queue_part_poster(watched, queued_posters)

    _update_work_aggregates(touched_works)
    _update_work_ratings(prepared, rating_changes)
    deleted = _reconcile(seen_keys) if full and not skipped else 0

    # Conservar los cours no modificados durante una sincronización incremental.
    if skipped:
        entry_pending = dict(state.entry_pending, **entry_pending)
    entry_pending.update(touched_pending)
    state.entry_pending = entry_pending
    pending_works = _pending_work_ids(entry_pending)
    state.pending_ids = ','.join(str(tmdb_id) for tmdb_id in sorted(pending_works))
    if stamp:
        state.last_activity_at = stamp
    state.save(update_fields=['last_activity_at', 'pending_ids', 'entry_pending', 'last_synced_at'])

    logger.info(
        "Simkl sincronizado: %s nuevos, %s con fecha corregida, %s eliminados, %s omitidos",
        created, updated, deleted, skipped,
    )
    return created


def _queue_part_poster(row, queued_posters=None):
    """Baja la carátula del arco al confirmar la transacción, si aún no está en disco."""
    name = row.part_poster_name
    if not name or (queued_posters is not None and name in queued_posters):
        return
    if os.path.exists(os.path.join(settings.MEDIA_ROOT, 'Posters', name)):
        return
    if queued_posters is not None:
        queued_posters.add(name)
    poster_url = simkl_poster_url(row.part_poster)
    transaction.on_commit(lambda url=poster_url, fname=name: download_poster(url, fname))


def _available_episodes(item, metadata):
    """Total del catálogo; el estado Viendo se calcula aparte por temporada."""
    return item.get('total_episodes_count') or metadata.get('available_episodes')


def _update_work_aggregates(touched_works):
    """Actualiza episodios vistos y disponibles en todas las filas de cada obra.

    Los episodios vistos se cuentan en local y no se toman de Simkl a secas: Simkl
    arrancó vacío, así que su `watched_episodes_count` de una serie vieja solo
    refleja lo nuevo.
    """
    episode_tmdbs = [tmdb_id for media_type, tmdb_id in touched_works if media_type == 'episode']
    local_counts = (
        dict(
            WatchedItem.objects
            .filter(media_type='episode', tmdb_id__in=episode_tmdbs)
            .values('tmdb_id')
            .annotate(total=Count('id'))
            .values_list('tmdb_id', 'total')
        )
        if episode_tmdbs else {}
    )
    for (media_type, tmdb_id), data in touched_works.items():
        rows = WatchedItem.objects.filter(media_type=media_type, tmdb_id=tmdb_id)
        updates = {}

        if media_type == 'episode':
            local_count = local_counts.get(tmdb_id, 0)
            updates['total_episodes'] = max(local_count, data['watched_episodes_count'])
            if data['available_episodes']:
                updates['available_episodes'] = data['available_episodes']
        if updates:
            rows.exclude(**updates).update(**updates)


def _update_work_ratings(prepared, rating_changes):
    """Aplica una nota por obra. Una eliminación explícita llega por el delta."""
    ratings = {}
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    for entries, explicit_changes in ((prepared, False), (rating_changes, True)):
        for _, media_type, _, item, _, ids, tmdb_id, _, _, _ in entries:
            if ids.get('simkl') in SIMKL_MISMATCHED_ENTRIES or 'user_rating' not in item:
                continue
            rating = item['user_rating']
            valid_rating = type(rating) is int and 1 <= rating <= 10
            if not valid_rating and not (explicit_changes and rating is None):
                continue
            key = (media_type, tmdb_id)
            rated_at = _parse_stamp(item.get('user_rated_at'))
            priority = (explicit_changes, rated_at or oldest)
            if key not in ratings or priority > ratings[key][0]:
                ratings[key] = (priority, rating)

    changed = 0
    for (media_type, tmdb_id), (_, rating) in ratings.items():
        changed += WatchedItem.objects.filter(media_type=media_type, tmdb_id=tmdb_id).exclude(
            user_rating=rating,
        ).update(user_rating=rating)
    return changed


def _reconcile(seen_keys):
    """Borra lo que ya no está en Simkl, solo entre las filas cuya fuente es Simkl.

    Los registros heredados de Trakt no están en Simkl por definición: borrarlos
    arrasaría el historial. Y si "sobrara" una fracción grande de los de Simkl es
    señal de un pull anómalo, así que tampoco se borra en masa.
    """
    simkl_rows = dict(
        WatchedItem.objects.filter(source='simkl').values_list('dedup_key', 'id')
    )
    stale = [row_id for key, row_id in simkl_rows.items() if key not in seen_keys]
    if not stale:
        return 0
    if len(stale) > max(5, len(simkl_rows) // 5):
        logger.warning(
            "Reconciliación abortada: %s de %s filas de Simkl marcadas como sobrantes.",
            len(stale), len(simkl_rows),
        )
        return 0
    deleted, _ = WatchedItem.objects.filter(id__in=stale).delete()
    return deleted


def _last_pending_episode(item, episode_index):
    """Pendiente posterior: emitido, o de la misma temporada que ya se está viendo.

    Una temporada/cour futuro sin estrenar no reactiva una obra terminada.
    Los huecos históricos anteriores al episodio más avanzado no la reactivan.
    """
    watched = [
        (season.get('number'), episode.get('number'))
        for season in item.get('seasons') or []
        for episode in season.get('episodes') or []
        if season.get('number') is not None and episode.get('number') and episode.get('watched_at')
    ]
    last = max(watched) if watched else None
    now = datetime.now(timezone.utc)
    def eligible(key, episode):
        if last and key <= last:
            return False
        date = _parse_stamp(episode.get('date'))
        aired = episode.get('aired') is True or (episode.get('aired') is None and date and date <= now)
        return bool(aired or (last and key[0] == last[0]))
    return max((
        (episode.get('season', key[0]), episode.get('episode', key[1]))
        for key, episode in episode_index.items() if eligible(key, episode)
    ), default=None)


def _pending_work_ids(entry_pending):
    """Compara cada arco con el avance conocido de toda la serie."""
    candidates = [entry for entry in entry_pending.values() if entry['pending']]
    latest_seen = {}
    watched = WatchedItem.objects.filter(
        media_type='episode', tmdb_id__in={entry['tmdb_id'] for entry in candidates},
        season__isnull=False, episode__isnull=False,
    ).order_by('tmdb_id', '-season', '-episode').values_list('tmdb_id', 'season', 'episode')
    for tmdb_id, season, episode in watched:
        latest_seen.setdefault(tmdb_id, (season, episode))
    return {
        entry['tmdb_id'] for entry in candidates
        if not entry.get('last_pending')
        or tuple(entry['last_pending']) > latest_seen.get(entry['tmdb_id'], (0, 0))
    }


def _repair_work_identities():
    """Repara solo identidades verificadas, sin fusionar la serie Bleach original.

    Conservar filas de Trakt y sus fechas tiene prioridad ante una colisión.
    El cambio es idempotente y forma parte de la transacción del sync.
    """
    for sid, target in SIMKL_WORK_OVERRIDES.items():
        for row in WatchedItem.objects.filter(media_type='episode', simkl_id=sid).exclude(tmdb_id=target):
            key = WatchedItem.build_dedup_key('episode', target, row.season, row.episode)
            duplicate = WatchedItem.objects.filter(dedup_key=key).first()
            if duplicate:
                if row.source == 'trakt' and duplicate.source != 'trakt':
                    duplicate.delete()
                elif row.source != 'trakt':
                    row.delete()
                    continue
                else:
                    # Dos eventos históricos: no destruir ninguno automáticamente.
                    logger.warning('Identidad ambigua en %s: se conserva el historial', key)
                    continue
            row.tmdb_id = target
            row.dedup_key = key
            row.save(update_fields=['tmdb_id', 'dedup_key'])
