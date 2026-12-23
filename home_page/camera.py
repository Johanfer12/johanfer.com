"""Vistas privadas de GatoVisión (cámara USB bajo demanda + sensor + galería).

Solo accesibles para el superusuario. Hablan con el demonio local
`johanfer-cam` (127.0.0.1:8091), que enciende los puertos USB y ustreamer
mientras haya al menos una pestaña activa y los apaga al quedarse sin visores.
Las capturas del sensor de movimiento se guardan fuera de /media/ y solo se
sirven aquí tras validar la sesión del superusuario.
"""
import json
import logging
import os
from pathlib import Path
import re
import shutil
from urllib.error import URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from Bookshelf.http_utils import superuser_required

logger = logging.getLogger(__name__)

DEFAULT_DAEMON_URL = 'http://127.0.0.1:8091'
DEFAULT_CAPTURE_DIR = os.getenv('CAM_CAPTURE_DIR', '/home/johan/gatovision_captures')
DAEMON_TIMEOUT = 4.0

DAY_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
PHOTO_RE = re.compile(r'^[0-9A-Za-z_-]+\.jpg$')


def _daemon_url(path):
    base = getattr(settings, 'CAM_DAEMON_URL', DEFAULT_DAEMON_URL).rstrip('/')
    return f'{base}{path}'


def _capture_dir():
    return Path(getattr(settings, 'CAM_CAPTURE_DIR', DEFAULT_CAPTURE_DIR))


