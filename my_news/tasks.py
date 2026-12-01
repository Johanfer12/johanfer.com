from .services import (
    EmbeddingService,
    FeedService,
    DEFAULT_AI_MODEL,
    REDUNDANCY_WINDOW_DAYS,
)
from django.utils import timezone
from datetime import timedelta
from .models import News
from .models import PendingEmbedding
from .models import AIModelSetting
from .models import AIFilterInstruction
from .ingestion_status import report_error
from .locks import news_update_running, update_lock_path  # noqa: F401 (se reexporta)
from django.db import connection
import portalocker
import logging


logger = logging.getLogger(__name__)


def purge_orphan_vectors(batch_size: int = 256):
    """Elimina de Qdrant los puntos que ya no sirven para nada.

    OJO: que un punto no tenga fila en News **no** lo convierte en huérfano.
    Desde que la ventana de duplicados es de un año, eso es lo normal: la
    noticia se purga a los 15 días y su vector sigue vivo para reconocer
    republicaciones. El criterio es la fecha, no la existencia de la fila.

    Queda como red de seguridad contra puntos sin fecha utilizable (los que
    escribiera una versión anterior), y corre una vez al día: recorre la
    colección entera, que con la ventana larga son ~28.000 puntos.
    """
    try:
        vector_index = FeedService.initialize_vector_index()
        if vector_index is None:
            return 0

        corte = timezone.now() - timedelta(days=REDUNDANCY_WINDOW_DAYS)
        corte_ts = int(corte.timestamp())
        orphan_point_ids = []

        for point in vector_index.scroll_points(limit=batch_size):
            payload = getattr(point, 'payload', {}) or {}
            published_ts = payload.get('published_ts')
            if published_ts is None:
                orphan_point_ids.append(point.id)
                continue

            try:
                if int(published_ts) < corte_ts:
                    orphan_point_ids.append(point.id)
            except (TypeError, ValueError):
                orphan_point_ids.append(point.id)

        deleted_vectors = 0
        for start in range(0, len(orphan_point_ids), batch_size):
            deleted_vectors += vector_index.delete_point_ids(
                orphan_point_ids[start:start + batch_size]
            )

        logger.info(f"Limpieza Qdrant completada: {deleted_vectors} vectores huérfanos eliminados")
        return deleted_vectors
    except Exception:
        logger.exception("Error limpiando vectores huérfanos en Qdrant")
        return 0

