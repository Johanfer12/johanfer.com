import logging
import time

import requests
from django.utils import timezone

from .utils import refresh_watching_from_simkl


logger = logging.getLogger(__name__)

# Esperas entre reintentos de la pasada, en segundos. Solo se usan cuando falla la
# CONEXIÓN, nunca cuando falla Simkl: el 15/09/2026 la Pi se quedó sin resolución DNS
# justo en ese minuto (el cron de Cloudflare murió igual a la misma hora) y, como esto
# corre una sola vez al día, el historial se quedó 24 h sin actualizar. El backoff de
# `simkl._get` cubre unos segundos, que para un corte de red doméstica es poco.
#
# Repetir la pasada no le añade carga a Simkl: sus peticiones nunca llegaron a salir.
# Y cada intento vuelve a empezar por /sync/activities, la llamada más barata de la
# API, así que si la red sigue caída muere ahí sin llegar a pedir /sync/all-items.
NETWORK_RETRY_DELAYS = (120, 600)  # 2 y 10 minutos


def update_watching_cron():
    """Devuelve si la pasada terminó bien, para que el comando lo traduzca a su código de salida."""
    attempts = len(NETWORK_RETRY_DELAYS) + 1
    for attempt in range(attempts):
        try:
            # Incremental de lunes a sábado (gateado por /sync/activities, como
            # pide Simkl) y reconciliación completa los domingos para detectar
            # borrados remotos sin pedir /sync/all-items a ciegas cada noche.
            full_reconcile = timezone.localdate().weekday() == 6
            created = refresh_watching_from_simkl(full=full_reconcile)
        except (requests.ConnectionError, requests.Timeout) as exc:
            if attempt == attempts - 1:
                logger.error(
                    "Sin conexión para sincronizar Simkl tras %s intentos; queda para mañana: %s",
                    attempts, exc,
                )
                return False
            delay = NETWORK_RETRY_DELAYS[attempt]
            logger.warning(
                "Sin conexión para sincronizar Simkl (%s); se reintenta en %s min.",
                exc, delay // 60,
            )
            time.sleep(delay)
            continue
        except Exception:
            # Un error de Simkl, de TMDB o del propio código no se arregla repitiendo:
            # fallaría igual y solo gastaría cuota.
            logger.exception("Error actualizando historial de Simkl")
            return False
        logger.info("Historial de Simkl actualizado correctamente (%s eventos nuevos)", created)
        return True
