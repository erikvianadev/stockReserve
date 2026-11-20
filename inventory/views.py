from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.authentication import SessionAuthentication, BasicAuthentication
from rest_framework.permissions import IsAdminUser
from django.shortcuts import get_object_or_404

from inventory.models import Reservation
from inventory.serializers import ReservationSerializer


class ReservationDetailView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, pk):
        reservation = get_object_or_404(Reservation, pk=pk)
        serializer = ReservationSerializer(reservation)

        return Response(serializer.data)