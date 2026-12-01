"""Extractores modulares de comentarios para noticias externas.

Cada extractor declara qué dominios soporta y devuelve la misma estructura
normalizada. Para añadir otro medio basta con implementar ``CommentExtractor``
y registrarlo en ``COMMENT_EXTRACTORS``.
"""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ElementTree
from abc import ABC, abstractmethod
from datetime import datetime, timezone as datetime_timezone
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup


REQUEST_TIMEOUT = (4, 8)
MAX_RESPONSE_BYTES = 3 * 1024 * 1024
MAX_COMMENTS = 100
REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/138.0 Safari/537.36"
    ),
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.7",
}
# CloudFront responde 403 al User-Agent de navegador que usan los demás
# extractores; con el del bot del propio proyecto sirve la página entera.
WOWHEAD_REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; johanfer-news-bot/1.0)",
    "Accept-Language": "en-US,en;q=0.9",
}


class CommentExtractionError(RuntimeError):
    """Error controlado al consultar o interpretar una fuente externa."""


def _hostname(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower().rstrip(".")
    except (TypeError, ValueError):
        return ""


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def _plain_text(value: Any) -> str:
    if value is None:
        return ""
    text = html.unescape(str(value))
    if "<" not in text:
        return text.strip()
    return BeautifulSoup(text, "html.parser").get_text("\n", strip=True)


def _safe_media_url(value: Any) -> str | None:
    if not value:
        return None
    url = str(value).strip()
    if url.startswith("//"):
        url = f"https:{url}"
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if parsed.scheme != "https" or not parsed.hostname:
        return None

    host = parsed.hostname.lower().rstrip(".")
    allowed_domains = (
        "disquscdn.com",
        "tenor.com",
        "giphy.com",
        "weblogssl.com",
    )
    if not any(_host_matches(host, domain) for domain in allowed_domains):
        return None
    return url


def _is_video_url(url: str) -> bool:
    return urlparse(url).path.lower().endswith((".mp4", ".webm"))


def _html_media_urls(value: Any) -> list[str]:
    if not value or "<" not in str(value):
        return []
    urls = []
    for image in BeautifulSoup(str(value), "html.parser").find_all("img", src=True):
        safe_url = _safe_media_url(image.get("src"))
        if safe_url and safe_url not in urls:
            urls.append(safe_url)
    return urls


def _without_media_urls(text: str, urls: list[str]) -> str:
    for url in urls:
        text = text.replace(url, "")
        if url.startswith("https:"):
            text = text.replace(url.removeprefix("https:"), "")
    return text.strip()


def _unix_date(value: Any) -> str | None:
    try:
        return datetime.fromtimestamp(int(value), tz=datetime_timezone.utc).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _extract_assigned_json(html: str, marker: str) -> dict[str, Any]:
    """Lee un objeto JSON situado después de un marcador JavaScript."""
    marker_index = html.find(marker)
    if marker_index < 0:
        raise CommentExtractionError("No se encontró la información de comentarios.")

    json_start = html.find("{", marker_index + len(marker))
    if json_start < 0:
        raise CommentExtractionError("La información de comentarios no contiene JSON.")

    try:
        value, _ = json.JSONDecoder().raw_decode(html[json_start:])
    except json.JSONDecodeError as exc:
        raise CommentExtractionError("La información de comentarios no es válida.") from exc

    if not isinstance(value, dict):
        raise CommentExtractionError("La información de comentarios tiene un formato inesperado.")
    return value


def _extract_listview(html: str, template: str) -> dict[str, Any]:
    """Lee el ``new Listview({...})`` cuya plantilla coincide con ``template``.

    Una página puede montar varios Listview (comentarios, noticias
    relacionadas), así que no vale con quedarse con el primero.
    """
    marker = "new Listview("
    decoder = json.JSONDecoder()
    index = html.find(marker)
    while index >= 0:
        json_start = html.find("{", index + len(marker))
        if json_start < 0:
            break
        try:
            value, _ = decoder.raw_decode(html[json_start:])
        except json.JSONDecodeError:
            value = None
        if isinstance(value, dict) and value.get("template") == template:
            return value
        index = html.find(marker, index + len(marker))

    raise CommentExtractionError("No se encontró la información de comentarios.")


def _extract_assigned_array(html: str, name: str) -> list[Any] | None:
    """Lee el array JSON de ``<name> = [...]``; ``None`` si la página no lo asigna.

    Se busca la asignación y no la declaración: la página hace antes
    ``var <name>;`` sin valor.
    """
    match = re.search(rf"(?<![\w$]){re.escape(name)}\s*=\s*\[", html)
    if match is None:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(html[match.end() - 1:])
    except json.JSONDecodeError as exc:
        raise CommentExtractionError("La información de comentarios no es válida.") from exc
    if not isinstance(value, list):
        raise CommentExtractionError("La información de comentarios tiene un formato inesperado.")
    return value


def _rating(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# Citas anidadas: el cuerpo no puede contener otra apertura, así que cada
# pasada resuelve las de dentro y la siguiente las de fuera.
_BBCODE_QUOTE_RE = re.compile(
    r"\[quote(?:=([^\]]*))?\]((?:(?!\[quote)[\s\S])*?)\[/quote\]",
    re.IGNORECASE,
)
_BBCODE_IMG_RE = re.compile(r"\[img\][\s\S]*?\[/img\]", re.IGNORECASE)
_BBCODE_URL_RE = re.compile(r"\[url=[^\]]*\]([\s\S]*?)\[/url\]", re.IGNORECASE)
_BBCODE_TAG_RE = re.compile(r"\[/?[a-z][a-z0-9]*(?:=[^\]]*)?\]", re.IGNORECASE)
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_COMMENT_COUNT_RE = re.compile(r'data-show-label="Show\s+([\d.,]+)\s+Comments?"', re.IGNORECASE)
MAX_BBCODE_PASSES = 8


def _bbcode_to_text(value: Any) -> str:
    """Convierte el BBCode de Wowhead en texto plano legible."""
    if value is None:
        return ""

    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = _BBCODE_IMG_RE.sub("", text)

    for _ in range(MAX_BBCODE_PASSES):
        text, replacements = _BBCODE_QUOTE_RE.subn(_render_quote, text)
        if not replacements:
            break

    text = _BBCODE_URL_RE.sub(lambda match: match.group(1), text)
    text = _BBCODE_TAG_RE.sub("", text)
    return _BLANK_LINES_RE.sub("\n\n", text).strip()


# Wowhead no anida sus comentarios: una respuesta se reconoce porque abre con
# la cita de otro usuario. Para colgarla de su padre hace falta el par
# (autor, texto citado) antes de convertir el BBCode a texto.
_BBCODE_QUOTE_TAG_RE = re.compile(r"\[quote(?:=[^\]]*)?\]|\[/quote\]", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")


def _matching_quote_close(text: str, opening: "re.Match[str]") -> "re.Match[str] | None":
    """Cierre de ``opening`` contando las aperturas que lleva dentro."""
    depth = 1
    index = opening.end()
    while depth:
        tag = _BBCODE_QUOTE_TAG_RE.search(text, index)
        if tag is None:
            return None
        depth += -1 if tag.group(0).startswith("[/") else 1
        index = tag.end()
    return tag


def _quote_author(opening: "re.Match[str]") -> str:
    tag = opening.group(0)
    return tag[len("[quote="):-1].strip() if "=" in tag else ""


def _split_leading_quote(value: Any) -> tuple[str, str, str] | None:
    """Parte ``[quote=autor]citado[/quote]resto`` inicial en sus tres piezas.

    Solo cuenta la cita que abre el comentario y solo si trae autor: es la que
    Wowhead pone al responder. Una cita sin autor es el texto del artículo, y
    una en mitad del cuerpo es un apoyo del argumento, no a quién se contesta.
    """
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").lstrip()
    opening = _BBCODE_QUOTE_TAG_RE.match(text)
    if opening is None:
        return None
    author = _quote_author(opening)
    closing = _matching_quote_close(text, opening) if author else None
    if closing is None:
        return None
    return author, text[opening.end():closing.start()], text[closing.end():].strip()


def _comparable_text(value: Any) -> str:
    return _WHITESPACE_RE.sub(" ", _plain_text(_bbcode_to_text(value))).strip().casefold()


def _parent_for_quote(comments: list[dict[str, Any]], author: str, quoted: str) -> dict[str, Any] | None:
    """Busca entre los comentarios ya leídos el que cita esta respuesta.

    Se compara en los dos sentidos porque ninguno contiene al otro siempre: la
    cita suele copiar el comentario entero, pero si aquel era a su vez una
    respuesta su cuerpo ya viene sin la cita que sí arrastra la copia.
    """
    candidates = [c for c in comments if str(c["user"]).casefold() == author.casefold()]
    if not candidates:
        return None

    needle = _comparable_text(quoted)
    for candidate in reversed(candidates):
        haystack = _comparable_text(candidate["comment"])
        if needle and haystack and (needle in haystack or haystack in needle):
            return candidate
    # Sin coincidencia de texto (cita recortada o editada) queda el último
    # comentario de esa persona, que es a lo que se responde casi siempre.
    return candidates[-1]


def _bbcode_blocks(value: Any) -> list[dict[str, str]]:
    """Separa el cuerpo en bloques de cita y de texto, en el orden en que van.

    La cita deja de ser una línea más entre comillas y pasa a ser un bloque que
    la plantilla puede pintar aparte. Las citas anidadas se quedan dentro del
    bloque, con el mismo formato de siempre: son el contexto de la de fuera.
    """
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[dict[str, str]] = []

    def add_text(fragment: str) -> None:
        rendered = _plain_text(_bbcode_to_text(fragment))
        if rendered:
            blocks.append({"type": "text", "text": rendered})

    position = 0
    while position < len(text):
        opening = _BBCODE_QUOTE_TAG_RE.search(text, position)
        while opening is not None and opening.group(0).startswith("[/"):
            # Cierre suelto sin apertura: no abre bloque, lo limpia el renderizador.
            opening = _BBCODE_QUOTE_TAG_RE.search(text, opening.end())
        if opening is None:
            break
        closing = _matching_quote_close(text, opening)
        if closing is None:
            # Cita sin cerrar: el resto se trata como texto corriente.
            break

        add_text(text[position:opening.start()])
        quoted = _plain_text(_bbcode_to_text(text[opening.end():closing.start()]))
        if quoted:
            blocks.append({"type": "quote", "author": _quote_author(opening), "text": quoted})
        position = closing.end()

    add_text(text[position:])
    return blocks


def _as_thread_order(comments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reordena la lista plana para que cada respuesta siga a su padre.

    Wowhead los sirve por fecha, así que una respuesta puede quedar a varios
    comentarios de distancia del suyo: sangrada, pero debajo de un vecino con el
    que no habla. Entre hermanos se conserva el orden cronológico original.
    """
    children: dict[str | None, list[dict[str, Any]]] = {}
    for comment in comments:
        children.setdefault(comment["parent_id"], []).append(comment)

    ordered: list[dict[str, Any]] = []
    stack = list(reversed(children.get(None, [])))
    while stack:
        comment = stack.pop()
        ordered.append(comment)
        stack.extend(reversed(children.get(comment["id"], [])))
    return ordered


def _render_quote(match: "re.Match[str]") -> str:
    author = (match.group(1) or "").strip()
    quoted = match.group(2).strip()
    if not quoted:
        return ""
    quote = "«" + quoted + "»"
    return (f"{author}: {quote}" if author else quote) + "\n"


def _request_html(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise CommentExtractionError("URL de comentarios no válida.")
    try:
        response = requests.get(
            url,
            params=params,
            headers=headers or REQUEST_HEADERS,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        raw = getattr(response, "content", None)
        if isinstance(raw, (bytes, bytearray)) and len(raw) > MAX_RESPONSE_BYTES:
            raise CommentExtractionError("La página de comentarios es demasiado grande.")
        return response.text
    except requests.RequestException as exc:
        raise CommentExtractionError("No se pudo consultar la página de comentarios.") from exc


def _with_query_parameter(url: str, key: str, value: str) -> str:
    parsed = urlparse(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query[key] = value
    return urlunparse(parsed._replace(query=urlencode(query)))


class CommentExtractor(ABC):
    """Contrato común de los adaptadores de comentarios."""

    source_name = "Comentarios"
    domains: tuple[str, ...] = ()

    def supports(self, url: str) -> bool:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").lower().rstrip(".")
        return bool(host) and any(_host_matches(host, domain) for domain in self.domains)

    @abstractmethod
    def extract(
        self,
        url: str,
        *,
        guid: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        """Devuelve ``source``, ``total`` y una lista normalizada ``comments``."""


# Webedia no publica cuántos votos son positivos y cuántos negativos:
# `vote_count` es el TOTAL de votos, en los dos sentidos. La puntuación que
# enseña su widget («3 votos, karma: 41.25») es el karma del comentario, donde
# cada voto pesa según el nivel de quien vota. Es la que se muestra, tal cual.
def _webedia_karma(item: dict[str, Any]) -> float | None:
    try:
        karma = float(item.get("karma"))
    except (TypeError, ValueError):
        return None
    return int(karma) if karma.is_integer() else karma


class WebediaCommentExtractor(CommentExtractor):
    """Comentarios incrustados por Webedia en sus distintos medios."""

    source_name = "Webedia"
    domains = ("xataka.com", "xatakandroid.com", "genbeta.com", "3djuegos.com", "vidaextra.com")

    def extract(
        self,
        url: str,
        *,
        guid: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        data = _extract_assigned_json(
            _request_html(url),
            "AML.Comments.config.data =",
        )
        raw_comments = data.get("comments") or []
        comments = []
        for item in raw_comments[:MAX_COMMENTS]:
            if not isinstance(item, dict):
                continue
            raw_content = item.get("content") or item.get("content_filtered")
            media_urls = _html_media_urls(raw_content)
            comments.append({
                "id": str(item.get("id") or ""),
                "user": (
                    item.get("user_name")
                    or item.get("author")
                    or item.get("comment_author")
                    or "Anónimo"
                ),
                "comment": _without_media_urls(_plain_text(raw_content), media_urls),
                "date": _unix_date(item.get("date")),
                "parent_id": str(item["parent"]) if item.get("parent") is not None else None,
                "depth": int(item.get("tree_level") or 0),
                "votes": _webedia_karma(item),
                "vote_count": int(item.get("vote_count") or 0),
                "upvotes": None,
                "downvotes": None,
                "media": [{"url": media_url, "thumbnail_url": media_url} for media_url in media_urls],
            })

        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        total = meta.get("totalCount", meta.get("total", len(comments)))
        try:
            total = int(total)
        except (TypeError, ValueError):
            total = len(comments)

        return {
            "source": self.source_name,
            "total": total,
            "comments": comments,
        }


class ElChapuzasDisqusCommentExtractor(CommentExtractor):
    """Comentarios Disqus usados por El Chapuzas Informático."""

    source_name = "Disqus"
    domains = ("elchapuzasinformatico.com",)

    def _embed_from_article_metadata(
        self,
        url: str,
        *,
        guid: str | None,
        title: str | None,
    ) -> dict[str, Any] | None:
        guid = str(guid or "").strip()
        parsed_guid = urlparse(guid)
        post_id = (parse_qs(parsed_guid.query).get("p") or [""])[0].strip()
        if not post_id or not _host_matches((parsed_guid.hostname or "").lower(), self.domains[0]):
            return None

        return {
            "disqusShortname": "elchapuzasinformatico",
            "disqusIdentifier": f"{post_id} {guid}",
            "disqusUrl": url,
            "disqusTitle": str(title or "").strip(),
        }

    def _embed_from_feed(self, url: str) -> dict[str, Any]:
        """Reconstruye la configuración Disqus desde el RSS de WordPress."""
        parsed_url = urlparse(url)
        feed_url = urlunparse(parsed_url._replace(path="/feed/", params="", query="", fragment=""))
        feed_xml = _request_html(feed_url)

        try:
            root = ElementTree.fromstring(feed_xml)
        except ElementTree.ParseError as exc:
            raise CommentExtractionError("El RSS de la fuente no es válido.") from exc

        expected_url = url.rstrip("/")
        for item in root.findall(".//item"):
            item_url = (item.findtext("link") or "").strip()
            if item_url.rstrip("/") != expected_url:
                continue

            guid = (item.findtext("guid") or "").strip()
            post_id = (parse_qs(urlparse(guid).query).get("p") or [""])[0].strip()
            if not post_id or not guid:
                break

            return {
                "disqusShortname": "elchapuzasinformatico",
                "disqusIdentifier": f"{post_id} {guid}",
                "disqusUrl": item_url,
                "disqusTitle": (item.findtext("title") or "").strip(),
            }

        raise CommentExtractionError("La noticia no aparece en el RSS de la fuente.")

    def _get_embed_config(
        self,
        url: str,
        *,
        guid: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        metadata_embed = self._embed_from_article_metadata(url, guid=guid, title=title)
        if metadata_embed is not None:
            return metadata_embed

        # El parámetro evita el bloqueo que la portada aplica a algunas
        # peticiones automatizadas, sin alterar el contenido del artículo.
        try:
            article_html = _request_html(_with_query_parameter(url, "output", "1"))
            return _extract_assigned_json(article_html, "var embedVars =")
        except CommentExtractionError:
            # Cloudflare puede desafiar la huella TLS de la Raspberry aunque
            # el RSS del mismo sitio siga disponible.
            return self._embed_from_feed(url)

    def extract(
        self,
        url: str,
        *,
        guid: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        embed = self._get_embed_config(url, guid=guid, title=title)

        shortname = str(embed.get("disqusShortname") or "").strip()
        identifier = str(embed.get("disqusIdentifier") or "").strip()
        canonical_url = str(embed.get("disqusUrl") or url).strip()
        title = str(embed.get("disqusTitle") or "").strip()
        if not shortname or not identifier:
            raise CommentExtractionError("La noticia no expone su conversación de Disqus.")

        embed_html = _request_html(
            "https://disqus.com/embed/comments/",
            params={
                "base": "default",
                "f": shortname,
                "t_i": identifier,
                "t_u": canonical_url,
                "t_d": title,
            },
        )
        soup = BeautifulSoup(embed_html, "html.parser")
        thread_data_node = soup.find("script", id="disqus-threadData")
        if thread_data_node is None:
            raise CommentExtractionError("Disqus no devolvió la conversación de la noticia.")

        try:
            thread_data = json.loads(thread_data_node.get_text())
        except (TypeError, json.JSONDecodeError) as exc:
            raise CommentExtractionError("Disqus devolvió datos no válidos.") from exc

        response_data = thread_data.get("response") or {}
        raw_comments = response_data.get("posts") or []
        comments = []
        for item in raw_comments[:MAX_COMMENTS]:
            if not isinstance(item, dict) or item.get("isDeleted"):
                continue
            author = item.get("author") if isinstance(item.get("author"), dict) else {}
            media = []
            media_text_urls = []
            for media_item in item.get("media") or []:
                if not isinstance(media_item, dict):
                    continue
                media_url = next((
                    safe_url
                    for candidate in (
                        media_item.get("resolvedUrl"),
                        media_item.get("url"),
                        media_item.get("location"),
                    )
                    if (safe_url := _safe_media_url(candidate))
                ), None)
                thumbnail_url = next((
                    safe_url
                    for candidate in (
                        media_item.get("thumbnailUrl"),
                        media_item.get("thumbnailURL"),
                        media_url,
                    )
                    if (safe_url := _safe_media_url(candidate))
                ), media_url)
                if media_url and not any(existing["url"] == media_url for existing in media):
                    # Los GIF de Giphy llegan como .mp4, y la miniatura es el
                    # mismo vídeo pasado por el proxy de Disqus: un <img> no
                    # pinta ninguno de los dos.
                    if _is_video_url(media_url):
                        media.append({"url": media_url, "thumbnail_url": None, "type": "video"})
                    else:
                        media.append({
                            "url": media_url,
                            "thumbnail_url": thumbnail_url or media_url,
                            "type": "image",
                        })
                for candidate in (
                    media_item.get("resolvedUrl"),
                    media_item.get("url"),
                    media_item.get("location"),
                ):
                    if candidate:
                        media_text_urls.append(str(candidate))

            raw_message = item.get("raw_message") or item.get("message")
            comments.append({
                "id": str(item.get("id") or ""),
                "user": author.get("name") or author.get("username") or "Anónimo",
                "comment": _without_media_urls(_plain_text(raw_message), media_text_urls),
                "date": item.get("createdAt") or None,
                "parent_id": str(item["parent"]) if item.get("parent") is not None else None,
                "depth": int(item.get("depth") or 0),
                "votes": int(item.get("points") or 0),
                "upvotes": int(item.get("likes") or 0),
                "downvotes": int(item.get("dislikes") or 0),
                "media": media,
            })

        cursor = thread_data.get("cursor") if isinstance(thread_data.get("cursor"), dict) else {}
        thread = response_data.get("thread") if isinstance(response_data.get("thread"), dict) else {}
        total = cursor.get("total", thread.get("posts", len(comments)))
        try:
            total = int(total)
        except (TypeError, ValueError):
            total = len(comments)

        return {
            "source": self.source_name,
            "total": total,
            "comments": comments,
        }


class WowheadCommentExtractor(CommentExtractor):
    """Comentarios que Wowhead incrusta en la propia página de la noticia."""

    source_name = "Wowhead"
    domains = ("wowhead.com",)
    listview_template = "news-comment"

    def _total_from_page(self, html: str, fallback: int) -> int:
        """El botón de plegar anuncia el total, incluidas páginas posteriores."""
        match = _COMMENT_COUNT_RE.search(html)
        if match is None:
            return fallback
        try:
            return int(match.group(1).replace(",", "").replace(".", ""))
        except ValueError:
            return fallback

    def _raw_comments(self, html: str) -> list[Any]:
        """Los comentarios de la página, en cualquiera de sus dos formatos.

        Desde octubre de 2026 la página asigna ``lv_newsComments = [...]`` y el
        Listview es un literal de JavaScript (claves sin comillas) que solo lo
        referencia: ``new Listview({data: lv_newsComments, ...})``. Antes los
        datos iban como JSON dentro del propio Listview. Se aceptan los dos para
        no depender de que el cambio sea definitivo.
        """
        comments = _extract_assigned_array(html, "lv_newsComments")
        if comments is not None:
            return comments
        return _extract_listview(html, self.listview_template).get("data") or []

    def _top_level(self, item: dict[str, Any], comments: list[dict[str, Any]]) -> dict[str, Any] | None:
        # Sin padre explícito, la jerarquía se reconstruye de la cita inicial:
        # Wowhead sirve los comentarios del más antiguo al más nuevo, así que el
        # padre de una respuesta ya está leído cuando llega.
        quote = _split_leading_quote(item.get("body"))
        parent = _parent_for_quote(comments, quote[0], quote[1]) if quote else None
        # Colgada de su padre, la cita sobra; se conserva si era lo único
        # que decía el comentario, que si no se quedaría vacío.
        raw_body = quote[2] if parent is not None and quote[2] else item.get("body")
        return self._normalized(
            raw_body,
            comment_id=str(item.get("id") or ""),
            user=item.get("user"),
            date=item.get("date"),
            rating=item.get("rating"),
            parent=parent,
        )

    def _normalized(self, raw_body, *, comment_id, user, date, rating, parent) -> dict[str, Any] | None:
        body = _plain_text(_bbcode_to_text(raw_body))
        if not body:
            return None
        return {
            # Las citas que quedan (al artículo, o a alguien de otra página)
            # viajan como bloque aparte para que no se lean como texto propio.
            "blocks": _bbcode_blocks(raw_body),
            "id": comment_id,
            "user": user or "Anónimo",
            "comment": body,
            "date": str(date) if date else None,
            "parent_id": parent["id"] if parent else None,
            "depth": parent["depth"] + 1 if parent else 0,
            # La puntuación neta de Wowhead; el formato antiguo no la traía, y
            # None evita pintar un cero que mentiría.
            "votes": _rating(rating),
            "upvotes": None,
            "downvotes": None,
            "media": [],
        }

    def extract(
        self,
        url: str,
        *,
        guid: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        article_html = _request_html(url, headers=WOWHEAD_REQUEST_HEADERS)

        comments: list[dict[str, Any]] = []
        for item in self._raw_comments(article_html):
            if len(comments) >= MAX_COMMENTS:
                break
            if not isinstance(item, dict) or item.get("deleted"):
                continue
            comment = self._top_level(item, comments)
            if comment is None:
                continue
            comments.append(comment)

            # El formato nuevo trae las respuestas dentro de su comentario, con
            # otros nombres de campo. Tienen su propia numeración, así que el
            # prefijo evita que un id choque con el de un comentario.
            for reply in item.get("replies") or []:
                if len(comments) >= MAX_COMMENTS:
                    break
                if not isinstance(reply, dict):
                    continue
                normalized = self._normalized(
                    reply.get("body"),
                    comment_id=f"r-{reply.get('id')}",
                    user=reply.get("username"),
                    date=reply.get("creationdate"),
                    rating=reply.get("rating"),
                    parent=comment,
                )
                if normalized is not None:
                    comments.append(normalized)

        return {
            "source": self.source_name,
            "total": max(self._total_from_page(article_html, len(comments)), len(comments)),
            "comments": _as_thread_order(comments),
        }


# El orden permite registrar primero extractores más específicos si dos
# adaptadores llegaran a compartir dominio.
COMMENT_EXTRACTORS: tuple[CommentExtractor, ...] = (
    ElChapuzasDisqusCommentExtractor(),
    WebediaCommentExtractor(),
    WowheadCommentExtractor(),
)


def get_comment_extractor(url: str) -> CommentExtractor | None:
    return next((extractor for extractor in COMMENT_EXTRACTORS if extractor.supports(url)), None)


def supports_comment_extraction(url: str) -> bool:
    return get_comment_extractor(url) is not None


def extract_comments(
    url: str,
    *,
    guid: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    extractor = get_comment_extractor(url)
    if extractor is None:
        raise CommentExtractionError("Esta fuente todavía no tiene extractor de comentarios.")
    return extractor.extract(url, guid=guid, title=title)