def retry_missing_embeddings(limit: int = 25, days: int = 15, desde_resumen: bool = False):
    """Indexa las noticias que se quedaron sin vector por un fallo puntual.

    Una noticia sin embedding es invisible para la detección de duplicados de
    todas las que vengan después, así que conviene recuperarla aunque su propio
    control de duplicados ya no se pueda deshacer.

    Trabaja sobre ``PendingEmbedding``, que la ingesta rellena al fallar: trae
    el texto original con que se vectoriza o, si lo que falló fue Qdrant, el
    vector ya hecho (y entonces no se gasta ninguna llamada a Gemini).

    Antes se revectorizaba ``título + description``, y ``description`` ya es
    el resumen de la IA: el vector salía de otro texto, en otro idioma y diez
    veces más corto, y no reconocía a los duplicados del artículo original.

    ``desde_resumen`` recupera ese camino viejo para las noticias sin
    pendiente anotado (las de antes de este cambio, o todas si se pierde el
    storage de Qdrant). Ese vector compara mal con artículos, pero es
    mejor que nada tras un desastre; por eso solo lo pide
    ``qdrant_backfill`` y nunca el cron.

    A propósito NO marca nada como redundante a posteriori: la noticia ya se
    publicó y el usuario puede haberla leído; hacerla desaparecer de la rejilla
    tiempo después sería peor que dejar pasar un duplicado. Se guarda la
    referencia a la más parecida y su puntuación, que es información suficiente
    para revisarlo desde el admin.

    ``limit`` acota las noticias por pasada, y con ello las llamadas a Gemini.
    """
    try:
        vector_index = FeedService.initialize_vector_index()
        if vector_index is None:
            logger.warning("Qdrant no disponible; no se reintentan los embeddings pendientes.")
            return 0

        cutoff = timezone.now() - timedelta(days=days)
        anotadas = list(
            PendingEmbedding.objects.select_related('news')
            .filter(news__published_date__gte=cutoff)
            .order_by('-news__published_date')[:limit]
        )
        # (noticia, texto a vectorizar o None, vector ya hecho o None, pendiente o None)
        trabajo = [(p.news, p.text, p.vector, p) for p in anotadas]

        if desde_resumen and len(trabajo) < limit:
            trabajo += [
                (news, f"{news.title} {news.description or ''}", None, None)
                for news in _sin_vector_ni_pendiente(vector_index, cutoff, limit - len(trabajo))
            ]

        if not trabajo:
            return 0

        # En lote, igual que la ingesta. De uno en uno esto gastaba hasta 25
        # peticiones por pasada y el límite gratuito de embeddings son 100 por
        # minuto: sumado a la ingesta de la misma pasada, se acercaba de más a
        # un techo que no hace ninguna falta rozar.
        por_vectorizar = [i for i, (_, texto, vector, _) in enumerate(trabajo) if not vector and texto]
        gemini_client = None
        embeddings = [vector or None for _, _, vector, _ in trabajo]
        if por_vectorizar:
            gemini_client = FeedService.initialize_gemini()
            nuevos = EmbeddingService.generate_embeddings_batch(
                [trabajo[i][1] for i in por_vectorizar], gemini_client,
            )
            for i, vector in zip(por_vectorizar, nuevos):
                embeddings[i] = vector

        recuperadas = 0
        for (news, _, _, pendiente), embedding in zip(trabajo, embeddings):
            if not embedding:
                logger.warning(
                    "Sigue sin poder generarse el embedding de la noticia %s", news.id
                )
                continue

            try:
                vector_index.ensure_collection(len(embedding))
                vector_index.upsert(
                    news.guid, embedding, FeedService.build_vector_payload(news)
                )
            except Exception:
                logger.exception("Error indexando la noticia %s en el reintento", news.id)
                # Si el vector es nuevo, se guarda para no pagarlo otra vez.
                if pendiente is not None and not pendiente.vector:
                    pendiente.vector = list(embedding)
                    pendiente.save(update_fields=['vector'])
                continue

            recuperadas += 1
            if pendiente is not None:
                pendiente.delete()

            # Solo informativo: se anota el parecido, sin ocultar nada.
            if news.similarity_score is None:
                news._embedding_vector = embedding
                news._embedding_attempted = True
                try:
                    _, similar, score = EmbeddingService.check_redundancy(
                        news, gemini_client, None, vector_index
                    )
                except Exception:
                    logger.exception("Error calculando similitud de la noticia %s", news.id)
                    continue
                if similar is not None:
                    news.similar_to = similar
                    news.similarity_score = score
                    news.save(update_fields=['similar_to', 'similarity_score'])

        logger.info(
            "Reintento de embeddings: %s noticias indexadas de %s pendientes revisadas",
            recuperadas,
            len(trabajo),
        )
        return recuperadas
    except Exception:
        logger.exception("Error reintentando embeddings pendientes")
        return 0


def _sin_vector_ni_pendiente(vector_index, cutoff, limit):
    """Noticias visibles de la ventana que no están en Qdrant ni anotadas."""
    # Se excluyen las que no se indexan por diseño: filtradas por palabra o
    # por título largo, redundantes y filtradas por IA. ``is_filtered`` hace
    # falta además de ``filtered_by``: las de título largo se guardan
    # filtradas sin palabra, y antes se colaban e indexaban como visibles.
    candidatas = list(
        News.objects.filter(
            published_date__gte=cutoff,
            is_filtered=False,
            filtered_by__isnull=True,
            is_redundant=False,
            is_ai_filtered=False,
            pending_embedding__isnull=True,
        ).order_by('-published_date')
    )

    # Antes se recorría la colección entera para saber qué estaba indexado.
    # Con 1.151 puntos costaba 161 ms, pero con la ventana de un año son
    # ~28.000 puntos y ~3,9 s. Preguntar por los guids concretos no depende
    # del tamaño de la colección.
    ya_indexados = vector_index.known_guids([n.guid for n in candidatas])
    return [n for n in candidatas if n.guid not in ya_indexados][:limit]


