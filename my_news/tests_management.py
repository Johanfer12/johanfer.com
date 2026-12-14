from django.contrib.auth import get_user_model
from django.templatetags.static import static
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import AIFilterInstruction, FeedSource, FilterWord, News


class FeedManagementTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username='admin', email='admin@example.com', password='pass'
        )
        self.source = FeedSource.objects.create(
            name='Tecnología', url='https://example.com/feed.xml'
        )
        self.word_filter = FilterWord.objects.create(word='horóscopo')
        self.ai_filter = AIFilterInstruction.objects.create(
            instruction='Artículos de opinión muy sesgados'
        )

    def login(self):
        self.client.force_login(self.user)

    def test_management_requires_superuser(self):
        response = self.client.get(reverse('my_news:feed_management'))

        self.assertEqual(response.status_code, 302)
        self.assertIn('/noticias/login/', response.url)

        regular_user = get_user_model().objects.create_user('lector', password='pass')
        self.client.force_login(regular_user)
        response = self.client.post(reverse('my_news:source_toggle', args=[self.source.pk]))
        self.assertEqual(response.status_code, 302)
        self.source.refresh_from_db()
        self.assertTrue(self.source.active)

    def test_dashboard_lists_sources_and_both_filter_types(self):
        self.login()

        response = self.client.get(reverse('my_news:feed_management'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Tecnología')
        self.assertContains(response, 'horóscopo')
        self.assertContains(response, 'Artículos de opinión muy sesgados')
        self.assertContains(response, 'data-management-tab', count=3)
        self.assertContains(response, 'data-management-panel', count=3)
        self.assertContains(response, 'management-grid-words')
        self.assertContains(response, 'management-word-card')
        self.assertContains(response, 'aria-label="Pausar horóscopo"')
        self.assertContains(response, 'aria-label="Editar horóscopo"')
        self.assertContains(response, 'data-word-filter-edit')
        self.assertContains(response, 'id="word-filter-edit-modal"')
        self.assertContains(response, 'aria-controls="word-filters" aria-selected="true"')
        self.assertContains(response, 'aria-controls="sources" aria-selected="false"')
        self.assertContains(response, 'aria-label="Eliminar horóscopo"')
        # static() y no el nombre a pelo: en producción lleva el hash del manifest.
        self.assertContains(response, static('js/feed_management.js'))
        self.assertNotContains(response, '/j_admin/')

        news_response = self.client.get(reverse('my_news:news_list'))
        self.assertContains(news_response, reverse('my_news:feed_management'))
        self.assertNotContains(news_response, '/j_admin/my_news/filterword/')

    def test_source_can_be_created_and_rejects_invalid_threshold(self):
        self.login()
        create_url = reverse('my_news:source_create')

        invalid = self.client.post(create_url, {
            'name': 'Inválida',
            'url': 'https://invalid.example/feed',
            'active': 'on',
            'similarity_threshold': '1.5',
        })
        self.assertEqual(invalid.status_code, 200)
        self.assertIn('similarity_threshold', invalid.context['form'].errors)
        self.assertFalse(FeedSource.objects.filter(name='Inválida').exists())

        valid = self.client.post(create_url, {
            'name': 'Ciencia',
            'url': 'https://science.example/feed',
            'active': 'on',
            'deep_search': 'on',
            'translate_titles': 'on',
            'similarity_threshold': '0.88',
        })
        self.assertRedirects(
            valid, reverse('my_news:feed_management') + '#sources',
            fetch_redirect_response=False,
        )
        source = FeedSource.objects.get(name='Ciencia')
        self.assertTrue(source.active)
        self.assertTrue(source.deep_search)
        self.assertTrue(source.translate_titles)
        # Sin la casilla en el POST, la fuente queda fuera de la vista pública.
        self.assertFalse(source.show_public)
        self.assertEqual(source.similarity_threshold, 0.88)

    def test_source_can_be_edited_and_toggled_only_by_post(self):
        self.login()
        edit_url = reverse('my_news:source_edit', args=[self.source.pk])
        response = self.client.post(edit_url, {
            'name': 'Tecnología diaria',
            'url': self.source.url,
            'active': 'on',
            'similarity_threshold': '0.91',
        })
        self.assertEqual(response.status_code, 302)
        self.source.refresh_from_db()
        self.assertEqual(self.source.name, 'Tecnología diaria')
        self.assertEqual(self.source.similarity_threshold, 0.91)

        toggle_url = reverse('my_news:source_toggle', args=[self.source.pk])
        self.assertEqual(self.client.get(toggle_url).status_code, 405)
        self.client.post(toggle_url)
        self.source.refresh_from_db()
        self.assertFalse(self.source.active)

    def test_word_and_ai_filters_can_be_created(self):
        self.login()

        word_response = self.client.post(reverse('my_news:word_filter_create'), {
            'word': 'rumor sin confirmar',
            'active': 'on',
            'title_only': 'on',
        })
        self.assertEqual(word_response.status_code, 302)
        word_filter = FilterWord.objects.get(word='rumor sin confirmar')
        self.assertTrue(word_filter.title_only)

        ai_response = self.client.post(reverse('my_news:ai_filter_create'), {
            'instruction': 'Contenido patrocinado sin identificar',
            'active': 'on',
        })
        self.assertEqual(ai_response.status_code, 302)
        self.assertTrue(
            AIFilterInstruction.objects.filter(
                instruction='Contenido patrocinado sin identificar', active=True
            ).exists()
        )

    def test_word_filter_quick_create_from_feed_answers_json(self):
        self.login()
        url = reverse('my_news:word_filter_create')
        ajax = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}

        created = self.client.post(url, {'word': '  oferta flash ', 'active': 'on'}, **ajax)
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.json()['status'], 'success')
        word_filter = FilterWord.objects.get(word='oferta flash')
        self.assertTrue(word_filter.active)
        # Sin la casilla marcada, el formulario manda False.
        self.assertFalse(word_filter.title_only)

        # El duplicado se detecta sin distinguir mayúsculas y se explica.
        duplicate = self.client.post(url, {'word': 'HORÓSCOPO', 'active': 'on'}, **ajax)
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn('horóscopo', duplicate.json()['message'])
        self.assertEqual(FilterWord.objects.filter(word__iexact='horóscopo').count(), 1)

        news_response = self.client.get(reverse('my_news:news_list'))
        self.assertContains(news_response, 'id="filterWordBtn"')
        self.assertContains(news_response, 'id="news-filter-modal"')

    def test_word_filter_can_be_edited_toggled_and_deleted(self):
        self.login()
        edit_url = reverse('my_news:word_filter_edit', args=[self.word_filter.pk])

        response = self.client.post(edit_url, {
            'word': 'astrología',
            'active': 'on',
            'title_only': 'on',
        })
        self.assertEqual(response.status_code, 302)
        self.word_filter.refresh_from_db()
        self.assertEqual(self.word_filter.word, 'astrología')
        self.assertTrue(self.word_filter.title_only)

        toggle_url = reverse('my_news:word_filter_toggle', args=[self.word_filter.pk])
        self.client.post(toggle_url)
        self.word_filter.refresh_from_db()
        self.assertFalse(self.word_filter.active)

        delete_url = reverse('my_news:word_filter_delete', args=[self.word_filter.pk])
        self.assertEqual(self.client.get(delete_url).status_code, 200)
        self.client.post(delete_url, {'confirmation': 'delete'})
        self.assertFalse(FilterWord.objects.filter(pk=self.word_filter.pk).exists())

    def test_management_dashboard_keeps_its_queries_bounded(self):
        self.login()

        # Dos consultas son de sesión/autenticación. Del resto: fuentes,
        # filtros de IA, el total de palabras que casan, la primera tanda y
        # los totales de la pestaña. Ninguna crece con el número de filtros.
        with self.assertNumQueries(7):
            response = self.client.get(reverse('my_news:feed_management'))

        self.assertEqual(response.status_code, 200)

    def test_ai_filter_can_be_edited_toggled_and_deleted(self):
        self.login()
        edit_url = reverse('my_news:ai_filter_edit', args=[self.ai_filter.pk])

        response = self.client.post(edit_url, {
            'instruction': 'Publicidad encubierta',
            'active': 'on',
        })
        self.assertEqual(response.status_code, 302)
        self.ai_filter.refresh_from_db()
        self.assertEqual(self.ai_filter.instruction, 'Publicidad encubierta')

        toggle_url = reverse('my_news:ai_filter_toggle', args=[self.ai_filter.pk])
        self.client.post(toggle_url)
        self.ai_filter.refresh_from_db()
        self.assertFalse(self.ai_filter.active)

        delete_url = reverse('my_news:ai_filter_delete', args=[self.ai_filter.pk])
        self.assertEqual(self.client.get(delete_url).status_code, 200)
        self.client.post(delete_url, {'confirmation': 'delete'})
        self.assertFalse(AIFilterInstruction.objects.filter(pk=self.ai_filter.pk).exists())

    def test_source_delete_warns_about_and_removes_related_news(self):
        self.login()
        News.objects.create(
            title='Noticia asociada', description='Texto',
            link='https://example.com/news', published_date=timezone.now(),
            source=self.source, guid='management-delete', is_ai_processed=True,
        )
        delete_url = reverse('my_news:source_delete', args=[self.source.pk])

        confirmation = self.client.get(delete_url)
        self.assertContains(confirmation, '<strong>1</strong>', html=True)
        self.assertContains(confirmation, 'noticias asociadas')

        rejected = self.client.post(delete_url, {})
        self.assertEqual(rejected.status_code, 400)
        self.assertTrue(FeedSource.objects.filter(pk=self.source.pk).exists())

        accepted = self.client.post(delete_url, {'confirmation': 'delete'})
        self.assertEqual(accepted.status_code, 302)
        self.assertFalse(FeedSource.objects.filter(pk=self.source.pk).exists())
        self.assertFalse(News.objects.filter(guid='management-delete').exists())


