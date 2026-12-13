from django.contrib import admin

from .models import AuditEntry


@admin.register(AuditEntry)
class AuditEntryAdmin(admin.ModelAdmin):
    list_display = ("at", "username", "action", "model", "object_id", "object_repr")
    list_filter = ("action", "model")
    search_fields = ("username", "object_repr", "object_id", "model")
    date_hierarchy = "at"
    readonly_fields = (
        "at",
        "user",
        "username",
        "ip",
        "action",
        "model",
        "object_id",
        "object_repr",
        "changes",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
