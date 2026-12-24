from django.urls import path
from . import camera, views

app_name = 'home_page'

urlpatterns = [
    path('', views.home, name='index'),
    path('robots.txt', views.robots_txt, name='robots_txt'),
    # El manifiesto y el service worker cuelgan de la raíz: el ámbito de un
    # service worker no puede subir por encima de la ruta desde la que se sirve.
    path('manifest.webmanifest', views.manifest_webmanifest, name='manifest'),
    path('sw.js', views.service_worker, name='service_worker'),
    path('offline/', views.offline, name='offline'),
    path('sitemap.xml', views.sitemap_xml, name='sitemap_xml'),
    path('bookshelf/', views.bookshelf, name='bookshelf'),
    path('visitas/', views.visits, name='visits'),
    path('visitas/filas/', views.visits_rows, name='visits_rows'),
    path('visitas/insignia/', views.visits_badge_state, name='visits_badge_state'),
    path('visitas/js/', views.visit_js_beacon, name='visit_js_beacon'),
    path('camara/', camera.camera_view, name='camera'),
    path('camara/auth/', camera.camera_auth, name='camera_auth'),
    path('camara/estado/', camera.camera_status, name='camera_status'),
    path('camara/heartbeat/', camera.camera_heartbeat, name='camera_heartbeat'),
    path('camara/salir/', camera.camera_leave, name='camera_leave'),
    path('camara/apagar/', camera.camera_stop, name='camera_stop'),
    path('camara/movimiento/', camera.camera_motion_toggle, name='camera_motion_toggle'),
    path('camara/movimiento/revisar/', camera.camera_motion_check, name='camera_motion_check'),
    path('camara/galeria/', camera.camera_gallery, name='camera_gallery'),
    path('camara/galeria/foto/<str:day>/<str:filename>/', camera.camera_gallery_photo, name='camera_gallery_photo'),
    path('camara/galeria/audio/<str:day>/<str:filename>/', camera.camera_gallery_audio, name='camera_gallery_audio'),
    path('camara/galeria/eliminar/', camera.camera_gallery_delete, name='camera_gallery_delete'),
    path('bookshelf/stats/', views.stats, name='stats'),
    path('retos/', views.retos, name='retos'),
    path('about/', views.about, name='about'),
]
