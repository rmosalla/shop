from django.apps import AppConfig


class SalesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "sales"

    def ready(self):
        from core.models import register_document_source

        from .models import Sale

        def has_documents():
            return Sale.objects.exists()

        def uses_currency(code):
            return False

        register_document_source("sales", has_documents, uses_currency)
