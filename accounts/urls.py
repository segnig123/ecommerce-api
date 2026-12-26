from django.urls import path
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenRefreshView,
)
from .views import (
    RegisterView,
    UserProfileView,
    ChangePasswordView,
    UserListView,
    LogoutView,
    PasswordResetRequestView,
    PasswordResetValidateView,
    PasswordResetConfirmView,
)

urlpatterns = [
    path('register/', RegisterView.as_view(), name='register'),
    path('token/', TokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    path('profile/', UserProfileView.as_view(), name='user_profile'),
    path(
        'change-password/',
        ChangePasswordView.as_view(),
        name='change_password'
    ),
    path('logout/', LogoutView.as_view(), name='logout'),
    path(
        'password-reset/',
        PasswordResetRequestView.as_view(),
        name='password_reset'
    ),
    path(
        'password-reset/validate/',
        PasswordResetValidateView.as_view(),
        name='password_reset_validate'
    ),
    path(
        'password-reset/confirm/',
        PasswordResetConfirmView.as_view(),
        name='password_reset_confirm'
    ),
    path('users/', UserListView.as_view(), name='user_list'),
]