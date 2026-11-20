from datetime import timedelta

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.test import APIClient
from django.contrib.auth import get_user_model
from inventory.models import Product, Reservation
from decimal import Decimal
import pytest

@pytest.mark.django_db
def test_get_nonexistent_reservation_returns_404():
    client = APIClient()
    User = get_user_model()
    admin_user = User.objects.create_user(
        username='admin_test',
        is_staff=True
    )

    client.force_authenticate(user=admin_user)

    response = client.get('/api/reservations/9999/')
    assert response.status_code == 404

@pytest.mark.django_db
def test_get_existing_reservation_returns_200():
    client = APIClient()
    User = get_user_model()

    admin_user = User.objects.create_user(
        username='admin_test',
        is_staff=True
    )

    client.force_authenticate(user=admin_user)

    product = Product.objects.create(
        sku='TEST-001',
        name='Produto teste',
        price=Decimal('10.00'),
    )

    expires_at = timezone.now() + timedelta(minutes=15)

    reservation_data = {
        'idempotency_key': 'test-001',
        'product': product,
        'quantity': 5,
        'status': Reservation.Status.PENDING,
        'expires_at': expires_at
    }

    reservation = Reservation.objects.create(**reservation_data)

    reservation_before = Reservation.objects.get(pk=reservation.pk)

    response = client.get(f'/api/reservations/{reservation.pk}/')
    reservation_after = Reservation.objects.get(pk=reservation.pk)

    expected_fields = {
        'id',
        'product_id',
        'quantity',
        'status',
        'expires_at'
    }

    assert response.status_code == 200
    assert set(response.data.keys()) == expected_fields
    assert 'idempotency_key' not in response.data
    assert response.data['id'] == reservation.pk
    assert response.data['product_id'] == product.pk
    assert response.data['quantity'] == reservation_before.quantity
    assert response.data['status'] == reservation_before.status
    assert parse_datetime(response.data['expires_at']) == reservation_before.expires_at

    assert reservation_after.product_id == reservation_before.product_id
    assert reservation_after.quantity == reservation_before.quantity
    assert reservation_after.status == reservation_before.status
    assert reservation_after.expires_at == reservation_before.expires_at

@pytest.mark.django_db
def test_anonymous_user_cannot_get_reservation():
    client = APIClient()

    product = Product.objects.create(
        sku='TEST-003',
        name='Produto teste',
        price=Decimal('50.00'),
    )

    expires_at = timezone.now() + timedelta(minutes=15)

    reservation_data = {
        'idempotency_key': 'test-003',
        'product': product,
        'quantity': 7,
        'status': Reservation.Status.PENDING,
        'expires_at': expires_at
    }

    reservation = Reservation.objects.create(**reservation_data)

    response = client.get(f'/api/reservations/{reservation.pk}/')

    assert response.status_code == 403

@pytest.mark.django_db
def test_regular_user_cannot_get_reservation():
    client = APIClient()
    User = get_user_model()

    regular_user = User.objects.create_user(
        username='regular_user_test',
        is_staff=False
    )

    client.force_authenticate(user=regular_user)

    product = Product.objects.create(
        sku='TEST-004',
        name='Produto teste',
        price=Decimal('30.00'),
    )

    expires_at = timezone.now() + timedelta(minutes=15)

    reservation_data = {
        'idempotency_key': 'test-004',
        'product': product,
        'quantity': 7,
        'status': Reservation.Status.PENDING,
        'expires_at': expires_at
    }

    reservation = Reservation.objects.create(**reservation_data)

    response = client.get(f'/api/reservations/{reservation.pk}/')

    assert response.status_code == 403