def update_news_cron():
    """Devuelve si la pasada terminó bien, para que el comando lo traduzca a su código de salida.

    Encontrar el cerrojo tomado cuenta como bien: la otra pasada hará el trabajo.
    """
    lock_path = update_lock_path()
    try:
        # timeout=1 evita que una sonda instantánea de news_update_running()
        # aborte el arranque de una pasada programada por systemd.
        with portalocker.Lock(lock_path, timeout=1):
            # Completar algunas pendientes antes de traer nuevas, sin solapar el siguiente cron.
            try:
                retry_summarize_pending(limit=5, days=15)
            except Exception:
                logger.exception("Error reintentando resúmenes pendientes antes del cron")
            FeedService.fetch_and_save_news(max_ai_items=20)
            logger.info("Noticias actualizadas correctamente")
            # Recuperar las que se quedaron sin vector en pasadas anteriores, para
            # que vuelvan a contar en la detección de duplicados.
            try:
                retry_missing_embeddings(limit=25, days=15)
            except Exception:
                logger.exception("Error reintentando embeddings pendientes tras el cron")
            # Ejecutar limpieza tras actualización. El mantenimiento caro
            # (repaso de huérfanos y PRAGMA optimize) se reserva a la última
            # pasada del día: recorrer la colección entera 29 veces al día son
            # escrituras y lecturas en la SD a cambio de nada.
            purge_old_news(15, mantenimiento=timezone.localtime().hour >= 22)
        return True
    except portalocker.exceptions.LockException:
        # No es una avería: la pasada anterior sigue en marcha y terminará ella.
        logger.warning("Actualización de noticias omitida: ya hay otra ejecución en curso.")
        return True
    except Exception as e:
        logger.exception("Error actualizando noticias")
        # Que el fallo se vea en el feed y no solo aquí.
        report_error(
            'La actualización de noticias falló por completo.',
            detail=str(e),
        )
        return False


def purge_old_news(days: int = 15, mantenimiento: bool = False):
    """Elimina noticias no guardadas más viejas que ``days`` días.

    Usa ``published_date`` como referencia y conserva las noticias que el
    usuario haya marcado como guardadas.

    Los VECTORES no se borran con la noticia: sobreviven
    ``REDUNDANCY_WINDOW_DAYS`` (un año) para poder reconocer republicaciones de
    hace meses. Guardar el vector cuesta 3 KB; guardar la fila de la noticia
    para acompañarlo costaría multiplicar por 24 la base de datos, y en una SD
    eso son escrituras que no hacen falta.

    ``mantenimiento`` activa las tareas caras que solo valen la pena una vez al
    día: el repaso de huérfanos y el PRAGMA optimize.
    """
    try:
        cutoff = timezone.now() - timedelta(days=days)
        stale_news = News.objects.filter(published_date__lt=cutoff, is_saved=False)
        deleted_count, _ = stale_news.delete()

        deleted_vectors = 0
        vector_index = FeedService.initialize_vector_index()
        if vector_index is not None:
            try:
                # Una sola petición con un filtro de fecha, en lugar de
                # enumerar los guids: el criterio es la fecha y Qdrant sabe
                # aplicarlo él.
                corte_vectores = timezone.now() - timedelta(days=REDUNDANCY_WINDOW_DAYS)
                vector_index.delete_older_than(int(corte_vectores.timestamp()))
            except Exception:
                logger.exception("Error eliminando vectores antiguos en Qdrant")

            if mantenimiento:
                deleted_vectors += purge_orphan_vectors()

        # Tras borrar filas, refrescar estadísticas del planificador de SQLite.
        # Solo en la pasada de mantenimiento: PRAGMA optimize reescribe
        # estadísticas, y hacerlo 29 veces al día son escrituras a la SD que no
        # compran nada.
        if mantenimiento and deleted_count and connection.vendor == 'sqlite':
            try:
                with connection.cursor() as cursor:
                    cursor.execute('PRAGMA optimize')
            except Exception:
                logger.exception("Error ejecutando PRAGMA optimize tras la purga")

        # Devolver al sistema las páginas que dejan libres las purgas de cada
        # pasada. Sin esto la base crecía sola: en noviembre de 2026 el 57% de
        # database.db (12 de 21 MB) era espacio vacío, que además viajaba en
        # cada una de las cuatro copias de seguridad diarias. Solo hace algo si
        # la base está en auto_vacuum=INCREMENTAL (se fijó con un VACUUM en la
        # Pi); si no, es una orden vacía. Va aparte del optimize porque las
        # páginas libres las dejan todas las pasadas, no solo esta.
        if mantenimiento and connection.vendor == 'sqlite':
            try:
                with connection.cursor() as cursor:
                    # Acotado a 200 páginas por pasada para no retener el cerrojo
                    # de escritura en la SD por encima de busy_timeout.
                    cursor.execute('PRAGMA incremental_vacuum(200)')
                    # Avanza una página por paso: sin consumir el resultado,
                    # el módulo sqlite3 solo liberaría la primera.
                    cursor.fetchall()
            except Exception:
                logger.exception("Error ejecutando PRAGMA incremental_vacuum")

        logger.info(
            f"Purga completada: {deleted_count} noticias no guardadas eliminadas (> {days} días)"
        )
        if vector_index is not None and mantenimiento:
            logger.info(f"Qdrant sincronizado: {deleted_vectors} vectores huérfanos eliminados")
        return deleted_count
    except Exception:
        logger.exception("Error purgando noticias antiguas")
        return 0


