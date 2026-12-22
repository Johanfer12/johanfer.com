import requests
import io
import os
import tempfile
from PIL import Image
import logging
from Bookshelf.http_utils import is_http_url
from . import cover_colors

logger = logging.getLogger(__name__)
MAX_COVER_IMAGE_BYTES = 10 * 1024 * 1024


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
