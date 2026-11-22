from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAdminUser
from django.shortcuts import get_object_or_404

from inventory.models import Reservation, Stock
from inventory.serializers import ReservationSerializer, ReservationCreateSerializer
from inventory.services import create_reservation_with_result, IdempotencyConflictError, InsufficientStockError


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