def retry_summarize_pending(limit: int = 50, days: int = 15):
    """Reintenta generar resumen/short_answer para noticias recientes no filtradas por IA.

    Ampliado a una ventana de 15 días y sin depender de short_answer__isnull.
    Solo cuenta como procesada si se guardan cambios.
    """
    try:
        try:
            ai_model_setting = (
                AIModelSetting.objects.first()
                or AIModelSetting(model_name=DEFAULT_AI_MODEL)
            )
        except Exception:
            ai_model_setting = None

        try:
            active_instructions = list(AIFilterInstruction.objects.filter(active=True))
            filter_instructions_text = FeedService.build_filter_instructions_text(
                active_instructions
            )
        except Exception:
            active_instructions = []
            filter_instructions_text = FeedService._DEFAULT_FILTER_INSTRUCTIONS

        cutoff = timezone.now() - timedelta(days=days)
        qs = News.objects.filter(
            created_at__gte=cutoff,
            is_deleted=False,     # no reintentar si el usuario la eliminó
            is_ai_processed=False # solo las no procesadas por IA
        ).select_related('source').order_by('created_at', 'id')[:limit]

        processed = 0
        for news in qs:
            traducir = bool(news.source and news.source.translate_titles)
            processed_description, short_answer, ai_filter_reason, title_es = FeedService.process_news_content(
                news.title,
                news.description or '',
                filter_instructions_text,
                ai_model_setting=ai_model_setting,
                translate_title=traducir,
            )
            if title_es:
                news.title_es = title_es

            ai_filter_reason = FeedService.resolve_ai_filter(
                ai_filter_reason, active_instructions
            )
            if ai_filter_reason:
                news.description = processed_description or news.description
                news.short_answer = short_answer
                news.is_filtered = True
                news.is_ai_filtered = True
                news.ai_filter_reason = ai_filter_reason
                news.is_ai_processed = True
                fields = [
                    'description', 'short_answer', 'is_filtered',
                    'is_ai_filtered', 'ai_filter_reason', 'is_ai_processed',
                ]
                if title_es:
                    fields.append('title_es')
                news.save(update_fields=fields)
                processed += 1
                continue

            if not processed_description:
                # La IA no respondió: cortar el lote para no acumular fallos seguidos.
                break

            # Actualizar solo si hay cambios reales (sin tocar is_saved/is_deleted).
            new_description = processed_description
            new_short_answer = short_answer if short_answer is not None else news.short_answer

            if (
                new_description != news.description
                or new_short_answer != news.short_answer
                or title_es
            ):
                news.description = new_description
                news.short_answer = new_short_answer
                news.is_ai_processed = True
                fields = ['description', 'short_answer', 'is_ai_processed']
                if title_es:
                    fields.append('title_es')
                news.save(update_fields=fields)
                processed += 1

        logger.info(f"Reintento resúmenes completado. Noticias procesadas: {processed}")
        return processed
    except Exception:
        logger.exception("Error en retry_summarize_pending")
        return 0