class WordFilterSearchTests(TestCase):
    """Búsqueda y carga por tandas de las palabras filtro."""

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username='admin', email='admin@example.com', password='pass'
        )
        self.client.force_login(self.user)
        # Más de una tanda, para que la paginación se ejercite de verdad.
        self.total = 95
        FilterWord.objects.bulk_create([
            FilterWord(word=f'palabra-{index:03d}', active=index % 2 == 0)
            for index in range(self.total)
        ])
        self.vox = FilterWord.objects.create(word='Vox', active=True)

    def rows(self, **params):
        return self.client.get(reverse('my_news:word_filter_rows'), params)

    def test_dashboard_only_renders_the_first_batch(self):
        response = self.client.get(reverse('my_news:feed_management'))

        from my_news.views import WORD_FILTERS_PAGE_SIZE
        self.assertEqual(
            response.content.count(b'data-word-filter-card'), WORD_FILTERS_PAGE_SIZE
        )
        self.assertContains(response, 'data-word-filter-search')
        # El contador de la pestaña sigue hablando del total, no de lo pintado.
        self.assertContains(response, f'/{self.total + 1}</span>')

    def test_icons_are_declared_once_instead_of_per_card(self):
        response = self.client.get(reverse('my_news:feed_management'))

        # El dibujo de la papelera aparece una vez, en el sprite; las tarjetas
        # solo lo referencian. Era la mayor parte del peso de la página.
        self.assertContains(response, 'id="ic-filter-delete"', count=1)
        self.assertContains(response, 'href="#ic-filter-delete"', count=40)

    def test_search_matches_anywhere_in_the_word_and_ignores_case(self):
        response = self.rows(q='vox')

        payload = response.json()
        self.assertEqual(payload['matched'], 1)
        self.assertIn('Vox', payload['html'])

    def test_search_covers_rows_beyond_the_loaded_batch(self):
        # 'palabra-094' cae fuera de la primera tanda: si la búsqueda mirara
        # solo lo cargado, no aparecería.
        payload = self.rows(q='palabra-094').json()

        self.assertEqual(payload['matched'], 1)
        self.assertIn('palabra-094', payload['html'])

    def test_batches_walk_the_whole_list_without_repeating(self):
        first = self.rows().json()
        second = self.rows(offset=first['next_offset']).json()
        third = self.rows(offset=second['next_offset']).json()

        self.assertEqual(first['matched'], self.total + 1)
        self.assertTrue(first['has_more'])
        self.assertTrue(second['has_more'])
        self.assertFalse(third['has_more'])
        self.assertEqual(
            first['returned'] + second['returned'] + third['returned'], self.total + 1
        )

    def test_state_filter_splits_active_from_paused(self):
        active = self.rows(estado='active').json()
        paused = self.rows(estado='paused').json()

        self.assertEqual(active['matched'] + paused['matched'], self.total + 1)
        self.assertEqual(paused['matched'], FilterWord.objects.filter(active=False).count())

    def test_unknown_state_falls_back_to_all(self):
        self.assertEqual(self.rows(estado='inventado').json()['matched'], self.total + 1)

    def test_negative_offset_does_not_walk_off_the_list(self):
        payload = self.rows(offset=-20).json()

        self.assertEqual(payload['next_offset'], 40)
        self.assertIn('palabra-000', payload['html'])

    def test_unreadable_offset_starts_from_the_beginning(self):
        self.assertEqual(self.rows(offset='abc').json()['next_offset'], 40)

    def test_search_without_matches_returns_an_empty_batch(self):
        payload = self.rows(q='no-existe-esta-palabra').json()

        self.assertEqual(payload['matched'], 0)
        self.assertEqual(payload['html'], '')
        self.assertFalse(payload['has_more'])

    def test_rows_endpoint_is_bounded_and_superuser_only(self):
        with self.assertNumQueries(4):
            self.rows(q='palabra')

        self.client.logout()
        response = self.rows()
        self.assertEqual(response.status_code, 302)
        self.assertIn('/noticias/login/', response.url)

    def test_ajax_toggle_answers_json_without_redirecting(self):
        response = self.client.post(
            reverse('my_news:word_filter_toggle', args=[self.vox.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload['active'])
        self.vox.refresh_from_db()
        self.assertFalse(self.vox.active)

    def test_plain_toggle_still_redirects_for_the_no_javascript_path(self):
        response = self.client.post(
            reverse('my_news:word_filter_toggle', args=[self.vox.pk])
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('word-filters', response.url)

    def _filtered_news(self, word, count, *, days_ago=0):
        source, _ = FeedSource.objects.get_or_create(
            name='Fuente', defaults={'url': 'https://example.com/feed.xml'}
        )
        created = timezone.now() - timezone.timedelta(days=days_ago)
        for index in range(count):
            news = News.objects.create(
                title=f'{word.word} {days_ago} {index}', description='Texto',
                link=f'https://example.com/{word.pk}/{days_ago}/{index}',
                published_date=created, source=source,
                guid=f'orden-{word.pk}-{days_ago}-{index}',
                filtered_by=word, is_filtered=True,
            )
            # `auto_now_add` ignora el valor que se le pase al crear.
            News.objects.filter(pk=news.pk).update(created_at=created)

    def test_order_by_most_filtered_in_the_recent_window(self):
        tail = FilterWord.objects.get(word='palabra-094')
        self._filtered_news(tail, 3)
        self._filtered_news(self.vox, 2)
        # Las viejas no cuentan: si contaran, Vox pasaría por delante.
        self._filtered_news(self.vox, 5, days_ago=20)

        payload = self.rows(orden='filtradas').json()

        html = payload['html']
        self.assertLess(html.index('palabra-094'), html.index('>Vox<'))
        self.assertLess(html.index('>Vox<'), html.index('palabra-000'))
        self.assertIn('2 filtradas', html)

    def test_alphabetical_order_is_the_default(self):
        self._filtered_news(self.vox, 3)

        self.assertIn('palabra-000', self.rows().json()['html'])
        self.assertIn('palabra-000', self.rows(orden='inventado').json()['html'])
