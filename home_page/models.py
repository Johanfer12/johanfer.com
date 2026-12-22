from django.db import models

class Book(models.Model):
    title = models.CharField(max_length=200)
    author = models.CharField(max_length=200)
    cover_link = models.TextField()
    my_rating = models.DecimalField(max_digits=2, decimal_places=1)
    public_rating = models.CharField(max_length=20)
    # Nulo mientras el libro está en curso (shelf currently-reading)
    date_read = models.DateField(null=True, blank=True)
    is_reading = models.BooleanField(default=False, verbose_name="Leyendo")
    book_link = models.TextField(unique=True)
    description = models.TextField(null=True, blank=True)
    genres = models.TextField(null=True, blank=True)
    goodreads_id = models.CharField(max_length=32, null=True, blank=True, unique=True)
    hardcover_id = models.PositiveIntegerField(null=True, blank=True, unique=True)
    isbn = models.CharField(max_length=32, null=True, blank=True)
    num_pages = models.PositiveIntegerField(null=True, blank=True)
    published_year = models.PositiveIntegerField(null=True, blank=True)
    goodreads_date_added = models.DateTimeField(null=True, blank=True)

    @property
    def goodreads_url(self):
        if not self.book_link:
            return ""
        if self.book_link.startswith("http://") or self.book_link.startswith("https://"):
            return self.book_link
        return f"https://www.goodreads.com{self.book_link}"

    class Meta:
        ordering = ['-date_read']
        verbose_name = 'Libro'
        verbose_name_plural = 'Libros'

    def __str__(self):
        return f"{self.title} - {self.author}"

class DeletedBook(models.Model):
    title = models.CharField(max_length=200)
    author = models.CharField(max_length=200)
    cover_link = models.TextField()
    my_rating = models.DecimalField(max_digits=2, decimal_places=1)
    public_rating = models.CharField(max_length=20)
    date_read = models.DateField()
    book_link = models.TextField()
    description = models.TextField(null=True, blank=True)
    genres = models.TextField(null=True, blank=True)
    goodreads_id = models.CharField(max_length=32, null=True, blank=True)
    isbn = models.CharField(max_length=32, null=True, blank=True)
    num_pages = models.PositiveIntegerField(null=True, blank=True)
    published_year = models.PositiveIntegerField(null=True, blank=True)
    goodreads_date_added = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-deleted_at']
        verbose_name = 'Libro Eliminado'
        verbose_name_plural = 'Libros Eliminados'

    def __str__(self):
        return f"{self.title} - {self.author}"


class HardcoverSyncState(models.Model):
    username = models.CharField(max_length=100, unique=True)
    last_remote_update = models.DateTimeField(null=True, blank=True)
    last_remote_entry_id = models.PositiveBigIntegerField(default=0)


class OwnerSignature(models.Model):
    """Rastro de quien ha pasado por el login: nadie más lo usa, así que soy yo.

    Se guardan las dos señas porque ninguna basta sola: la IP cambia al salir de
    casa (móvil, otra red) y el visitor_id muere si se borran las cookies. Con
    cualquiera de las dos que coincida, la visita se descuenta del contador.
    """
    ip_address = models.CharField(max_length=45, blank=True, default='', db_index=True)
    visitor_id = models.CharField(max_length=64, blank=True, default='', db_index=True)
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-last_seen']
        unique_together = [('ip_address', 'visitor_id')]
        verbose_name = 'Seña propia'
        verbose_name_plural = 'Señas propias'

    def __str__(self):
        return self.ip_address or self.visitor_id


class VisitLog(models.Model):
    ip_address = models.CharField(max_length=45, db_index=True)
    visitor_id = models.CharField(max_length=64, db_index=True, blank=True, default='')
    country_code = models.CharField(max_length=2, blank=True, default='')
    country = models.CharField(max_length=120, blank=True, default='')
    path = models.CharField(max_length=255, db_index=True)
    user_agent = models.TextField(blank=True, default='')
    referrer = models.TextField(blank=True, default='')
    # Client Hints de Chromium. Su user agent ya no dice el modelo ni la
    # versión del sistema (en Android siempre es «Android 10; K»); esto sí.
    # Vacíos en Firefox y Safari, que no los mandan pero tampoco recortan el UA.
    device_model = models.CharField(max_length=120, blank=True, default='', db_default='')
    os_version = models.CharField(max_length=60, blank=True, default='', db_default='')
    # Primer idioma de Accept-Language ("es-CO").
    language = models.CharField(max_length=35, blank=True, default='', db_default='')
    # "Ciudad, región" de Cloudflare (Managed Transform de ubicación).
    city = models.CharField(max_length=120, blank=True, default='', db_default='')
    # Operador de la IP según ipwho.is («Telmex Colombia S.A.»).
    isp = models.CharField(max_length=120, blank=True, default='', db_default='')
    # Motivos por los que parece un robot, separados por comas
    # («version-completa,sin-idioma»); vacío si parece una persona.
    # Ver home_page/bot_detection.py.
    bot_reason = models.CharField(max_length=120, blank=True, default='', db_default='')
    visited_at = models.DateTimeField(auto_now_add=True, db_index=True)
    # Se sella al abrir /visitas/: lo ya mirado deja de contar en la cabecera.
    seen_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ['-visited_at']
        verbose_name = 'Visita'
        verbose_name_plural = 'Visitas'
        indexes = [
            models.Index(fields=['ip_address', 'visited_at'], name='visit_ip_at_idx'),
            models.Index(fields=['visitor_id', 'visited_at'], name='visit_visitor_at_idx'),
            models.Index(fields=['seen_at', 'bot_reason', 'country_code'], name='visit_seen_bot_cc_idx'),
            models.Index(fields=['country_code'], name='visit_country_code_idx'),
        ]

    def __str__(self):
        return f"{self.ip_address} - {self.path}"
