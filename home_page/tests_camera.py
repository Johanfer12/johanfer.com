import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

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
        self.assertEqual(
            self.client.post('/camara/heartbeat/', {'viewer_id': 'abc'}).status_code,
            401,
        )
        self.assertEqual(
            self.client.post('/camara/salir/', {'viewer_id': 'abc'}).status_code,
            401,
        )
        self.assertEqual(self.client.post('/camara/apagar/').status_code, 401)

    def test_regular_user_cannot_access_camera(self):
        self.client.force_login(self.regular_user)
        resp = self.client.get('/camara/')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.client.get('/camara/auth/').status_code, 401)
        self.assertEqual(self.client.get('/camara/estado/').status_code, 401)

    def test_superuser_can_open_camera_and_auth_returns_204(self):
        self.client.force_login(self.superuser)
        resp = self.client.get('/camara/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="camera-app"')
        self.assertContains(resp, 'noindex, nofollow')

        auth_resp = self.client.get('/camara/auth/')
        self.assertEqual(auth_resp.status_code, 204)

        # VisitLogMiddleware debe omitir /camara/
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
