import os
from datetime import datetime, timezone
from pathlib import Path

import requests
from django.core.management.base import BaseCommand, CommandError

from watching import simkl
from watching.nuvio_bridge import make_receiver, open_queue, resolve_video


def watched_stamp(library, target):
    for entry in library.get(target.catalog, []):
        if (entry.get('show') or {}).get('ids', {}).get('simkl') != target.simkl_id:
            continue
        for season in entry.get('seasons') or []:
            if season.get('number') == target.season:
                for episode in season.get('episodes') or []:
                    if episode.get('number') == target.number and episode.get('watched_at'):
                        return episode['watched_at']
    return None


def verify_catalog(target):
    is_anime = target.catalog == 'anime'
    matches = []
    for episode in simkl.fetch_episodes(target.simkl_id, is_anime=is_anime):
        if episode.get('type') != 'episode' or episode.get('episode') != target.number:
            continue
        if is_anime:
            tvdb = episode.get('tvdb') or {}
            if (tvdb.get('season'), tvdb.get('episode')) != (target.tvdb_season, target.tvdb_number):
                continue
        elif episode.get('season') != target.season:
            continue
        matches.append(episode)
    if len(matches) != 1:
        raise CommandError('El catálogo actual de Simkl no confirma una equivalencia única.')
    return matches[0].get('title') or f'T{target.tvdb_season:02d}E{target.tvdb_number:02d}'


def submit_episode(target, watched_at):
    episode = {'number': target.number, 'watched_at': watched_at}
    work = {'ids': {'simkl': target.simkl_id}, 'watched_at': watched_at}
    if target.catalog == 'anime':
        work['episodes'] = [episode]
    else:
        work['seasons'] = [{'number': target.season, 'episodes': [episode]}]
    response = requests.post(
        f'{simkl.API_BASE}/sync/history',
        params={
            'client_id': simkl._client_id(), 'app-name': simkl.APP_NAME, 'app-version': simkl.APP_VERSION,
        },
        headers={'User-Agent': simkl.USER_AGENT, 'Authorization': f'Bearer {simkl._access_token()}'},
        json={target.catalog: [work]},
        timeout=20,
    )
    if not response.ok:
        raise CommandError(f'Simkl respondió HTTP {response.status_code}. El candidato sigue pendiente.')
    outcome = response.json()
    if any((outcome.get('not_found') or {}).values()):
        raise CommandError('Simkl no pudo identificar el episodio. El candidato sigue pendiente.')
    if (outcome.get('added') or {}).get('episodes') not in (0, 1):
        raise CommandError('La respuesta de Simkl no confirmó el número de episodios.')


class Command(BaseCommand):
    help = 'Recibe eventos locales de Nuvio y permite revisar recuperaciones para Simkl.'

    def add_arguments(self, parser):
        root = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share')
        parser.add_argument('--queue', type=Path, default=root / 'johanfer-mitv' / 'nuvio.sqlite3')
        actions = parser.add_subparsers(dest='action', required=True)
        receiver = actions.add_parser('serve', help='Sirve el complemento en este equipo.')
        receiver.add_argument('--port', type=int, default=18769)
        actions.add_parser('pending', help='Muestra los candidatos guardados.')
        actions.add_parser('audit', help='Compara los candidatos con Simkl sin registrar visualizaciones.')
        confirm = actions.add_parser('confirm', help='Comprueba un candidato contra el historial de Simkl.')
        confirm.add_argument('candidate_id', type=int)
        confirm.add_argument('--apply', action='store_true', help='Confirma y envía la marca si falta.')

    def handle(self, *args, **options):
        path = options['queue']
        if options['action'] == 'serve':
            server, url = make_receiver(path, options['port'])
            with server:
                self.stdout.write(url, ending='\n')
                self.stdout.flush()
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
            return

        with open_queue(path) as db:
            if options['action'] in ('pending', 'audit'):
                rows = list(db.execute('SELECT * FROM candidates WHERE confirmed_at IS NULL ORDER BY id'))
            else:
                row = db.execute('SELECT * FROM candidates WHERE id=?', (options['candidate_id'],)).fetchone()
        if options['action'] in ('pending', 'audit'):
            self.show_candidates(rows, check_simkl=options['action'] == 'audit')
            return
        if row is None:
            raise CommandError('No existe ese candidato.')
        if row['confirmed_at']:
            self.stdout.write(f"Ya confirmado en Simkl el {row['confirmed_at']}.")
            return
        target = resolve_video(row['video'])
        if target is None:
            raise CommandError('Este vídeo necesita una equivalencia de catálogo verificada.')

        try:
            title = verify_catalog(target)
            stamp = simkl.fetch_activities().get('all')
            present = watched_stamp(simkl.fetch_all_items(), target)
            if not options['apply']:
                state = f'visto en Simkl el {present}' if present else 'ausente en Simkl'
                self.stdout.write(f"{title} · {target.key} · {row['watched_at']} · {state}")
                return
            if not present:
                submit_episode(target, row['watched_at'])
                present = watched_stamp(simkl.fetch_all_items(date_from=stamp), target)
        except (requests.RequestException, ValueError):
            raise CommandError('No se pudo verificar Simkl. El candidato sigue pendiente.') from None
        if not present:
            raise CommandError('El historial aún no confirma el episodio. El candidato sigue pendiente.')
        with open_queue(path) as db:
            db.execute(
                'UPDATE candidates SET confirmed_at=? WHERE id=?',
                (datetime.now(timezone.utc).isoformat(timespec='seconds'), row['id']),
            )
        self.stdout.write(f'{title} · visto en Simkl el {present}.')

    def show_candidates(self, rows, *, check_simkl):
        if not rows:
            self.stdout.write('No hay candidatos guardados.')
            return
        resolved = [(row, resolve_video(row['video'])) for row in rows]
        library = None
        if check_simkl and any(target for _, target in resolved):
            try:
                simkl.fetch_activities()
                library = simkl.fetch_all_items()
            except (requests.RequestException, ValueError):
                raise CommandError('No se pudo consultar el historial de Simkl.') from None
        matches = 0
        for row, target in resolved:
            if library is not None and target and watched_stamp(library, target):
                matches += 1
                continue
            progress = row['position_ms'] * 100 / row['duration_ms']
            identity = target.key if target else 'sin equivalencia verificada'
            self.stdout.write(f"{row['id']} · {row['video']} · {row['watched_at']} · {progress:.1f}% · {identity}")
        if check_simkl:
            self.stdout.write(f'Ya vistos en Simkl: {matches}. Para revisión: {len(rows) - matches}.')
