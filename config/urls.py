from django.contrib import admin
from django.urls import path
from django.views.generic import RedirectView

from studio import review, settings_page, views

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="review-list", permanent=False)),
    path("review/", review.review_list, name="review-list"),
    path("review/new/", review.new_video, name="review-new"),
    path("review/<int:pk>/", review.review_detail, name="review-detail"),
    path("review/<int:pk>/action/", review.review_action, name="review-action"),
    path("settings/", settings_page.settings_view, name="settings"),
    path("settings/subtitles/preview/", settings_page.subtitle_preview, name="subtitle-preview"),
    path("settings/subtitles/font/<str:name>", settings_page.subtitle_font, name="subtitle-font"),
    path("admin/", admin.site.urls),
    path("health/", views.health, name="health"),
    path("media/<path:path>", views.media_file, name="media-file"),
    path("telegram/webhook/<str:secret>/", views.telegram_webhook, name="telegram-webhook"),
]
