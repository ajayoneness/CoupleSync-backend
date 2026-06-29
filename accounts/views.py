from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from rooms.serializers import RoomSerializer
from rooms.services import get_current_room

from .serializers import RegisterSerializer, UserSerializer, tokens_for_user


class RegisterView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(
            {
                "user": UserSerializer(user).data,
                "tokens": tokens_for_user(user),
            },
            status=status.HTTP_201_CREATED,
        )


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        room = get_current_room(request.user)
        return Response(
            {
                "user": UserSerializer(request.user).data,
                "room": RoomSerializer(room).data if room else None,
            }
        )
