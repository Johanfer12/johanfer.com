"""Receptor local del protocolo player de Nuvio y cola de recuperaciones."""

import json
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import NamedTuple
from urllib.parse import parse_qs, unquote, urlsplit


class SimklEpisode(NamedTuple):
    catalog: str
    simkl_id: int
    season: int
    number: int
    tvdb_season: int
    tvdb_number: int

    @property
    def key(self):
        return f'{self.catalog}:{self.simkl_id}:{self.season}:{self.number}'


# Las fichas de Kitsu y los cour se verifican con el catálogo en vivo al recuperar.
# Castlevania de Kitsu solo cubre la primera temporada. La IMDb abarca toda la serie.
SERIES_IDS = {
    'tt6517102': ('shows', 688558, None),
    'tt2359704': ('anime', 2754038, 6),
    'tt7441658': ('anime', 2829490, 2),
}
ANIME_IDS = {
    'kitsu:13529': ('shows', 688558, 1),
    'kitsu:49847': ('anime', 2754038, 6),
    'mal:61469': ('anime', 2754038, 6),
    'anilist:190327': ('anime', 2754038, 6),
    'mal:61967': ('anime', 2829490, 2),
    'anilist:195604': ('anime', 2829490, 2),
}
SERIES_VIDEO = re.compile(r'(tt[0-9]+):([0-9]{1,3}):([1-9][0-9]{0,4})')
ANIME_VIDEO = re.compile(r'((?:kitsu|mal|anilist):[0-9]+):([1-9][0-9]{0,4})')


def resolve_video(video):
    """Traduce solamente coordenadas cuyo origen y catálogo conocemos."""
    series = SERIES_VIDEO.fullmatch(video)
    if series and series[1] in SERIES_IDS:
        catalog, simkl_id, expected_season = SERIES_IDS[series[1]]
        season, number = int(series[2]), int(series[3])
        if expected_season is None or season == expected_season:
            native_season = 1 if catalog == 'anime' else season
            return SimklEpisode(catalog, simkl_id, native_season, number, season, number)
    anime = ANIME_VIDEO.fullmatch(video)
    if anime and anime[1] in ANIME_IDS:
        catalog, simkl_id, season = ANIME_IDS[anime[1]]
        number = int(anime[2])
        if anime[1] != 'kitsu:13529' or number <= 4:
            return SimklEpisode(catalog, simkl_id, 1, number, season, number)
    return None


@contextmanager
def open_queue(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS manifest (
                    id INTEGER PRIMARY KEY CHECK (id = 1), token TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    video TEXT PRIMARY KEY, started_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS candidates (
                    id INTEGER PRIMARY KEY, identity TEXT UNIQUE NOT NULL,
                    video TEXT NOT NULL, watched_at TEXT NOT NULL,
                    position_ms INTEGER NOT NULL, duration_ms INTEGER NOT NULL,
                    confirmed_at TEXT
                );
            """)
            yield db
    finally:
        db.close()


def addon_token(path):
    with open_queue(path) as db:
        db.execute('INSERT OR IGNORE INTO manifest VALUES (1, ?)', (secrets.token_urlsafe(24),))
        return db.execute('SELECT token FROM manifest WHERE id=1').fetchone()['token']


def record_event(db, video, action, position, duration, now=None):
    now = now or datetime.now(timezone.utc)
    if action == 'start':
        db.execute('DELETE FROM sessions WHERE started_at < ?', ((now - timedelta(hours=12)).isoformat(),))
        db.execute('INSERT OR REPLACE INTO sessions VALUES (?, ?)', (video, now.isoformat()))
    if action != 'stop':
        return
    session = db.execute('DELETE FROM sessions WHERE video=? RETURNING started_at', (video,)).fetchone()
    if session is None or position * 100 < duration * 80:
        return
    if now - datetime.fromisoformat(session['started_at']) > timedelta(hours=12):
        return
    target = resolve_video(video)
    identity = target.key if target else f'nuvio:{video}'
    db.execute(
        'INSERT OR IGNORE INTO candidates (identity, video, watched_at, position_ms, duration_ms) '
        'VALUES (?, ?, ?, ?, ?)',
        (identity, video, now.isoformat(timespec='seconds'), position, duration),
    )


MANIFEST = {
    'id': 'com.johanfer.mitv.tracking',
    'version': '1.0.0',
    'name': 'Mi TV · registro local',
    'description': 'Detecta episodios que necesitan revisión para sincronizar con Simkl.',
    'types': ['series', 'anime'],
    'resources': [{'name': 'player', 'types': ['series', 'anime']}],
    'catalogs': [],
}


def make_receiver(path, port):
    token = addon_token(path)

    class Receiver(BaseHTTPRequestHandler):
        def do_GET(self):
            # El Host exacto protege contra DNS rebinding. La ruta es privada por instalación.
            if self.headers.get('Host') != f'127.0.0.1:{self.server.server_port}':
                self.send_error(403)
                return
            parts = urlsplit(self.path).path.removeprefix('/').split('/')
            if len(parts) < 2 or not secrets.compare_digest(parts[0], token):
                self.send_error(404)
                return
            if parts[1:] == ['manifest.json']:
                self.reply(MANIFEST)
                return
            if len(parts) != 5 or parts[1] != 'player' or parts[2] not in MANIFEST['types']:
                self.send_error(404)
                return
            video = unquote(parts[3])
            if not re.fullmatch(r'[0-9A-Za-z_.:-]{1,160}', video) or not parts[4].endswith('.json'):
                self.send_error(400)
                return
            fields = parse_qs(parts[4].removesuffix('.json'))
            try:
                action, = fields['action']
                position, = fields['currentTime']
                duration, = fields['duration']
                position, duration = int(position), int(duration)
                if (
                    action not in ('start', 'pause', 'stop')
                    or not 0 < duration <= 86400000
                    or not 0 <= position <= duration + 2000
                ):
                    raise ValueError
            except (KeyError, ValueError):
                self.send_error(400)
                return
            with open_queue(path) as db:
                record_event(db, video, action, min(position, duration), duration)
            self.reply({})

        def reply(self, payload):
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', port), Receiver)
    return server, f'http://127.0.0.1:{server.server_port}/{token}/manifest.json'
