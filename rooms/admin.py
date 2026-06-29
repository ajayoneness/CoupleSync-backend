from django.contrib import admin

from .models import ChatMessage, Room, RoomMembership


class RoomMembershipInline(admin.TabularInline):
    model = RoomMembership
    extra = 0


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display = ("id", "invite_code", "created_by", "member_count", "created_at")
    search_fields = ("invite_code", "created_by__username")
    inlines = [RoomMembershipInline]


@admin.register(RoomMembership)
class RoomMembershipAdmin(admin.ModelAdmin):
    list_display = ("room", "user", "joined_at")
    search_fields = ("room__invite_code", "user__username")


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ("id", "room", "sender", "text", "created_at")
    search_fields = ("room__invite_code", "sender__username", "text")
    list_filter = ("created_at",)
