"""Vistas privadas de la cámara USB bajo demanda.

Solo accesibles para el superusuario. Hablan con el demonio local
`johanfer-cam` (127.0.0.1:8091), que enciende los puertos USB y ustreamer
mientras haya al menos una pestaña activa y los apaga al quedarse sin visores.
El stream MJPEG y las capturas pasan por Nginx usando `auth_request` contra
`camera_auth`, de modo que ver video nunca ocupa hilos de Gunicorn.
"""
import json
import logging
from urllib.error import URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from Bookshelf.http_utils import superuser_required

logger = logging.getLogger(__name__)

DEFAULT_DAEMON_URL = 'http://127.0.0.1:8091'
DAEMON_TIMEOUT = 4.0


def _daemon_url(path):
    base = getattr(settings, 'CAM_DAEMON_URL', DEFAULT_DAEMON_URL).rstrip('/')
    return f'{base}{path}'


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


def _extract_viewer_id(request):
    if (request.content_type or '').startswith('application/json'):
        if request.body:
            try:
                body = json.loads(request.body.decode('utf-8'))
                if isinstance(body, dict):
                    return str(body.get('viewer_id') or '').strip()[:64]
            except ValueError:
                pass
        return ''
    return (request.POST.get('viewer_id') or '').strip()[:64]


@never_cache
@superuser_required
@require_GET
def camera_view(request):
    return render(request, 'camera.html')


@never_cache
@require_GET
def camera_auth(request):
    """Subpetición interna de Nginx (`auth_request`) para autorizar /stream y /snapshot."""
    user = getattr(request, 'user', None)
    if user and user.is_authenticated and user.is_superuser:
        return HttpResponse(status=204)
    return HttpResponse(status=401)


@never_cache
@require_GET
def camera_status(request):
    if not (request.user.is_authenticated and request.user.is_superuser):
        return JsonResponse({'error': 'unauthorized'}, status=401)
    payload, status = _call_daemon('GET', '/status')
    return JsonResponse(payload, status=status)


@never_cache
@require_POST
def camera_heartbeat(request):
    if not (request.user.is_authenticated and request.user.is_superuser):
        return JsonResponse({'error': 'unauthorized'}, status=401)
    viewer_id = _extract_viewer_id(request)
    if not viewer_id:
        return JsonResponse({'error': 'missing_viewer_id'}, status=400)
    payload, status = _call_daemon('POST', '/heartbeat', {'viewer_id': viewer_id})
    return JsonResponse(payload, status=status)


@never_cache
@require_POST
def camera_leave(request):
    if not (request.user.is_authenticated and request.user.is_superuser):
        return JsonResponse({'error': 'unauthorized'}, status=401)
    viewer_id = _extract_viewer_id(request)
    payload, status = _call_daemon('POST', '/leave', {'viewer_id': viewer_id})
    return JsonResponse(payload, status=status)


@never_cache
@require_POST
def camera_stop(request):
    if not (request.user.is_authenticated and request.user.is_superuser):
        return JsonResponse({'error': 'unauthorized'}, status=401)
    payload, status = _call_daemon('POST', '/stop', {})
    return JsonResponse(payload, status=status)
