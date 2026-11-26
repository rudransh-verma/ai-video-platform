"""Web review page: watch each finished video and approve, reject with a note, or redo it."""
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from studio import tasks
from studio.models import ChannelConfig, CostEntry, Video


@staff_member_required
def review_list(request):
    waiting = Video.objects.filter(status=Video.Status.AWAITING_APPROVAL).order_by("approval_requested_at")
    others = Video.objects.exclude(status=Video.Status.AWAITING_APPROVAL)[:30]
    config = ChannelConfig.get()
    return render(request, "studio/review_list.html", {
        "waiting": waiting, "others": others, "config": config,
        "weekly_spent": CostEntry.spent_last_7_days(),
    })


@staff_member_required
def review_detail(request, pk):
    video = get_object_or_404(Video, pk=pk)
    return render(request, "studio/review_detail.html", {
        "video": video, "scenes": video.scenes.order_by("index"), "full_caption": video.full_caption(),
        "can_decide": video.status == Video.Status.AWAITING_APPROVAL,
        "can_redo": video.status in (Video.Status.AWAITING_APPROVAL, Video.Status.FAILED),
        "can_resume": video.status in (Video.Status.PAUSED_BUDGET, Video.Status.FAILED),
        "can_rerender": bool(video.final_key) and video.status in (Video.Status.AWAITING_APPROVAL, Video.Status.FAILED),
    })


@staff_member_required
@require_POST
def review_action(request, pk):
    video = get_object_or_404(Video, pk=pk)
    action = request.POST.get("action")
    if action == "approve":
        caption = request.POST.get("caption")
        if caption is not None and caption.strip() and caption.strip() != video.caption.strip():
            video.caption = caption.strip()
            video.save(update_fields=["caption"])
        if tasks.approve(video, source="web"):
            messages.success(request, f"#{video.pk} approved. Posting to Instagram now.")
        else:
            messages.warning(request, f"#{video.pk} is {video.get_status_display()}, so it can't be approved.")
    elif action in ("reject", "redo"):
        note = request.POST.get("note", "").strip() if action == "reject" else ""
        if tasks.reject(video, note):
            messages.success(request, f"Making a new version of #{video.pk}. It will show up here when it's ready.")
        else:
            messages.warning(request, f"#{video.pk} is {video.get_status_display()}, so it can't be redone.")
    elif action == "rerender":
        if tasks.rerender_captions(video):
            messages.success(request, f"Re-rendering #{video.pk} with the current subtitle style. "
                                      "Refresh in a minute or two.")
        else:
            messages.warning(request, f"#{video.pk} can't be re-rendered right now ({video.get_status_display()}).")
    elif action == "resume":
        tasks.resume(video)
        messages.success(request, f"Resumed #{video.pk}.")
    return redirect("review-detail", pk=video.pk)


@staff_member_required
@require_POST
def new_video(request):
    video = tasks.start_video()
    messages.success(request, f"Started video #{video.pk}. It takes a few minutes.")
    return redirect("review-list")
