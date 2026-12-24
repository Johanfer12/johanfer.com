import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from home_page.models import VisitLog

User = get_user_model()


class CameraViewsTests(TestCase):
    def setUp(self):
        self.regular_user = User.objects.create_user(
            username='visitante',
            password='password123',
        )
        self.superuser = User.objects.create_superuser(
            username='johan',
            email='johan@example.com',
            password='password123',
        )

    def test_anonymous_cannot_access_camera_or_endpoints(self):
        resp = self.client.get('/camara/')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/noticias/login/', resp['Location'])

        self.assertEqual(self.client.get('/camara/auth/').status_code, 401)
        self.assertEqual(self.client.get('/camara/estado/').status_code, 401)
        self.assertEqual(self.client.get('/camara/galeria/').status_code, 401)
        self.assertEqual(
            self.client.get('/camara/galeria/foto/2026-12-23/10-00-00_mov_1.jpg/').status_code,
            401,
        )
        self.assertEqual(
            self.client.post('/camara/heartbeat/', {'viewer_id': 'abc'}).status_code,
            401,
        )
        self.assertEqual(
            self.client.post('/camara/salir/', {'viewer_id': 'abc'}).status_code,
            401,
        )
        self.assertEqual(self.client.post('/camara/apagar/').status_code, 401)
        self.assertEqual(
            self.client.post('/camara/movimiento/', {'enabled': 'true'}).status_code,
            401,
        )
        self.assertEqual(self.client.post('/camara/movimiento/revisar/').status_code, 401)
        self.assertEqual(
            self.client.post('/camara/galeria/eliminar/', {'day': '2026-12-23'}).status_code,
            401,
        )

    def test_regular_user_cannot_access_camera(self):
        self.client.force_login(self.regular_user)
        resp = self.client.get('/camara/')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.client.get('/camara/auth/').status_code, 401)
        self.assertEqual(self.client.get('/camara/estado/').status_code, 401)
        self.assertEqual(self.client.get('/camara/galeria/').status_code, 401)

    def test_superuser_can_open_camera_and_auth_returns_204(self):
        self.client.force_login(self.superuser)
        resp = self.client.get('/camara/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="camera-app"')
        self.assertContains(resp, 'GatoVisión')
        self.assertContains(resp, 'noindex, nofollow')

        auth_resp = self.client.get('/camara/auth/')
        self.assertEqual(auth_resp.status_code, 204)

        self.assertEqual(VisitLog.objects.filter(path__startswith='/camara/').count(), 0)

    def test_header_camera_link_only_visible_to_superuser(self):
        anon_resp = self.client.get('/about/')
        self.assertNotContains(anon_resp, 'href="/camara/"')

        self.client.force_login(self.regular_user)
        user_resp = self.client.get('/about/')
        self.assertNotContains(user_resp, 'href="/camara/"')

        self.client.force_login(self.superuser)
        admin_resp = self.client.get('/about/')
        self.assertContains(admin_resp, 'href="/camara/"')

    @patch('home_page.camera._call_daemon')
    def test_camera_api_endpoints_proxy_to_daemon(self, mock_call):
        self.client.force_login(self.superuser)
        mock_call.return_value = ({'state': 'on', 'usb_on': True, 'viewers': 1}, 200)

        status_resp = self.client.get('/camara/estado/')
        self.assertEqual(status_resp.status_code, 200)
        self.assertEqual(status_resp.json()['state'], 'on')
        mock_call.assert_called_with('GET', '/status')

        missing_resp = self.client.post('/camara/heartbeat/', {})
        self.assertEqual(missing_resp.status_code, 400)

        hb_resp = self.client.post(
            '/camara/heartbeat/',
            data=json.dumps({'viewer_id': 'tab-1'}),
            content_type='application/json',
        )
        self.assertEqual(hb_resp.status_code, 200)
        mock_call.assert_called_with('POST', '/heartbeat', {'viewer_id': 'tab-1'})

        leave_resp = self.client.post('/camara/salir/', {'viewer_id': 'tab-1'})
        self.assertEqual(leave_resp.status_code, 200)
        mock_call.assert_called_with('POST', '/leave', {'viewer_id': 'tab-1'})

        stop_resp = self.client.post('/camara/apagar/')
        self.assertEqual(stop_resp.status_code, 200)
        mock_call.assert_called_with('POST', '/stop', {})

        motion_resp = self.client.post(
            '/camara/movimiento/',
            data=json.dumps({'enabled': True}),
            content_type='application/json',
        )
        self.assertEqual(motion_resp.status_code, 200)
        mock_call.assert_called_with('POST', '/motion', {'enabled': True})

        check_resp = self.client.post('/camara/movimiento/revisar/')
        self.assertEqual(check_resp.status_code, 200)
        mock_call.assert_called_with('POST', '/motion/check', {})

    def test_private_gallery_list_serve_and_delete(self):
        self.client.force_login(self.superuser)
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            day1 = base / '2026-12-22'
            day2 = base / '2026-12-23'
            day1.mkdir()
            day2.mkdir()
            (day1 / '18-00-01_ctrl_01.jpg').write_bytes(b'\xff\xd8\xff\xd9')
            (day2 / '09-30-05_mov_01.jpg').write_bytes(b'\xff\xd8\xff\xd9')
            (day2 / '09-30-05_mov_02.jpg').write_bytes(b'\xff\xd8\xff\xd9')
            (day2 / '09-30-05_mov_snd.wav').write_bytes(b'RIFF\x24\x00\x00\x00WAVE')
            (base / 'config.json').write_text('{}', encoding='utf-8')

            with override_settings(CAM_CAPTURE_DIR=tmpdir):
                list_resp = self.client.get('/camara/galeria/')
                self.assertEqual(list_resp.status_code, 200)
                data = list_resp.json()
                self.assertEqual(data['total_events'], 2)
                self.assertEqual(data['total_photos'], 3)
                self.assertEqual([d['date'] for d in data['days']], ['2026-12-23', '2026-12-22'])
                ev = data['days'][0]['events'][0]
                self.assertEqual(ev['id'], '09-30-05')
                self.assertEqual(ev['count'], 2)
                self.assertTrue(ev['sound_detected'])
                self.assertIsNotNone(ev['audio_url'])

                # Servir foto y audio válidos
                photo_resp = self.client.get('/camara/galeria/foto/2026-12-23/09-30-05_mov_01.jpg/')
                self.assertEqual(photo_resp.status_code, 200)
                self.assertEqual(photo_resp['Content-Type'], 'image/jpeg')
                self.assertIn('private', photo_resp['Cache-Control'])
                photo_resp.close()

                audio_resp = self.client.get('/camara/galeria/audio/2026-12-23/09-30-05_mov_snd.wav/')
                self.assertEqual(audio_resp.status_code, 200)
                self.assertEqual(audio_resp['Content-Type'], 'audio/wav')
                audio_resp.close()

                # Rechazar nombres inválidos / traversal
                bad_resp = self.client.get('/camara/galeria/foto/2026-12-23/config.json/')
                self.assertEqual(bad_resp.status_code, 404)

                # Borrar ráfaga/evento completo (fotos + audio)
                del_ev = self.client.post(
                    '/camara/galeria/eliminar/',
                    data=json.dumps({'day': '2026-12-23', 'event': '09-30-05'}),
                    content_type='application/json',
                )
                self.assertEqual(del_ev.status_code, 200)
                self.assertEqual(del_ev.json()['deleted'], 3)
                self.assertFalse(day2.exists())

                # Borrar un día completo
                del_day = self.client.post(
                    '/camara/galeria/eliminar/',
                    data=json.dumps({'day': '2026-12-22'}),
                    content_type='application/json',
                )
                self.assertEqual(del_day.status_code, 200)
                self.assertFalse(day1.exists())
