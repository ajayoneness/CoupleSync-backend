from rest_framework import serializers

from accounts.serializers import ProfileSerializer

from .models import ChatMessage, Room, RoomMembership


class MemberSerializer(serializers.ModelSerializer):
    """A room member: identity plus their profile, flattened from membership."""

    user_id = serializers.IntegerField(source="user.id", read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)
    profile = ProfileSerializer(source="user.profile", read_only=True)

    class Meta:
        model = RoomMembership
        fields = ("user_id", "username", "profile", "joined_at")


class RoomSerializer(serializers.ModelSerializer):
    members = MemberSerializer(source="memberships", many=True, read_only=True)
    created_by = serializers.IntegerField(source="created_by_id", read_only=True)

    class Meta:
        model = Room
        fields = ("id", "invite_code", "created_by", "created_at", "members")


class JoinRoomSerializer(serializers.Serializer):
    invite_code = serializers.CharField(max_length=6)


class ChatMessageSerializer(serializers.ModelSerializer):
    """Mirrors the chat.message WS payload so REST history and live messages
    have an identical shape on the client."""

    sender_name = serializers.SerializerMethodField()

    class Meta:
        model = ChatMessage
        fields = ("id", "sender_id", "sender_name", "text", "created_at")

    def get_sender_name(self, obj) -> str:
        profile = getattr(obj.sender, "profile", None)
        return profile.display_name if profile else obj.sender.username