def _call_daemon(method, path, payload=None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = Request(_daemon_url(path), data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=DAEMON_TIMEOUT) as resp:
            return json.loads(resp.read().decode('utf-8')), resp.status
    except (URLError, OSError, ValueError) as exc:
        logger.warning('No se pudo contactar al demonio de cámara (%s %s): %s', method, path, exc)
        return {
            'state': 'unavailable',
            'usb_on': False,
            'viewers': 0,
            'uptime_s': 0,
            'last_error': 'El servicio de cámara no está disponible en este servidor.',
        }, 503


def _read_request_data(request):
    if (request.content_type or '').startswith('application/json'):
        if request.body:
            try:
                body = json.loads(request.body.decode('utf-8'))
                if isinstance(body, dict):
                    return body
            except ValueError:
                pass
        return {}
    return request.POST


def _extract_viewer_id(request):
    data = _read_request_data(request)
    return str(data.get('viewer_id') or '').strip()[:64]


def _is_superuser(request):
    user = getattr(request, 'user', None)
    return bool(user and user.is_authenticated and user.is_superuser)


def _safe_photo_path(day, filename):
    if not DAY_RE.match(day or '') or not PHOTO_RE.match(filename or ''):
        return None
    base = _capture_dir().resolve()
    target = (base / day / filename).resolve()
    if not target.is_relative_to(base):
        return None
    return target


def _safe_day_path(day):
    if not DAY_RE.match(day or ''):
        return None
    base = _capture_dir().resolve()
    target = (base / day).resolve()
    if not target.is_relative_to(base) or target == base:
        return None
    return target


def _parse_photo_meta(filename):
    """Extrae hora (HH:MM:SS) y motivo (Movimiento/Cambio) del nombre HH-MM-SS_mov_1.jpg."""
    stem = filename[:-4] if filename.lower().endswith('.jpg') else filename
    parts = stem.split('_')
    time_label = parts[0].replace('-', ':') if parts else stem
    reason = 'Movimiento'
    if len(parts) >= 2 and parts[1] == 'cam':
        reason = 'Cambio'
    return time_label, reason


@never_cache
@superuser_required
@require_GET
def camera_view(request):
    return render(request, 'camera.html')


@never_cache
@require_GET
def camera_auth(request):
    """Subpetición interna de Nginx (`auth_request`) para autorizar /stream y /snapshot."""
    if _is_superuser(request):
        return HttpResponse(status=204)
    return HttpResponse(status=401)


@never_cache
@require_GET
def camera_status(request):
    if not _is_superuser(request):
        return JsonResponse({'error': 'unauthorized'}, status=401)
    payload, status = _call_daemon('GET', '/status')
    return JsonResponse(payload, status=status)


@never_cache
@require_POST
def camera_heartbeat(request):
    if not _is_superuser(request):
        return JsonResponse({'error': 'unauthorized'}, status=401)
    viewer_id = _extract_viewer_id(request)
    if not viewer_id:
        return JsonResponse({'error': 'missing_viewer_id'}, status=400)
    payload, status = _call_daemon('POST', '/heartbeat', {'viewer_id': viewer_id})
    return JsonResponse(payload, status=status)


@never_cache
@require_POST
def camera_leave(request):
    if not _is_superuser(request):
        return JsonResponse({'error': 'unauthorized'}, status=401)
    viewer_id = _extract_viewer_id(request)
    payload, status = _call_daemon('POST', '/leave', {'viewer_id': viewer_id})
    return JsonResponse(payload, status=status)


@never_cache
@require_POST
def camera_stop(request):
    if not _is_superuser(request):
        return JsonResponse({'error': 'unauthorized'}, status=401)
    payload, status = _call_daemon('POST', '/stop', {})
    return JsonResponse(payload, status=status)


@never_cache
@require_POST
def camera_motion_toggle(request):
    if not _is_superuser(request):
        return JsonResponse({'error': 'unauthorized'}, status=401)
    data = _read_request_data(request)
    raw = data.get('enabled')
    if isinstance(raw, bool):
        enabled = raw
    elif isinstance(raw, str):
        enabled = raw.strip().lower() in ('1', 'true', 'yes', 'on')
    else:
        return JsonResponse({'error': 'missing_enabled'}, status=400)
    payload, status = _call_daemon('POST', '/motion', {'enabled': enabled})
    return JsonResponse(payload, status=status)


@never_cache
@require_POST
def camera_motion_check(request):
    if not _is_superuser(request):
        return JsonResponse({'error': 'unauthorized'}, status=401)
    payload, status = _call_daemon('POST', '/motion/check', {})
    return JsonResponse(payload, status=status)


@never_cache
@require_GET
def camera_gallery(request):
    """Lista las capturas guardadas por el sensor, agrupadas por día (más reciente primero)."""
    if not _is_superuser(request):
        return JsonResponse({'error': 'unauthorized'}, status=401)

    base = _capture_dir()
    days = []
    total_photos = 0
    if base.is_dir():
        day_dirs = sorted(
            (p for p in base.iterdir() if p.is_dir() and DAY_RE.match(p.name)),
            key=lambda p: p.name,
            reverse=True,
        )
        for day_dir in day_dirs:
            photo_files = sorted(
                (p for p in day_dir.iterdir() if p.is_file() and PHOTO_RE.match(p.name)),
                key=lambda p: p.name,
                reverse=True,
            )
            if not photo_files:
                continue
            photos = []
            for p in photo_files:
                time_label, reason = _parse_photo_meta(p.name)
                photos.append({
                    'name': p.name,
                    'time': time_label,
                    'reason': reason,
                    'url': reverse('home_page:camera_gallery_photo', args=[day_dir.name, p.name]),
                })
            total_photos += len(photos)
            days.append({
                'date': day_dir.name,
                'count': len(photos),
                'photos': photos,
            })

    return JsonResponse({'days': days, 'total_photos': total_photos})


@require_GET
def camera_gallery_photo(request, day, filename):
    """Sirve una captura privada de la galería solo al superusuario."""
    if not _is_superuser(request):
        return HttpResponse(status=401)
    target = _safe_photo_path(day, filename)
    if target is None or not target.is_file():
        raise Http404('Captura no encontrada')
    response = FileResponse(open(target, 'rb'), content_type='image/jpeg')
    response['Cache-Control'] = 'private, max-age=3600'
    return response


@never_cache
@require_POST
def camera_gallery_delete(request):
    """Elimina una foto o un día completo de la galería."""
    if not _is_superuser(request):
        return JsonResponse({'error': 'unauthorized'}, status=401)
    data = _read_request_data(request)
    day = str(data.get('day') or '').strip()
    filename = str(data.get('filename') or '').strip()

    if filename:
        target = _safe_photo_path(day, filename)
        if target is None or not target.is_file():
            return JsonResponse({'error': 'not_found'}, status=404)
        target.unlink()
        # Si el día quedó vacío, borrar la carpeta también
        day_dir = target.parent
        try:
            if day_dir.is_dir() and not any(day_dir.iterdir()):
                day_dir.rmdir()
        except OSError:
            pass
        return JsonResponse({'deleted': 1, 'day': day, 'filename': filename})

    day_dir = _safe_day_path(day)
    if day_dir is None or not day_dir.is_dir():
        return JsonResponse({'error': 'not_found'}, status=404)
    shutil.rmtree(day_dir)
    return JsonResponse({'deleted_day': day})
