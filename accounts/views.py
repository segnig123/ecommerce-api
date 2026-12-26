from django.contrib.auth import get_user_model

from rest_framework.generics import (
    CreateAPIView,
    RetrieveAPIView,
    GenericAPIView,
    ListAPIView
)
from rest_framework.permissions import (
    AllowAny,
    IsAuthenticated,
    IsAdminUser
)
from rest_framework.response import Response
from rest_framework import status

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.throttling import AnonRateThrottle
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import RefreshToken

from .emails import request_password_reset

from .serializers import (
    RegisterSerializer,
    UserProfileSerializer,
    ChangePasswordSerializer,
    LogoutSerializer,
    PasswordResetRequestSerializer,
    PasswordResetTokenSerializer,
    PasswordResetConfirmSerializer,
)

from .docs import (
    register_docs,
    user_profile_docs,
    change_password_docs,
    user_list_docs,
)


User = get_user_model()


class PasswordResetThrottle(AnonRateThrottle):
    scope = "password_reset"


@register_docs
class RegisterView(CreateAPIView):

    serializer_class = RegisterSerializer
    permission_classes = [AllowAny]

   
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)


@user_profile_docs
class UserProfileView(RetrieveAPIView):

    serializer_class = UserProfileSerializer
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_object(self):
        return self.request.user


@change_password_docs
class ChangePasswordView(GenericAPIView):

    serializer_class = ChangePasswordSerializer
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)

        serializer.is_valid(raise_exception=True)

        serializer.save()

        return Response(
            {"message": "Password changed successfully."},
            status=status.HTTP_200_OK
        )


@user_list_docs
class UserListView(ListAPIView):

    queryset = User.objects.all()
    serializer_class = UserProfileSerializer
    permission_classes = [IsAdminUser]

    
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class LogoutView(GenericAPIView):
    """Blacklist the caller's refresh token."""

    serializer_class = LogoutSerializer
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Log out",
        responses={204: None, 400: OpenApiResponse(description="Invalid token.")},
        tags=["Accounts"],
    )
    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        invalid = Response(
            {"detail": "Invalid or expired refresh token."},
            status=status.HTTP_400_BAD_REQUEST,
        )

        try:
            token = RefreshToken(serializer.validated_data["refresh"])
            if str(token[api_settings.USER_ID_CLAIM]) != str(request.user.pk):
                return invalid
            token.blacklist()
        except (TokenError, KeyError):
            return invalid

        return Response(status=status.HTTP_204_NO_CONTENT)


class PasswordResetBaseView(GenericAPIView):
    authentication_classes = []
    permission_classes = [AllowAny]


class PasswordResetRequestView(PasswordResetBaseView):
    serializer_class = PasswordResetRequestSerializer
    throttle_classes = [PasswordResetThrottle]

    @extend_schema(
        summary="Request a password reset e-mail",
        responses={200: OpenApiResponse(description="Same reply for any e-mail.")},
        tags=["Accounts"],
    )
    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        request_password_reset(serializer.validated_data["email"])

        return Response({
            "message": (
                "If an account exists for that e-mail, "
                "a reset link has been sent."
            )
        })


class PasswordResetValidateView(PasswordResetBaseView):
    serializer_class = PasswordResetTokenSerializer

    @extend_schema(
        summary="Check a password reset link",
        responses={200: OpenApiResponse(description="The link is usable.")},
        tags=["Accounts"],
    )
    def post(self, request):
        self.get_serializer(data=request.data).is_valid(raise_exception=True)
        return Response({"valid": True})


class PasswordResetConfirmView(PasswordResetBaseView):
    serializer_class = PasswordResetConfirmSerializer

    @extend_schema(
        summary="Set a new password",
        responses={200: OpenApiResponse(description="Password changed.")},
        tags=["Accounts"],
    )
    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response({"message": "Password reset. You can now log in."})
