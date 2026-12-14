from django import forms

from Bookshelf.http_utils import is_safe_public_http_url

from .models import AIFilterInstruction, FeedSource, FilterWord


class FeedSourceForm(forms.ModelForm):
    similarity_threshold = forms.FloatField(
        min_value=0,
        max_value=1,
        label="Umbral de similitud",
        help_text="Entre 0 y 1. Con 0,85 se detectan más duplicados; 0,92 es más estricto.",
        widget=forms.NumberInput(attrs={"step": "0.01", "inputmode": "decimal"}),
    )

    class Meta:
        model = FeedSource
        fields = (
            "name", "url", "active", "show_public", "deep_search",
            "translate_titles", "similarity_threshold",
        )
        labels = {
            "name": "Nombre",
            "url": "Dirección del feed RSS",
            "active": "Fuente activa",
            "show_public": "Mostrar en las noticias públicas",
            "deep_search": "Leer el artículo completo",
            "translate_titles": "Traducir titulares con IA",
        }
        help_texts = {
            "show_public": (
                "Desmarcada, sus noticias siguen llegando a tu feed pero los "
                "visitantes no las ven en /noticias/."
            ),
            "translate_titles": (
                "Solo para fuentes en otro idioma. La IA devuelve el titular en "
                "español junto con el resumen; el original se conserva."
            ),
        }
        widgets = {
            "name": forms.TextInput(attrs={"autocomplete": "off"}),
            "url": forms.URLInput(attrs={"placeholder": "https://ejemplo.com/feed.xml"}),
        }

    def clean_url(self):
        url = self.cleaned_data["url"].strip()
        if not is_safe_public_http_url(url, resolve_dns=False):
            raise forms.ValidationError("Introduce una dirección pública http:// o https://.")
        duplicate = FeedSource.objects.filter(url__iexact=url).exclude(pk=self.instance.pk)
        if duplicate.exists():
            raise forms.ValidationError("Ya existe una fuente con esta dirección.")
        return url


class FilterWordForm(forms.ModelForm):
    class Meta:
        model = FilterWord
        fields = ("word", "active", "title_only")
        labels = {
            "word": "Palabra o frase",
            "active": "Filtro activo",
            "title_only": "Buscar solo en el título",
        }
        widgets = {
            "word": forms.TextInput(
                attrs={"autocomplete": "off", "placeholder": "Ej. horóscopo"}
            ),
        }

    def clean_word(self):
        word = self.cleaned_data["word"].strip()
        if not word:
            raise forms.ValidationError("Escribe una palabra o frase.")
        # En Python y no con `iexact`: SQLite solo pliega mayúsculas en ASCII,
        # así que «HORÓSCOPO» y «horóscopo» le parecerían distintas.
        folded = word.casefold()
        others = FilterWord.objects.exclude(pk=self.instance.pk).values_list("word", flat=True)
        duplicate = next((other for other in others if other.casefold() == folded), None)
        if duplicate:
            raise forms.ValidationError(f"Ya existe el filtro «{duplicate}».")
        return word


class AIFilterInstructionForm(forms.ModelForm):
    class Meta:
        model = AIFilterInstruction
        fields = ("instruction", "active")
        labels = {
            "instruction": "Qué contenido debe filtrar la IA",
            "active": "Instrucción activa",
        }
        widgets = {
            "instruction": forms.Textarea(
                attrs={
                    "rows": 5,
                    "placeholder": "Ej. Artículos de opinión política muy sesgados",
                }
            ),
        }
