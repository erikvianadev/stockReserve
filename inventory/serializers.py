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

# Serializer para documentação
class DetailErrorSerializer(serializers.Serializer):
    detail = serializers.CharField()

class DetailCodeErrorSerializer(serializers.Serializer):
    detail = serializers.CharField()
    code = serializers.CharField(required=False)

class ReservationCreateValidationErrorSerializer(serializers.Serializer):
    product_id = serializers.ListField(
        child=serializers.CharField(),
        required=False,
    )
    quantity = serializers.ListField(
        child=serializers.CharField(),
        required=False,
    )

class RefreshTokenValidationErrorSerializer(serializers.Serializer):
    refresh = serializers.ListField(
        child=serializers.CharField(),
        required=False,
    )

class TokenObtainValidationErrorSerializer(serializers.Serializer):
    username = serializers.ListField(
        child=serializers.CharField(),
        required=False,
    )
    password = serializers.ListField(
        child=serializers.CharField(),
        required=False,
    )

class ReservationTransitionConflictSerializer(serializers.Serializer):
    detail = serializers.CharField()
    current_status = serializers.ChoiceField(
        choices=Reservation.Status.choices
    )

class TokenValidationMessageSerializer(serializers.Serializer):
    token_class = serializers.CharField()
    token_type = serializers.CharField()
    message = serializers.CharField()

class JWTAuthenticationErrorSerializer(serializers.Serializer):
    detail = serializers.CharField()
    code = serializers.CharField(required=False)
    messages = TokenValidationMessageSerializer(
        many=True,
        required=False
    )
