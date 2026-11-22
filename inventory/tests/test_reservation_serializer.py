from inventory.serializers import ReservationCreateSerializer
import pytest

def test_reservation_create_serializer_accepts_valid_data():
    payload = {
        'product_id': 3,
        'quantity': 10
    }

    serializer = ReservationCreateSerializer(data=payload)

    assert serializer.is_valid() is True
    assert serializer.validated_data == payload

def test_reservation_create_serializer_rejects_zero_quantity():
    payload = {
        'product_id': 3,
        'quantity': 0
    }

    serializer = ReservationCreateSerializer(data=payload)

    assert serializer.is_valid() is False
    assert serializer.errors['quantity'][0].code == 'min_value'

@pytest.mark.parametrize(
    "payload, field, expected_code",
    [
        ({"product_id": 3}, 'quantity', 'required'),
        ({"quantity": 2}, 'product_id', 'required'),
        ({"product_id": 0, 'quantity': 2}, 'product_id', 'min_value'),
    ]
)
def test_reservation_create_serializer_rejects_invalid_data(
    payload, field, expected_code
):
    serializer = ReservationCreateSerializer(data=payload)

    assert serializer.is_valid() is False
    assert serializer.errors[field][0].code == expected_code