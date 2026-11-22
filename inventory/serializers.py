from rest_framework import serializers
from inventory.models import Reservation

class ReservationSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(read_only=True)
    product_id = serializers.IntegerField(read_only=True)
    quantity = serializers.IntegerField(read_only=True)
    status = serializers.ChoiceField(choices=Reservation.Status.choices, read_only=True)
    expires_at = serializers.DateTimeField(read_only=True)

    class Meta:
        model = Reservation
        fields = ['id', 'product_id', 'quantity', 'status', 'expires_at']

class ReservationCreateSerializer(serializers.Serializer):
    product_id = serializers.IntegerField(
        min_value=1
    )
    quantity = serializers.IntegerField(
        min_value=1
    )
