from rest_framework.views import APIView
from rest_framework.response import Response
from django.shortcuts import get_object_or_404

from inventory.models import Reservation
from inventory.serializers import ReservationSerializer


class ReservationDetailView(APIView):

    def get(self, request, pk):
        reservation = get_object_or_404(Reservation, pk=pk)
        serializer = ReservationSerializer(reservation)

        return Response(serializer.data)