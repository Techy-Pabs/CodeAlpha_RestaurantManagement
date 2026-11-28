from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import generics, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer, TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from .serializers import LogoutSerializer, RegisterSerializer, UserSerializer

UNAUTHENTICATED = OpenApiResponse(description="Not logged in, or the access token expired.")
THROTTLED = OpenApiResponse(description="Too many attempts; wait a minute.")


@extend_schema(
    summary="Create a customer account (public)",
    description="Every new account is a customer. Sending a role is rejected with 400.",
    responses={
        201: RegisterSerializer,
        400: OpenApiResponse(
            description="Missing or bad field, taken username or email, weak password, "
            "or a role was sent."
        ),
        429: THROTTLED,
    },
)
class RegisterView(generics.CreateAPIView):
    """Create a customer account. Public."""

    serializer_class = RegisterSerializer
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "register"


@extend_schema_view(
    post=extend_schema(
        summary="Log in: get an access and a refresh token (public)",
        responses={
            200: TokenObtainPairSerializer,
            400: OpenApiResponse(description="username or password missing."),
            401: OpenApiResponse(description="Wrong username or password."),
            429: THROTTLED,
        },
    )
)
class LoginView(TokenObtainPairView):
    """Exchange username and password for an access and a refresh token."""

    throttle_scope = "login"


@extend_schema_view(
    post=extend_schema(
        summary="Swap a refresh token for new tokens (public)",
        responses={
            200: TokenRefreshSerializer,
            400: OpenApiResponse(description="refresh missing."),
            401: OpenApiResponse(description="Refresh token invalid, expired or already used."),
        },
    )
)
class RefreshView(TokenRefreshView):
    """New access token (and, with rotation, a new refresh token)."""


class LogoutView(generics.GenericAPIView):
    """Blacklist a refresh token so it can no longer be used."""

    serializer_class = LogoutSerializer

    @extend_schema(
        responses={
            205: OpenApiResponse(description="Refresh token blacklisted."),
            400: OpenApiResponse(description="Invalid, expired or already used token."),
            401: UNAUTHENTICATED,
        }
    )
    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            token = RefreshToken(serializer.validated_data["refresh"])
            if token.get("user_id") != str(request.user.pk):
                raise TokenError("Token does not belong to this user")
            token.blacklist()
        except TokenError:
            return Response(
                {"detail": "Invalid or expired refresh token."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(status=status.HTTP_205_RESET_CONTENT)


@extend_schema_view(get=extend_schema(responses={200: UserSerializer, 401: UNAUTHENTICATED}))
class MeView(generics.RetrieveAPIView):
    """The logged-in user's own account. Read-only: the role can't be changed here."""

    serializer_class = UserSerializer

    def get_object(self):
        return self.request.user
