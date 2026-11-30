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

from inventory.models import Reservation, Stock
from inventory.serializers import ReservationSerializer, ReservationCreateSerializer
from inventory.services import (
    create_reservation_with_result, IdempotencyConflictError, InsufficientStockError,
    confirm_reservation, ReservationConflictError, ReservationStockError, cancel_reservation
    )


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField(trim_whitespace=False)


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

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

    def get(self, request, pk):
        reservation = get_object_or_404(Reservation, pk=pk)
        serializer = ReservationSerializer(reservation)

        return Response(serializer.data)

class ReservationCreateView(APIView):
    permission_classes = [IsAdminUser]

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