# Mi Bitácora: Libros, Series, Noticias y Música en Django

Este proyecto Django incluye cuatro aplicaciones principales: una biblioteca que se sincroniza con Hardcover, una sección de series y películas que se sincroniza con el historial de Simkl, una aplicación de noticias que recopila artículos de fuentes RSS con procesamiento IA, y una aplicación que muestra datos archivados de Spotify.

![Portada del dashboard con los accesos a Mis Libros, Mi Música, Mi TV y Noticias](screenshots/home.webp)

> Las capturas de este README se tomaron de la instancia en producción ([johanfer.com](https://johanfer.com)), que corre en una Raspberry Pi casera.

## Aplicación de Libros

La biblioteca conserva el historial local e incorpora las lecturas recientes desde la API oficial de Hardcover. La integración anterior con el perfil público de Goodreads queda disponible cuando no se configura Hardcover.

![Biblioteca en /bookshelf/: rejilla de portadas con el listón "Leyendo" en el libro en curso](screenshots/bookshelf.webp)

### Características

- Hardcover proporciona el estado de lectura, las fechas de finalización y las calificaciones. Se consultan las entradas públicas de la cuenta autenticada.
- Después de la primera sincronización se conserva la última modificación confirmada. Cada pasada solicita solo las novedades y, si no las hay, termina con una única consulta a la API.
- Las ediciones existentes se vinculan por ID de Goodreads, ISBN o coincidencia de título y autor. Se conserva el historial, incluidas las fechas y portadas locales. La fecha de corte limita las incorporaciones nuevas de libros terminados.
- La primera vez que se observa un libro en curso como terminado, se usa la fecha informada por Hardcover y, si no está disponible, el día de detección en Bogotá.
- Si la consulta falla, el comando devuelve un error y conserva la biblioteca. Los registros que desaparecen de la API se conservan, ya que podrían haber cambiado de privacidad.

- Procesamiento avanzado de imágenes:
  - Modifica los enlaces de portadas para obtener la máxima resolución disponible (700px).
  - Convierte automáticamente las imágenes JPG a formato WebP para optimizar almacenamiento y rendimiento.
  - Redimensiona las portadas a un tamaño óptimo (300x450) conservando la calidad.
  - Organiza las imágenes por ID en la carpeta `media/Covers`.

### Estadísticas de lectura

La ruta `/bookshelf/stats/` (icono de gráfico en la cabecera) resume el histórico: libros leídos por año, reparto de calificaciones en estrellas y páginas leídas por año.

![Estadísticas de lectura: libros por año, cantidad de estrellas y páginas leídas por año](screenshots/bookshelf-stats.webp)

### Modelos principales

- **Book**: Almacena la información completa de cada libro (título, autor, portada, calificaciones, fecha, enlaces, descripción, flag de lectura en curso).
- **DeletedBook**: Registra libros que fueron eliminados de la lista de lectura en Goodreads.

## Aplicación de Series y Películas (watching)

Sección "Mi TV": sincroniza el historial de visualización desde la API de Simkl y muestra las series y películas vistas con sus pósters.

> La fuente fue Trakt hasta julio de 2026, cuando su API empezó a devolver 403 para perfiles públicos y pasó a exigir VIP. Desde agosto de 2026 los datos vienen de Simkl (API gratuita, token del flujo PIN que dura ~5 años y no necesita refresh). Los registros heredados de Trakt se conservan tal cual, con su `trakt_id` y su URL; lo que une ambas épocas es el `tmdb_id`.

![Sección Mi TV en /viendo/: rejilla de pósters con el listón "Viendo" en las series activas](screenshots/watching.webp)

### Características

- Sincronización con la API de Simkl:
  - Historial completo de películas y episodios, deduplicado por `tmdb_id` + temporada/episodio.
  - Consulta primero `/sync/activities`: si Simkl no reporta cambios, no descarga nada (la propia API advierte que golpear `/sync/all-items` en un timer puede costar la suspensión de la app).
  - La corrida diaria hace un pull completo para detectar además lo que se borró del otro lado.
  - Calificaciones personales y totales de episodios vistos por serie.
  - El anime se resuelve aparte: Simkl lo parte por temporada y lo numera en absoluto, así que se consulta su índice de episodios para traducirlo a la numeración real.
- Pósters y metadatos desde TMDB (calificación pública, episodios disponibles, sinopsis en español), convertidos a WebP en `media/Posters` (un póster por obra; los episodios comparten el de su serie).
- Una tarjeta por obra: los episodios de una serie se agrupan mostrando cuántos llevas y el último visto (ej. `T01E08`).
- Listón diagonal "Viendo" en series con actividad reciente y episodios pendientes emitidos o de la temporada que ya se está viendo. Una temporada/cour futuro sin estrenar no mantiene el listón al terminar la anterior.
- Botones flotantes para alternar entre series y películas (`/viendo/?tipo=...`).

### Normalización de series/anime

El sync solicita `full_anime_seasons` y usa el `tvdb` de cada episodio como
equivalencia explícita, también si el anime llega dentro de `shows`. Un cambio de
TMDB conserva la identidad existente cuando el ID Simkl es inequívoco. Las partes
de Bleach 1300367 y 2671730 mantienen la identidad histórica 329809; la reparación
no fusiona la serie original ni reemplaza fechas de Trakt. Los fallos al descargar
catálogos abortan la transacción y no borran episodios.

La migración `watching.0009` conserva el pendiente por entrada Simkl para que un
sync incremental no olvide otra temporada/cour de la misma obra. Tras desplegar,
ejecutar `python manage.py migrate` y una sincronización completa.

La traducción entre numeraciones de catálogos se configura en
`watching/anime_mapping.py`. Está verificado Bleach TYBW T4 de Cinemeta/MAL 41467
contra el cour Simkl 2671730 y TVDB T17E41 en adelante. Cada episodio se valida
contra el catálogo actual. Para otras correspondencias verificadas, añadir a
`WATCHING_SERIES_ANIME_MAPPINGS` en los settings un diccionario con claves
`(identificador_origen, temporada)` y valores `simkl_id`, `tvdb_season`, `offset`.
No se extrapolan temporadas ni se emparejan obras por títulos parecidos.

### Recuperación de episodios de Nuvio en Windows

`python manage.py nuvio_bridge serve` inicia un receptor local y muestra la URL del
complemento. En Nuvio Desktop se añade esa URL en Complementos y el usuario autoriza
el acceso a los eventos del reproductor. El receptor guarda el cierre de una sesión
que llegó al 80 % como candidato de revisión. La cola queda en
`%LOCALAPPDATA%\johanfer-mitv\nuvio.sqlite3`.

- `python manage.py nuvio_bridge pending` muestra los candidatos.
- `python manage.py nuvio_bridge audit` muestra cuáles necesitan revisión después de
  consultar Simkl.
- `python manage.py nuvio_bridge confirm 1` comprueba el episodio y su fecha en Simkl.
- `python manage.py nuvio_bridge confirm 1 --apply` registra esa única visualización
  si falta y confirma que aparece en Simkl. Mi TV la recoge con su sincronización habitual.

Las equivalencias iniciales abarcan Castlevania, Steel Ball Run y Black Clover 2.
Los ID sin equivalencia quedan pendientes hasta revisar su catálogo.

### Estadísticas de mi TV

La ruta `/viendo/stats/` compara series y películas por año, muestra el reparto de calificaciones propias (con medias estrellas) en un gráfico polar y agrupa lo visto por década de estreno.

![Estadísticas de mi TV: series y películas por año, calificaciones y décadas de estreno](screenshots/watching-stats.webp)

### Modelos principales

- **WatchedItem**: Un evento del historial (película o episodio) con temporada/episodio, calificaciones, fecha, fuente (`simkl` o el histórico `trakt`) e IDs de Simkl/TMDB/IMDB.
- **SimklSyncState**: Guarda el sello de `/sync/activities` de la última sincronización, para no volver a descargar la biblioteca si nada cambió.

## Aplicación de Noticias (my_news)

Esta aplicación permite recopilar, filtrar y visualizar noticias de diferentes fuentes RSS con capacidades avanzadas de procesamiento mediante IA.

![Feed de noticias en /noticias/: tarjetas con imagen, titular, respuesta corta generada por IA y fuente](screenshots/news.webp)

### Características

- Recopila noticias de múltiples fuentes RSS configurables con priorización automática de contenido reciente.
- Sistema de filtrado multicapa:
  - Filtrado automático basado en palabras clave personalizables.
  - Filtrado inteligente mediante instrucciones de IA configurables.
  - Detección de noticias redundantes mediante análisis de similitud vectorial (embeddings).
- Procesamiento con IA (Gemini para resúmenes y embeddings, Groq de respaldo):
  - Generación de resúmenes concisos y objetivos de noticias.
  - Extracción de respuestas cortas para titulares tipo pregunta o clickbait.
  - Análisis automático de relevancia y calidad del contenido.
  - El proveedor y el modelo activos se configuran en la BD (AIModelSetting, editable desde el admin).
  - Si el proveedor principal se queda sin cuota, el de respaldo continúa en vez de pausar la ingesta.
- Capacidad de extracción profunda de contenido:
  - Recuperación del texto completo de artículos cuando es necesario.
  - Extracción de imágenes de alta calidad de los artículos originales.
  - Limpieza y formateo automático del contenido HTML.
- Interfaz de usuario responsiva con:
  - Sistema de paginación para navegación eficiente.
  - Actualización en tiempo real del feed de noticias.
  - Notificaciones de nuevo contenido disponible.
- Optimización de rendimiento:
  - Sistema de reintentos inteligentes para APIs externas.
  - Procesamiento por lotes para mejorar velocidad.
  - Backoff exponencial para gestionar límites de API.

### Modelos principales

- **FeedSource**: Almacena información sobre las fuentes de noticias (nombre, URL, estado, umbral de similitud, configuración de búsqueda profunda).
- **News**: Contiene los detalles de cada noticia (título, descripción, enlace, fecha de publicación, imagen, embedding vectorial, puntuación de similitud, etc.).
- **FilterWord**: Define palabras clave para filtrado automático de noticias.
- **AIFilterInstruction**: Configura instrucciones personalizadas para el filtrado basado en IA.

## Aplicación de Música (spotify)

Esta aplicación muestra los datos musicales del usuario. La sincronización con la API de Spotify fue retirada (los cambios en la API la dejaron detrás de un plan de pago), por lo que los datos guardados son un archivo histórico que ya no se actualiza. La playlist actual se muestra mediante un iframe embebido de Spotify.

![Dashboard de Mi Música en /spotify/ con la playlist embebida](screenshots/spotify.webp)

### Características

- Dashboard con la playlist actual embebida vía iframe oficial de Spotify (siempre al día, sin API).
- Estadísticas visuales sobre el histórico de favoritos guardado:
  - Top 5 géneros musicales con distribución porcentual.
  - Top 5 artistas con conteo de canciones.
  - Gráfico temporal de canciones añadidas por mes.
- Historial de canciones que fueron eliminadas de favoritos mientras la sincronización estuvo activa.

Las estadísticas viven en `/spotify/stats/`:

![Estadísticas de mi música: top 5 géneros, top 5 artistas y canciones añadidas por mes](screenshots/spotify-stats.webp)

### Modelos principales

- **SpotifyFavorites**: Archivo histórico de las canciones favoritas con sus metadatos (ya no se actualiza).
- **DeletedSongs**: Historial de las canciones que fueron eliminadas de favoritos.

## Instalación

1. Clona el repositorio:

```
git clone https://github.com/tu-usuario/tu-repositorio.git
```

2. Configura Poetry para guardar los entornos fuera del repositorio e instala
   las dependencias:

```powershell
poetry config virtualenvs.in-project false
poetry config virtualenvs.path "$env:USERPROFILE\.virtualenvs"
poetry install
```

3. Aplica las migraciones de Django:

```
poetry run python manage.py migrate
```

4. Para actualizar los libros manualmente:

```
poetry run python manage.py update_books
```

5. Para actualizar el feed de noticias manualmente:

```
poetry run python manage.py update_news
```

6. En el servidor, las tareas programadas son temporizadores de systemd
   (`deploy/systemd/johanfer-{news,books,watching}.*`); la instalación está en
   [`deploy/RECREAR-SERVIDOR.md`](deploy/RECREAR-SERVIDOR.md), §2.8.

## Variables de entorno recomendadas

Para abrir `/visitas/` sin iniciar sesión durante el desarrollo local:

```
DEBUG=true
VISITS_ALLOW_LOCAL_WITHOUT_LOGIN=true
```

La excepción solo se aplica cuando ambas variables están activas. En producción,
mantén `DEBUG=false`; los usuarios seguirán necesitando una cuenta de superusuario.

Para sincronizar libros mediante Hardcover, crea una clave personal en [API keys](https://hardcover.app/account/api) con `read:me:content`, `read:catalog:data` y `read:library:public`:

```
HARDCOVER_API_TOKEN=...
HARDCOVER_USERNAME=johanfer
HARDCOVER_SYNC_FROM=2026-12-21
```

Para la sección de series y películas (Simkl + TMDB):

```
SIMKL_CLIENT_ID=...     # Client ID de una app creada en https://simkl.com/settings/developer/
SIMKL_ACCESS_TOKEN=...  # Token del flujo PIN (ver abajo); dura ~5 años y no tiene refresh
TMDB_API_KEY=...        # API key gratuita de https://www.themoviedb.org/settings/api
```

El token se obtiene con un comando de gestión que imprime un PIN para escribir en
<https://simkl.com/pin>:

```
python manage.py simkl_auth
```

## Uso

### Tareas programadas

En producción las lanzan temporizadores de systemd, uno por tarea, versionados
en `deploy/systemd/`. Cada uno ejecuta un comando de gestión que también se
puede correr a mano:

```
python manage.py update_books      # Hardcover (API)
python manage.py update_watching   # Simkl y TMDB
python manage.py update_news       # Feeds RSS, IA y detección de duplicados
```

Si una tarea falla, el comando termina con código 1, así que la unidad
aparece en `systemctl --failed`. Para ver cuándo toca la siguiente pasada:

```
systemctl list-timers 'johanfer-*'
```

Las tareas se ejecutan automáticamente en segundo plano según su programación:

- **Libros**: Se actualizan una vez al día (00:00) mediante la API de Hardcover.
- **Series y películas**: Se actualizan una vez al día (00:30) desde la API de Simkl.
- **Noticias**: Se actualizan cada 30 minutos dentro de la franja `08:00`–`22:00` (hora del servidor), para no trabajar de madrugada.

En desarrollo local basta con ejecutar los comandos a mano.

### Aplicación de Libros

1. Asegúrate de tener un entorno virtual activado y las dependencias instaladas.
2. La sincronización corre automáticamente cada medianoche, o puedes lanzarla manualmente:
   `python manage.py update_books`
3. Los datos se leen de la biblioteca pública de Hardcover y se almacenan en la base de datos.
4. Las portadas de los libros se guardarán en la carpeta `media/Covers`.
5. En `/bookshelf/stats/` están los gráficos de lectura (libros por año, estrellas y páginas).

### Aplicación de Series y Películas

1. Crea una app en Simkl, obtén el token con `python manage.py simkl_auth` y configura las variables de entorno (ver arriba).
2. La sincronización corre automáticamente cada día a las 00:30, o puedes lanzarla manualmente:
   `python manage.py update_watching`
3. Accede a la ruta `/viendo/` para ver la sección "Mi TV"; los botones flotantes alternan entre series y películas.
4. Los pósters se guardan en la carpeta `media/Posters`.
5. En `/viendo/stats/` están los gráficos de series y películas (por año, calificaciones y décadas).

### Aplicación de Noticias

1. Configura tus fuentes de noticias RSS en el panel de administración.
2. Configura palabras de filtrado e instrucciones de IA según tus preferencias.
3. Accede a la ruta `/noticias/` en tu navegador para ver el feed de noticias.
4. Utiliza el botón de actualización para obtener las noticias más recientes.
5. Navega entre las páginas utilizando los controles de paginación.

### Aplicación de Spotify

La sincronización con la API de Spotify fue retirada; no requiere credenciales. Las vistas muestran el archivo histórico guardado en la base de datos y la playlist actual vía iframe.

1. Accede a la ruta `/spotify/` para ver el dashboard con la playlist embebida.
2. Visita `/spotify/stats/` para ver las estadísticas y gráficos del histórico de música.
3. Consulta `/spotify/deleted/` para ver el historial de canciones eliminadas.

Siéntete libre de personalizar y adaptar este proyecto según tus necesidades. Si tienes alguna pregunta o sugerencia, no dudes en abrir un issue en el repositorio.
