from django.apps import AppConfig


class LedgerConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "ledger"

    def ready(self):
        from core.models import register_document_source

        from .models import LedgerEntry

        def has_documents():
            return LedgerEntry.objects.exists()

        def uses_currency(code):
            return LedgerEntry.objects.filter(currency=code).exists()

        register_document_source("ledger", has_documents, uses_currency)
