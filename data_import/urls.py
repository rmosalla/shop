from django.urls import path

from . import views

app_name = "data_import"

urlpatterns = [
    path("", views.import_page, name="import"),
    path("template/", views.download_template, name="template"),
]
