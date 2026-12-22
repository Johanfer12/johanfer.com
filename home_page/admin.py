from django.contrib import admin
from .models import Book, DeletedBook, OwnerSignature, VisitLog

@admin.register(Book)
class BookAdmin(admin.ModelAdmin):
    list_display = ('title', 'author', 'my_rating', 'date_read', 'num_pages', 'published_year')
    search_fields = ('title', 'author', 'goodreads_id', 'hardcover_id', 'isbn')


@admin.register(DeletedBook)
class DeletedBookAdmin(admin.ModelAdmin):
    list_display = ('title', 'author', 'deleted_at')
    search_fields = ('title', 'author')


@admin.register(VisitLog)
class VisitLogAdmin(admin.ModelAdmin):
    list_display = ('visited_at', 'ip_address', 'visitor_id', 'country_code', 'country', 'path')
    search_fields = ('ip_address', 'visitor_id', 'country_code', 'country', 'path', 'user_agent', 'device_model')
    list_filter = ('country_code', 'country', 'visited_at')


@admin.register(OwnerSignature)
class OwnerSignatureAdmin(admin.ModelAdmin):
    list_display = ('ip_address', 'visitor_id', 'first_seen', 'last_seen')
    search_fields = ('ip_address', 'visitor_id')
