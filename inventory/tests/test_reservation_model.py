from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models.deletion import ProtectedError
from django.utils import timezone

from inventory.models import Product, Reservation, Stock


pytestmark = pytest.mark.django_db


@pytest.fixture
def product():
    return Product.objects.create(
        sku='RES-001', name='Produto reserva', price=Decimal('99.90')
    )


@pytest.fixture
def reservation_data(product):
    return {
        'idempotency_key': 'reservation-001',
        'product': product,
        'quantity': 1,
        'expires_at': timezone.now() + timedelta(minutes=15),
    }


def test_reservation_persists_fields_and_defaults(reservation_data, product):
    reservation = Reservation.objects.create(**reservation_data)
    persisted = Reservation.objects.get(pk=reservation.pk)

    assert persisted.pk is not None
    assert isinstance(persisted.pk, int)
    assert persisted.idempotency_key == reservation_data['idempotency_key']
    assert persisted.product == product
    assert persisted.quantity == 1
    assert persisted.status == Reservation.Status.PENDING
    assert persisted.expires_at == reservation_data['expires_at']
    assert timezone.is_aware(persisted.expires_at)
    assert timezone.is_aware(persisted.created_at)
    assert timezone.is_aware(persisted.updated_at)
    assert list(product.reservations.all()) == [persisted]
    persisted.full_clean()


@pytest.mark.parametrize('status', Reservation.Status.values)
def test_reservation_accepts_all_statuses(reservation_data, status):
    reservation = Reservation.objects.create(**reservation_data, status=status)
    reservation.refresh_from_db()

    assert reservation.status == status
    reservation.full_clean()


@pytest.mark.parametrize(
    'field, value',
    [
        ('quantity', 0),
        ('quantity', -1),
        ('quantity', None),
        ('status', 'INVALID'),
        ('status', ''),
        ('status', None),
        ('idempotency_key', ''),
        ('idempotency_key', '   '),
        ('idempotency_key', None),
        ('product', None),
        ('expires_at', None),
    ],
)
@pytest.mark.parametrize('operation', ['create', 'update'])
def test_reservation_database_rejects_invalid_values(
    reservation_data, field, value, operation
):
    if operation == 'update':
        reservation = Reservation.objects.create(**reservation_data)

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            if operation == 'create':
                Reservation.objects.create(**{**reservation_data, field: value})
            else:
                Reservation.objects.filter(pk=reservation.pk).update(**{field: value})

    if operation == 'create':
        assert not Reservation.objects.exists()
    else:
        reservation.refresh_from_db()
        expected = reservation_data.get(field, Reservation.Status.PENDING)
        assert getattr(reservation, field) == expected


@pytest.mark.parametrize(
    'field, value',
    [
        ('quantity', 0),
        ('quantity', -1),
        ('quantity', None),
        ('status', 'INVALID'),
        ('status', ''),
        ('idempotency_key', ''),
        ('idempotency_key', '   '),
        ('idempotency_key', None),
        ('idempotency_key', 'x' * 256),
        ('product', None),
        ('expires_at', None),
    ],
)
def test_reservation_full_clean_rejects_invalid_values(reservation_data, field, value):
    reservation = Reservation(**{**reservation_data, field: value})

    with pytest.raises(ValidationError):
        reservation.full_clean()


@pytest.mark.parametrize('status', Reservation.Status.values)
@pytest.mark.parametrize('different_product', [False, True])
def test_reservation_key_is_globally_unique(reservation_data, status, different_product):
    original = Reservation.objects.create(**reservation_data, status=status)
    duplicate_data = dict(reservation_data)
    if different_product:
        duplicate_data['product'] = Product.objects.create(
            sku='RES-002', name='Outro produto', price=Decimal('49.90')
        )

    with pytest.raises(ValidationError) as exc_info:
        Reservation(**duplicate_data).full_clean()
    assert 'idempotency_key' in exc_info.value.message_dict

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Reservation.objects.create(**duplicate_data)

    assert Reservation.objects.count() == 1
    original.refresh_from_db()
    assert original.status == status


def test_reservation_rejects_duplicate_key_on_update(reservation_data):
    original = Reservation.objects.create(**reservation_data)
    other = Reservation.objects.create(
        **{**reservation_data, 'idempotency_key': 'reservation-002'}
    )

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Reservation.objects.filter(pk=other.pk).update(
                idempotency_key=original.idempotency_key
            )

    other.refresh_from_db()
    assert other.idempotency_key == 'reservation-002'


def test_reservation_key_preserves_text_and_case(reservation_data):
    keys = ['Operation-001', 'operation-001', ' operation-001 ', 'x' * 255]
    for key in keys:
        Reservation.objects.create(**{**reservation_data, 'idempotency_key': key})

    assert set(Reservation.objects.values_list('idempotency_key', flat=True)) == set(keys)


def test_reservation_requires_existing_product(reservation_data, product):
    missing_product_id = product.pk
    product.delete()
    data = {key: value for key, value in reservation_data.items() if key != 'product'}

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Reservation.objects.create(**data, product_id=missing_product_id)
            # PostgreSQL checks Django's deferred FK at transaction end by default.
            connection.check_constraints()

    assert not Reservation.objects.exists()


@pytest.mark.parametrize('status', Reservation.Status.values)
@pytest.mark.parametrize('delete_via_queryset', [False, True])
def test_reservation_protects_product_and_stock(
    reservation_data, product, status, delete_via_queryset
):
    stock = Stock.objects.create(product=product, quantity=10, reserved_quantity=2)
    reservation = Reservation.objects.create(**reservation_data, status=status)
    products_before = list(Product.objects.values())
    stocks_before = list(Stock.objects.values())
    reservations_before = list(Reservation.objects.values())

    with pytest.raises(ProtectedError) as exc_info:
        if delete_via_queryset:
            Product.objects.filter(pk=product.pk).delete()
        else:
            product.delete()

    assert reservation in exc_info.value.protected_objects
    assert list(Product.objects.values()) == products_before
    assert list(Stock.objects.values()) == stocks_before
    assert list(Reservation.objects.values()) == reservations_before
    stock.refresh_from_db()


def test_reservation_timestamps_follow_save(reservation_data):
    initial_time = timezone.now()
    with patch('django.utils.timezone.now', return_value=initial_time):
        reservation = Reservation.objects.create(**reservation_data)

    assert reservation.created_at == initial_time
    assert reservation.updated_at == initial_time
    later_time = initial_time + timedelta(seconds=1)

    with patch('django.utils.timezone.now', return_value=later_time):
        reservation.quantity = 2
        reservation.save()

    reservation.refresh_from_db()
    assert reservation.created_at == initial_time
    assert reservation.updated_at == later_time
    assert reservation.quantity == 2


def test_reservation_preserves_explicit_past_expiration(reservation_data):
    past_time = timezone.now() - timedelta(minutes=1)
    reservation = Reservation.objects.create(
        **{**reservation_data, 'expires_at': past_time}
    )
    reservation.refresh_from_db()

    assert reservation.expires_at == past_time
    assert reservation.status == Reservation.Status.PENDING
    reservation.full_clean()


def test_reservation_does_not_modify_stock(reservation_data, product):
    Stock.objects.create(product=product, quantity=10, reserved_quantity=2)
    stocks_before = list(Stock.objects.values())

    Reservation.objects.create(**reservation_data)

    assert list(Stock.objects.values()) == stocks_before


def test_reservation_requires_expiration_without_default(reservation_data):
    reservation_data.pop('expires_at')

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Reservation.objects.create(**reservation_data)

    assert not Reservation.objects.exists()
