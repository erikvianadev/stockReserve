from rest_framework import serializers, status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.shortcuts import get_object_or_404
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.tokens import RefreshToken, UntypedToken
from drf_spectacular.utils import (
    extend_schema,
    OpenApiParameter,
    OpenApiResponse,
)

from inventory.models import Reservation, Stock
from inventory.serializers import (
    DetailErrorSerializer,
    RefreshTokenValidationErrorSerializer,
    ReservationCreateSerializer,
    ReservationCreateValidationErrorSerializer,
    ReservationSerializer,
    ReservationTransitionConflictSerializer,
    JWTAuthenticationErrorSerializer,
)
from inventory.openapi_schemas import OpenApiAnyOf
from inventory.services import (
    create_reservation_with_result, IdempotencyConflictError, InsufficientStockError,
    confirm_reservation, ReservationConflictError, ReservationStockError, cancel_reservation
    )


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField(trim_whitespace=False)


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary='Logout and revoke refresh token',
        description=(
            'Revokes the authenticated user’s refresh token. '
            'Repeated logout requests with the same valid, already '
            'revoked refresh token return 204. '
            'Previously issued access tokens remain valid until '
            'expiration, subject to user authentication and permissions.'
        ),
        request=LogoutSerializer,
        responses={
            204: OpenApiResponse(
                description='Refresh token revoked. No response body.'
            ),
            400: OpenApiResponse(
                response=OpenApiAnyOf(
                    component_name='LogoutBadRequest',
                    serializers=[
                        DetailErrorSerializer,
                        RefreshTokenValidationErrorSerializer,
                    ],
                ),
                description='Missing, malformed, expired or invalid refresh token.'
            ),
            401: OpenApiResponse(
                response=JWTAuthenticationErrorSerializer,
                description='Valid access token required.'
            ),
            403: OpenApiResponse(
                response=DetailErrorSerializer,
                description='Refresh token belongs to another user.'
            ),
        },
        tags=['Authentication'],
    )


    def post(self, request):
        serializer = LogoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        refresh_value = serializer.validated_data['refresh']

        try:
            validated_token = UntypedToken(refresh_value)
        except (TokenError, KeyError, TypeError, ValueError, OverflowError):
            return Response(
                {'detail': 'Refresh token is invalid or expired.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if validated_token.get(api_settings.TOKEN_TYPE_CLAIM) != RefreshToken.token_type:
            return Response(
                {'detail': 'Refresh token is invalid or expired.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user_id_claim = api_settings.USER_ID_CLAIM
        token_user_value = validated_token.get(user_id_claim)
        jti = validated_token.get(api_settings.JTI_CLAIM)
        if token_user_value is None or not isinstance(jti, str) or not jti:
            return Response(
                {'detail': 'Refresh token is invalid or expired.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            user_model = get_user_model()
            token_user_id = user_model._meta.get_field(
                api_settings.USER_ID_FIELD
            ).to_python(token_user_value)
        except (DjangoValidationError, TypeError, ValueError, OverflowError):
            return Response(
                {'detail': 'Refresh token is invalid or expired.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if token_user_id != getattr(request.user, api_settings.USER_ID_FIELD):
            return Response(
                {'detail': 'Refresh token does not belong to the authenticated user.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            refresh_token = RefreshToken(refresh_value)
        except TokenError:
            if BlacklistedToken.objects.filter(token__jti=jti).exists():
                return Response(status=status.HTTP_204_NO_CONTENT)
            return Response(
                {'detail': 'Refresh token is invalid or expired.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        refresh_token.blacklist()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ReservationDetailView(APIView):
    permission_classes = [IsAdminUser]

    @extend_schema(
        summary='Retrieve a reservation',
        description=(
            'Returns the details of an existing reservation. '
            'Requires an authenticated administrator.'
        ),
        responses={
            200: OpenApiResponse(
                response=ReservationSerializer,
                description='Reservation details.',
            ),
            401: OpenApiResponse(
                response=JWTAuthenticationErrorSerializer,
                description='Authentication required.'
            ),
            403: OpenApiResponse(
                response=DetailErrorSerializer,
                description='Administrator permission required.'
            ),
            404: OpenApiResponse(
                response=DetailErrorSerializer,
                description='Reservation not found.'
            ),
        },
        tags=['Reservations'],
    )

    def get(self, request, pk):
        reservation = get_object_or_404(Reservation, pk=pk)
        serializer = ReservationSerializer(reservation)

        return Response(serializer.data)

class ReservationCreateView(APIView):
    permission_classes = [IsAdminUser]

    @extend_schema(
            summary='Create a reservation',
            description=(
                'Creates a reservation for available inventory. '
                'Repeated requests with the same idempotency key and payload '
                'return the existing reservation without reserving stock twice. '
            ),
            request=ReservationCreateSerializer,
            parameters=[
                OpenApiParameter(
                    name='Idempotency-Key',
                    type=str,
                    location=OpenApiParameter.HEADER,
                    required=True,
                    description=(
                        'Required non-blank idempotency key, maximum 255 characters. '
                        'Reusing the same key with the same payload returns the existing '
                        'reservation; reusing it with a different payload returns 409.'
                    ),
                ),
            ],
            responses={
                201: OpenApiResponse(
                    response=ReservationSerializer,
                    description='Reservation created.',
                ),
                200: OpenApiResponse(
                    response=ReservationSerializer,
                    description='Existing reservation returned for an idempotent request.',
                ),
                400: OpenApiResponse(
                    response=OpenApiAnyOf(
                        component_name='ReservationCreateBadRequest',
                        serializers=[
                            DetailErrorSerializer,
                            ReservationCreateValidationErrorSerializer,
                        ],
                    ),
                    description='Invalid request or idempotency key.',
                ),
                401: OpenApiResponse(
                    response=JWTAuthenticationErrorSerializer,
                    description='Authentication required.',
                ),
                403: OpenApiResponse(
                    response=DetailErrorSerializer,
                    description='Administrator permission required.',
                ),
                404: OpenApiResponse(
                    response=DetailErrorSerializer,
                    description='Product stock not found.',
                ),
                409: OpenApiResponse(
                    response=DetailErrorSerializer,
                    description='Stock or idempotency conflict.',
                ),
            },
            tags=['Reservations'],
    )

    def post(self, request):
        idempotency_key = request.headers.get('Idempotency-Key')

        if not idempotency_key:
            return Response(
                {'detail': "The Idempotency-Key header is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not idempotency_key.strip():
            return Response(
                {'detail': 'Idempotency-key must be provided'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if len(idempotency_key) > 255:
            return Response(
                {'detail': 'Idempotency-Key must not exceed 255 characters.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        serializer = ReservationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        product_id = serializer.validated_data['product_id']
        quantity = serializer.validated_data['quantity']

        try:
            reservation, created = create_reservation_with_result(
                    product_id, quantity, idempotency_key
                )
        except IdempotencyConflictError:
            return Response(
                {'detail': 'Idempotency key has already been used with a different request payload.'},
                status=status.HTTP_409_CONFLICT
            )
        except InsufficientStockError:
            return Response(
                {'detail': 'Insufficient stock available to complete the reservation.'},
                status=status.HTTP_409_CONFLICT
            )
        except Stock.DoesNotExist:
            return Response(
                {'detail': 'Product stock not found.'},
                status=status.HTTP_404_NOT_FOUND
            )
        output_serializer = ReservationSerializer(reservation)

        response_status = (
            status.HTTP_201_CREATED if created else status.HTTP_200_OK
        )

        return Response(
            output_serializer.data, status=response_status
        )

class ReservationConfirmView(APIView):
    permission_classes = [IsAdminUser]

    @extend_schema(
        summary='Confirm a reservation',
        description=(
            'Confirms a pending reservation, consuming physical and reserved stock. '
            'Confirming an already confirmed reservation is idempotent and returns 200. '
            'Incompatible transitions return 409. '
            'If a pending reservation is expired, the operation returns 409 '
            'and persists its expiration, releasing reserved stock.'
        ),
        request=None,
        responses={
            200: OpenApiResponse(
                response=ReservationSerializer,
                description='Reservation confirmed.',
            ),
            401: OpenApiResponse(
                response=JWTAuthenticationErrorSerializer,
                description='Authentication required.',
            ),
            403: OpenApiResponse(
                response=DetailErrorSerializer,
                description='Administrator permission required.',
            ),
            404: OpenApiResponse(
                response=DetailErrorSerializer,
                description='Reservation not found.',
            ),
            409: OpenApiResponse(
                response=ReservationTransitionConflictSerializer,
                description='Reservation state conflict.'
            ),
            500: OpenApiResponse(
                response=DetailErrorSerializer,
                description='Internal stock inconsistency.',
            ),
        },
        tags=['Reservations'],
    )

    def post(self, request, pk):

        try:
            reservation = confirm_reservation(pk)
        except Reservation.DoesNotExist:
            return Response(
                {'detail': 'Reservation not found.'},
                status=status.HTTP_404_NOT_FOUND
            )
        except ReservationConflictError as exc:
            return Response(
                {
                    'detail': 'Reservation cannot be confirmed.',
                    'current_status': exc.status
                 },
                 status=status.HTTP_409_CONFLICT
            )
        except ReservationStockError:
            return Response(
                {'detail': 'Unable to complete the reservation operation.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        output_serializer = ReservationSerializer(reservation)

        return Response(
            output_serializer.data,
            status=status.HTTP_200_OK
        )
    
class ReservationCancelView(APIView):
    permission_classes = [IsAdminUser]

    @extend_schema(
        summary='Cancel a reservation',
        description=(
            'Cancels a pending reservation, releasing reserved stock '
            'without changing physical inventory. '
            'Cancelling an already cancelled reservation is idempotent '
            'and returns 200 without additional stock changes. '
            'Incompatible transitions return 409. '
            'If a pending reservation is expired, the operation returns '
            '409 and persists its expiration, releasing reserved stock.'
        ),
        request=None,
        responses={
            200: OpenApiResponse(
                response=ReservationSerializer,
                description='Reservation cancelled.',
            ),
            401: OpenApiResponse(
                response=JWTAuthenticationErrorSerializer,
                description='Authentication required.',
            ),
            403: OpenApiResponse(
                response=DetailErrorSerializer,
                description='Administrator permission required.',
            ),
            404: OpenApiResponse(
                response=DetailErrorSerializer,
                description='Reservation not found.',
            ),
            409: OpenApiResponse(
                response=ReservationTransitionConflictSerializer,
                description='Reservation state conflict.'
            ),
            500: OpenApiResponse(
                response=DetailErrorSerializer,
                description='Internal stock inconsistency.',
            ),
        },
        tags=['Reservations'],
    )

    def post(self, request, pk):

        try:
            reservation = cancel_reservation(pk)
        except Reservation.DoesNotExist:
            return Response(
                {'detail': 'Reservation not found.'},
                status=status.HTTP_404_NOT_FOUND
            )
        except ReservationConflictError as exc:
            return Response(
                {
                    'detail': 'Reservation cannot be cancelled.',
                    'current_status': exc.status
                 },
                 status=status.HTTP_409_CONFLICT
            )
        except ReservationStockError:
            return Response(
                {'detail': 'Unable to complete the reservation operation.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        output_serializer = ReservationSerializer(reservation)

        return Response(
            output_serializer.data,
            status=status.HTTP_200_OK
        )