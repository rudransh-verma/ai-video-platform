from django.contrib import admin
from django.urls import path

from studio import views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("health/", views.health, name="health"),
    path("telegram/webhook/<str:secret>/", views.telegram_webhook, name="telegram-webhook"),
]
