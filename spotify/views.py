from django.core.cache import cache
from django.db.models import Count
from django.db.models.functions import TruncMonth
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.shortcuts import render
import json

from .models import DeletedSongs, SpotifyFavorites

SPOTIFY_STATS_CACHE_KEY = 'spotify-stats-context'
SPOTIFY_STATS_CACHE_TTL = 60 * 60 * 24

# Meses a mano y no con strftime('%B'): ese depende del locale del sistema, que
# en la Pi y en local es inglés, y la gráfica salía con «February 2017».
MONTH_NAMES = (
    'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio',
    'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre',
)

TOP_PLAYLIST_ID = '1sZ3u7s7hpzjTc9I5BgwEb'
TOP_PLAYLIST_URL = f'https://open.spotify.com/playlist/{TOP_PLAYLIST_ID}'
TOP_PLAYLIST_EMBED_URL = f'https://open.spotify.com/embed/playlist/{TOP_PLAYLIST_ID}?utm_source=generator&theme=0'


# Los datos de SpotifyFavorites/DeletedSongs ya no se sincronizan con la API
# (requiere plan de pago); las vistas muestran la última información guardada.
def spotify_dashboard(request):
    context = {
        'spotify_playlist_url': TOP_PLAYLIST_URL,
        'spotify_playlist_embed_url': TOP_PLAYLIST_EMBED_URL,
        'spotify_playlist_title': 'Mis Top Canciones',
    }
    return render(request, 'dashboard.html', context)

def _build_spotify_stats_context():
    # Top 5 géneros (excluyendo N/A)
    top_genres = SpotifyFavorites.objects.values('genre')\
        .exclude(genre='')\
        .exclude(genre='N/A')\
        .annotate(total=Count('id'))\
        .order_by('-total')[:5]

    # Capitalizar cada palabra en los géneros
    genres_labels = [' '.join(word.capitalize() for word in entry['genre'].split()) for entry in top_genres]
    genres_values = [entry['total'] for entry in top_genres]

    # Top 5 artistas
    top_artists = SpotifyFavorites.objects.values('artist_name')\
        .annotate(total=Count('id'))\
        .order_by('-total')[:5]

    artists_labels = [entry['artist_name'] for entry in top_artists]
    artists_values = [entry['total'] for entry in top_artists]

    # Canciones por mes
    songs_by_month = SpotifyFavorites.objects.annotate(
        month=TruncMonth('added_at')
    ).values('month').annotate(
        total=Count('id')
    ).order_by('month')

    months_labels = [f"{MONTH_NAMES[entry['month'].month - 1]} {entry['month'].year}" for entry in songs_by_month]
    months_values = [entry['total'] for entry in songs_by_month]

    return {
        'genres_labels': json.dumps(genres_labels),
        'genres_values': json.dumps(genres_values),
        'artists_labels': json.dumps(artists_labels),
        'artists_values': json.dumps(artists_values),
        'months_labels': json.dumps(months_labels),
        'months_values': json.dumps(months_values),
    }


@receiver([post_save, post_delete], sender=SpotifyFavorites)
def clear_spotify_stats_cache(**kwargs):
    cache.delete(SPOTIFY_STATS_CACHE_KEY)


def spotify_stats(request):
    context = cache.get_or_set(
        SPOTIFY_STATS_CACHE_KEY,
        _build_spotify_stats_context,
        SPOTIFY_STATS_CACHE_TTL,
    )
    return render(request, 'sp_stats.html', context)


def spotify_deleted(request):
    deleted_songs = list(DeletedSongs.objects.all())
    context = {
        'deleted_songs': deleted_songs,
        'total_deleted': len(deleted_songs),
    }
    return render(request, 'sp_deleted.html', context)
