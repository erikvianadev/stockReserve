"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path
from inventory.views import (
    ReservationDetailView, ReservationCreateView, 
    ReservationConfirmView, ReservationCancelView, LogoutView
    )
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from drf_spectacular.utils import (
    extend_schema,
    extend_schema_view,
    OpenApiResponse,
)
from rest_framework_simplejwt.serializers import (
    TokenObtainPairSerializer,
    TokenRefreshSerializer,
)
from inventory.serializers import (
    DetailCodeErrorSerializer,
    DetailErrorSerializer,
    RefreshTokenValidationErrorSerializer,
    TokenObtainValidationErrorSerializer,
)
from inventory.openapi_schemas import OpenApiAnyOf

@extend_schema_view(
    post=extend_schema(
        summary='Obtain JWT token pair',
        description=(
            'Validates user credentials and returns an access and refresh token '
            'pair. Invalid credentials are rejected.'
        ),
        request=TokenObtainPairSerializer,
        responses={
            200: OpenApiResponse(
                response=TokenObtainPairSerializer,
                description='Access and refresh tokens issued.',
            ),
            400: OpenApiResponse(
                response=OpenApiAnyOf(
                    component_name='TokenObtainBadRequest',
                    serializers=[
                        DetailErrorSerializer,
                        TokenObtainValidationErrorSerializer,
                    ],
                ),
                description='Malformed request or credential fields failed validation.',
            ),
            401: OpenApiResponse(
                response=DetailErrorSerializer,
                description='Credentials are invalid or the account is inactive.',
            ),
        },
        tags=['Authentication'],
    )
)
class DocumentedTokenObtainPairView(TokenObtainPairView):
    pass


@extend_schema_view(
    post=extend_schema(
        summary='Refresh JWT token pair',
        description=(
            'Validates a refresh token and returns a new access token. '
            'Refresh-token rotation is enabled, so a new refresh token is '
            'also returned and the submitted token is blacklisted.'
        ),
        request=TokenRefreshSerializer,
        responses={
            200: OpenApiResponse(
                response=TokenRefreshSerializer,
                description='A new access token and rotated refresh token.',
            ),
            400: OpenApiResponse(
                response=OpenApiAnyOf(
                    component_name='TokenRefreshBadRequest',
                    serializers=[
                        DetailErrorSerializer,
                        RefreshTokenValidationErrorSerializer,
                    ],
                ),
                description='Malformed request or refresh field failed validation.',
            ),
            401: OpenApiResponse(
                response=DetailCodeErrorSerializer,
                description=(
                    'The refresh token is invalid, expired or revoked, '
                    'or its user is inactive.'
                ),
            ),
        },
        tags=['Authentication'],
    )
)
class DocumentedTokenRefreshView(TokenRefreshView):
    pass

urlpatterns = [
    path('admin/', admin.site.urls),
    path(
        'api/reservations/<int:pk>/', 
        ReservationDetailView.as_view(), 
        name='reservation-detail'
    ),
    path(
        'api/reservations/',
        ReservationCreateView.as_view(),
        name='reservation-create'
    ),
    path(
        'api/reservations/<int:pk>/confirm/',
        ReservationConfirmView.as_view(),
        name='reservation-confirm'
    ),
    path(
        'api/reservations/<int:pk>/cancel/',
        ReservationCancelView.as_view(),
        name='reservation-cancel'
    ),
    path(
        'api/auth/token/',
        DocumentedTokenObtainPairView.as_view(),
        name='authenticate'
    ),
    path(
        'api/auth/token/refresh/',
        DocumentedTokenRefreshView.as_view(),
        name='refresh-token'
    ),
    path(
        'api/auth/logout/',
        LogoutView.as_view(),
        name='logout'
    ),
    path(
        'api/schema/',
        SpectacularAPIView.as_view(),
        name='schema',
    ),
    path(
        'api/docs/',
        SpectacularSwaggerView.as_view(),
        name='swagger-ui',
    )
]
