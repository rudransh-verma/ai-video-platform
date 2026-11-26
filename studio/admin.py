from django.contrib import admin, messages
from django.utils.html import format_html

from studio import tasks
from studio.models import Character, ChannelConfig, ContentTheme, CostEntry, Scene, Video


@admin.register(ChannelConfig)
class ChannelConfigAdmin(admin.ModelAdmin):
    fieldsets = (
        ("Channel", {"fields": ("name", "niche", "audience", "tone", "language", "enabled")}),
        ("Look and length", {"fields": ("style", "visual_style", "target_seconds", "scene_count", "provider_order",
                                         "elevenlabs_voice_id", "music_volume")}),
        ("Format", {"fields": ("content_format", "skit_seconds", "skit_language", "skit_audio", "caption_script",
                                "skit_keyframes")}),
        ("Caption", {"fields": ("caption_footer", "base_hashtags")}),
        ("Quality gates", {"fields": ("min_script_score", "min_frame_score")}),
        ("Money and approval", {"fields": ("per_video_cap_usd", "weekly_cap_usd", "auto_approve_hours")}),
    )

    def has_add_permission(self, request):
        return not ChannelConfig.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Character)
class CharacterAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "voice_id", "active")
    list_editable = ("active",)


@admin.register(ContentTheme)
class ContentThemeAdmin(admin.ModelAdmin):
    list_display = ("title", "weight", "active")
    list_editable = ("weight", "active")


class SceneInline(admin.TabularInline):
    model = Scene
    extra = 0
    fields = ("index", "status", "provider", "attempts", "qa_score", "narration", "visual_prompt", "error")
    readonly_fields = ("status", "provider", "attempts", "qa_score", "error")


@admin.register(Video)
class VideoAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "status", "revision", "script_score", "cost", "created_at", "link")
    list_filter = ("status", "style")
    search_fields = ("title", "topic", "caption")
    inlines = [SceneInline]
    readonly_fields = ("final_preview", "spent", "instagram_permalink", "error", "created_at", "updated_at")
    actions = ["approve_and_post", "redo", "resume", "retry_publish"]

    @admin.display(description="Cost")
    def cost(self, obj):
        return f"${obj.spent_usd:.2f}"

    @admin.display(description="Spent")
    def spent(self, obj):
        return f"${obj.spent_usd:.2f}"

    @admin.display(description="Instagram")
    def link(self, obj):
        return format_html('<a href="{}" target="_blank">open</a>', obj.instagram_permalink) if obj.instagram_permalink else ""

    @admin.display(description="Preview")
    def final_preview(self, obj):
        if not obj.final_url:
            return "-"
        return format_html('<video src="{}" controls style="max-height:480px"></video>', obj.final_url)

    @admin.action(description="Approve and post to Instagram")
    def approve_and_post(self, request, queryset):
        n = sum(1 for v in queryset if tasks.approve(v, source="admin"))
        self.message_user(request, f"Approved {n} video(s).")

    @admin.action(description="Redo (new version using the Feedback field's last line)")
    def redo(self, request, queryset):
        for v in queryset:
            note = (v.feedback.strip().splitlines() or [""])[-1]
            tasks.reject(v, note)
        self.message_user(request, "Redo started.")

    @admin.action(description="Resume paused or failed video")
    def resume(self, request, queryset):
        for v in queryset.filter(status__in=[Video.Status.PAUSED_BUDGET, Video.Status.FAILED]):
            tasks.resume(v)
        self.message_user(request, "Resumed.")

    @admin.action(description="Retry publishing")
    def retry_publish(self, request, queryset):
        for v in queryset.filter(status__in=[Video.Status.APPROVED, Video.Status.PUBLISHING]):
            tasks.publish_video.delay(v.pk)
        self.message_user(request, "Publishing queued.", messages.INFO)


@admin.register(CostEntry)
class CostEntryAdmin(admin.ModelAdmin):
    list_display = ("created_at", "video", "service", "amount_usd", "description")
    list_filter = ("service",)
