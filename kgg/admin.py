from django.contrib import admin

from kgg.models import ChangesetRecord


@admin.register(ChangesetRecord)
class ChangesetRecordAdmin(admin.ModelAdmin):
    """Read-only: the history is only written through kgg-core."""

    list_display = ['timestamp', 'author', 'source', 'changeset_id']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
