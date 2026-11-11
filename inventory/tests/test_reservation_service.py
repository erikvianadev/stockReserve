from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

import pytest
from django.db import IntegrityError, connections, transaction
from django.db.models.query import QuerySet
from django.db.models.signals import post_save
from django.utils import timezone

from inventory.models import Product, Reservation, Stock
from inventory.services import (
    IdempotencyConflictError, InsufficientStockError, create_reservation,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def stock():
    product = Product.objects.create(sku='RES-SERVICE', name='Reserva', price=Decimal('10'))
    return Stock.objects.create(product=product, quantity=10, reserved_quantity=4)


def snapshot():
    return list(Stock.objects.order_by('pk').values()), list(Reservation.objects.order_by('pk').values())


@pytest.mark.parametrize('quantity', [1, 6])
def test_create_reservation_state_and_timestamps(stock, quantity):
    now = timezone.now() + timedelta(seconds=1)
    with patch('inventory.services.timezone.now', return_value=now):
        result = create_reservation(stock.product_id, quantity, 'key')
    stock.refresh_from_db()
    result.refresh_from_db()
    assert result.product_id == stock.product_id
    assert result.quantity == quantity
    assert result.idempotency_key == 'key'
    assert result.status == Reservation.Status.PENDING
    assert result.expires_at == now + timedelta(minutes=15)
    assert result.created_at == result.updated_at == stock.updated_at == now
    assert timezone.is_aware(result.expires_at)
    assert stock.quantity == 10
    assert stock.reserved_quantity == 4 + quantity
    assert stock.available == 6 - quantity


def test_configurable_ttl(stock, settings):
    settings.RESERVATION_TTL_SECONDS = 60
    now = timezone.now()
    with patch('inventory.services.timezone.now', return_value=now):
        result = create_reservation(stock.product_id, 1, 'key')
    assert result.expires_at == now + timedelta(seconds=60)


@pytest.mark.parametrize('field,value,error', [
    *[('quantity', value, TypeError) for value in (True, False, None, '1', 1.5, Decimal('1'))],
    ('quantity', 0, ValueError), ('quantity', -1, ValueError),
    *[('idempotency_key', value, TypeError) for value in (None, True, 123)],
    *[('idempotency_key', value, ValueError) for value in ('', '   ', '\t\n', 'x' * 256)],
    *[('product_id', value, TypeError) for value in (True, None, '1', 1.5)],
    ('product_id', 0, ValueError), ('product_id', -1, ValueError),
])
def test_invalid_inputs_preserve_state(stock, field, value, error):
    data = dict(product_id=stock.product_id, quantity=1, idempotency_key='key')
    before = snapshot()
    with pytest.raises(error):
        create_reservation(**{**data, field: value})
    assert snapshot() == before


@pytest.mark.parametrize('ttl', [0, -1, True, '60', None])
def test_invalid_ttl_preserves_state(stock, settings, ttl):
    settings.RESERVATION_TTL_SECONDS = ttl
    before = snapshot()
    with pytest.raises(ValueError):
        create_reservation(stock.product_id, 1, 'key')
    assert snapshot() == before


@pytest.mark.parametrize('key', [' padded ', 'Key', 'key', 'x' * 255])
def test_preserves_key_verbatim(stock, key):
    assert create_reservation(stock.product_id, 1, key).idempotency_key == key


def test_case_and_spaces_are_distinct_keys(stock):
    for key in ['Key', 'key', ' key ']:
        create_reservation(stock.product_id, 1, key)
    assert Reservation.objects.count() == 3
    stock.refresh_from_db()
    assert stock.reserved_quantity == 7


@pytest.mark.parametrize('missing_product', [False, True])
def test_missing_stock_rolls_back_reservation(stock, missing_product):
    product_id = stock.product_id
    stock.delete()
    if missing_product:
        Product.objects.filter(pk=product_id).delete()
    before = snapshot()
    with pytest.raises(Stock.DoesNotExist):
        create_reservation(product_id, 1, 'key')
    assert snapshot() == before


def test_insufficient_stock_rolls_back_and_key_can_be_retried(stock):
    before = snapshot()
    with pytest.raises(InsufficientStockError):
        create_reservation(stock.product_id, 7, 'key')
    assert snapshot() == before
    Stock.objects.filter(pk=stock.pk).update(quantity=11)
    assert create_reservation(stock.product_id, 7, 'key').quantity == 7


@pytest.mark.parametrize('status', Reservation.Status.values)
@pytest.mark.parametrize('expired', [False, True])
def test_retry_returns_original_without_mutations(stock, status, expired):
    original = create_reservation(stock.product_id, 6, 'key')
    expiration = timezone.now() + timedelta(minutes=-1 if expired else 10)
    Reservation.objects.filter(pk=original.pk).update(status=status, expires_at=expiration)
    before = snapshot()
    with patch('inventory.services.timezone.now', return_value=timezone.now() + timedelta(days=1)):
        result = create_reservation(stock.product_id, 6, 'key')
    assert result.pk == original.pk
    assert result.expires_at == expiration
    assert result.status == status
    assert snapshot() == before


@pytest.mark.parametrize('different_product', [False, True])
def test_conflicting_payload_preserves_state(stock, different_product):
    create_reservation(stock.product_id, 2, 'key')
    other = Product.objects.create(sku='OTHER', name='Outro', price=Decimal('1'))
    before = snapshot()
    with pytest.raises(IdempotencyConflictError):
        create_reservation(other.pk if different_product else stock.product_id,
                           2 if different_product else 3, 'key')
    assert snapshot() == before


def test_failure_after_stock_update_rolls_back_everything(stock):
    before = snapshot()
    original_update = QuerySet.update

    def update_then_fail(queryset, **kwargs):
        result = original_update(queryset, **kwargs)
        if queryset.model is Stock:
            raise RuntimeError('Failure after stock update')
        return result

    with patch.object(QuerySet, 'update', update_then_fail):
        with pytest.raises(RuntimeError):
            create_reservation(stock.product_id, 1, 'key')
    assert snapshot() == before


def test_unrelated_integrity_error_propagates_and_connection_recovers(stock):
    def fail(sender, instance, **kwargs):
        Stock.objects.filter(pk=stock.pk).update(reserved_quantity=11)

    post_save.connect(fail, sender=Reservation)
    before = snapshot()
    try:
        with transaction.atomic():
            with pytest.raises(IntegrityError):
                create_reservation(stock.product_id, 1, 'key')
            assert snapshot() == before
    finally:
        post_save.disconnect(fail, sender=Reservation)


def run_client(product_id, quantity, key):
    try:
        # Limits also bound failures during lock contention, before teardown.
        with connections['default'].cursor() as cursor:
            cursor.execute("SET lock_timeout = '5s'")
            cursor.execute("SET statement_timeout = '10s'")
        return create_reservation(product_id, quantity, key)
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('scenario', ['different_keys', 'same_key', 'conflict_quantity', 'conflict_product'])
def test_concurrent_reservations(stock, scenario):
    assert connections['default'].vendor == 'postgresql'
    barrier = Barrier(2)
    original_create = QuerySet.create

    def synchronized_create(queryset, **kwargs):
        if queryset.model is Reservation:
            # Both clients have missed the initial lookup before either INSERT.
            barrier.wait(timeout=10)
        return original_create(queryset, **kwargs)

    other = Product.objects.create(sku='CONCURRENT', name='Outro', price=Decimal('1'))
    other_stock = Stock.objects.create(product=other, quantity=6)
    requests = [(stock.product_id, 6, 'key')]
    requests.append((other.pk if scenario == 'conflict_product' else stock.product_id,
                     5 if scenario == 'conflict_quantity' else 6,
                     'other-key' if scenario == 'different_keys' else 'key'))
    results, errors = [], []
    with patch.object(QuerySet, 'create', synchronized_create):
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(run_client, *request) for request in requests]
            for future in futures:
                try:
                    results.append(future.result(timeout=20))
                except (InsufficientStockError, IdempotencyConflictError) as error:
                    errors.append(error)

    if scenario == 'same_key':
        assert not errors
        assert len(results) == 2
        assert results[0].pk == results[1].pk
        assert results[0].expires_at == results[1].expires_at
    else:
        assert len(results) == len(errors) == 1
        expected_error = InsufficientStockError if scenario == 'different_keys' else IdempotencyConflictError
        assert isinstance(errors[0], expected_error)
    assert Reservation.objects.count() == 1
    stock.refresh_from_db()
    other_stock.refresh_from_db()
    winner = results[0]
    assert stock.quantity == 10
    assert stock.reserved_quantity == 4 + (winner.quantity if winner.product_id == stock.product_id else 0)
    assert other_stock.reserved_quantity == (winner.quantity if winner.product_id == other.pk else 0)
