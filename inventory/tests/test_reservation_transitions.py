from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from time import monotonic, sleep
from unittest.mock import patch

import pytest
from django.db import connections, transaction
from django.db.models.query import QuerySet
from django.utils import timezone

from inventory.models import Product, Reservation, Stock
from inventory.services import (
    ReservationConflictError, ReservationStockError, cancel_reservation,
    confirm_reservation, expire_reservation,
)

pytestmark = pytest.mark.django_db
OPERATIONS = [confirm_reservation, cancel_reservation, expire_reservation]


@pytest.fixture
def reservation():
    product = Product.objects.create(sku='TRANSITION', name='Reserva', price='10')
    Stock.objects.create(product=product, quantity=10, reserved_quantity=5)
    return Reservation.objects.create(
        product=product, quantity=3, idempotency_key='transition',
        expires_at=timezone.now() + timedelta(minutes=15),
    )


def balances(reservation):
    stock = Stock.objects.get(product_id=reservation.product_id)
    return stock.quantity, stock.reserved_quantity, stock.available


def snapshot():
    return list(Reservation.objects.values()), list(Stock.objects.values())


@pytest.mark.parametrize('operation,status,expected', [
    (confirm_reservation, 'CONFIRMED', (7, 2, 5)),
    (cancel_reservation, 'CANCELLED', (10, 2, 8)),
    (expire_reservation, 'EXPIRED', (10, 2, 8)),
])
def test_transition_and_repeat_once(reservation, operation, status, expected):
    now = timezone.now()
    Reservation.objects.filter(pk=reservation.pk).update(
        expires_at=now + timedelta(seconds=-1 if status == 'EXPIRED' else 1),
    )
    with patch('inventory.services.timezone.now', return_value=now):
        result = operation(reservation.pk)
    assert result.status == status
    assert result.updated_at == now
    assert balances(reservation) == expected
    before = snapshot()
    with patch('inventory.services.timezone.now', return_value=now + timedelta(days=1)):
        assert operation(reservation.pk).status == status
    assert snapshot() == before


@pytest.mark.parametrize('operation', OPERATIONS)
@pytest.mark.parametrize('offset', [-1, 0, 1])
@pytest.mark.django_db(transaction=True)
def test_deadline_boundary(reservation, operation, offset):
    now = timezone.now()
    Reservation.objects.filter(pk=reservation.pk).update(
        expires_at=now + timedelta(microseconds=offset),
    )
    before = snapshot()
    with patch('inventory.services.timezone.now', return_value=now):
        if offset <= 0 and operation != expire_reservation:
            with pytest.raises(ReservationConflictError) as error:
                operation(reservation.pk)
            assert error.value.status == 'EXPIRED'
            assert error.value.reservation.pk == reservation.pk
        else:
            result = operation(reservation.pk)

            if offset > 0:
                if operation == expire_reservation:
                    assert result.status == 'PENDING'
                    assert snapshot() == before
                else:
                    expected_status, expected_balances = {
                        confirm_reservation: ('CONFIRMED', (7, 2, 5)),
                        cancel_reservation: ('CANCELLED', (10, 2, 8)),
                    }[operation]

                    assert result.pk == reservation.pk
                    assert result.status == expected_status
                    assert result.updated_at == now

                    reservation.refresh_from_db()
                    assert reservation.status == expected_status
                    assert reservation.updated_at == now
                    assert balances(reservation) == expected_balances
    reservation.refresh_from_db()
    if offset <= 0:
        assert reservation.status == 'EXPIRED'
        assert balances(reservation) == (10, 2, 8)
        before_retry = snapshot()
        if operation != expire_reservation:
            with pytest.raises(ReservationConflictError) as error:
                operation(reservation.pk)
            assert error.value.status == 'EXPIRED'
            assert snapshot() == before_retry


@pytest.mark.parametrize('operation', OPERATIONS)
@pytest.mark.parametrize('status', ['CONFIRMED', 'CANCELLED', 'EXPIRED'])
def test_final_state_contract(reservation, operation, status):
    Reservation.objects.filter(pk=reservation.pk).update(status=status)
    before = snapshot()
    desired = {confirm_reservation: 'CONFIRMED', cancel_reservation: 'CANCELLED',
               expire_reservation: 'EXPIRED'}[operation]
    if status == desired:
        assert operation(reservation.pk).status == status
    else:
        with pytest.raises(ReservationConflictError) as error:
            operation(reservation.pk)
        assert error.value.status == status
    assert snapshot() == before


@pytest.mark.parametrize('operation', OPERATIONS)
def test_missing_reservation(operation):
    with pytest.raises(Reservation.DoesNotExist):
        operation(123456)


@pytest.mark.parametrize('operation', OPERATIONS)
@pytest.mark.parametrize(
    'failure',
    ['missing', 'insufficient', 'reserved_insufficient', 'zero_rows', 'after_update'],
)
@pytest.mark.parametrize('expired', [False, True])
def test_stock_failure_rolls_back_everything(reservation, operation, failure, expired):
    Reservation.objects.filter(pk=reservation.pk).update(
        expires_at=timezone.now() + timedelta(seconds=-1 if expired or operation == expire_reservation else 60),
    )
    if failure == 'missing':
        Stock.objects.all().delete()
    elif failure == 'insufficient':
        Stock.objects.update(quantity=2, reserved_quantity=2)
    elif failure == 'reserved_insufficient':
        Stock.objects.update(quantity=10, reserved_quantity=2)
    before = snapshot()
    original_update = QuerySet.update

    def failing_update(queryset, **kwargs):
        if queryset.model is Stock and failure == 'zero_rows':
            return 0
        result = original_update(queryset, **kwargs)
        if queryset.model is Stock and failure == 'after_update':
            raise RuntimeError('Failure after stock write')
        return result

    expected = RuntimeError if failure == 'after_update' else ReservationStockError
    with patch.object(QuerySet, 'update', failing_update):
        with pytest.raises(expected):
            operation(reservation.pk)
    assert snapshot() == before


@pytest.mark.parametrize('operation', OPERATIONS)
def test_zero_transition_does_not_release_stock(reservation, operation):
    Reservation.objects.filter(pk=reservation.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1),
    )
    before = snapshot()
    def no_transition(queryset, **kwargs):
        if queryset.model is Reservation:
            return 0
        pytest.fail('Stock must not be updated after a failed transition')

    with patch.object(QuerySet, 'update', no_transition):
        with pytest.raises(ReservationStockError):
            operation(reservation.pk)
    assert snapshot() == before


@pytest.mark.parametrize('status', ['CONFIRMED', 'CANCELLED', 'EXPIRED', None])
def test_zero_transition_rereads_final_state_or_missing(reservation, status):
    original_update = QuerySet.update
    before_stock = balances(reservation)

    def transition_changed(queryset, **kwargs):
        if queryset.model is Reservation:
            if status is None:
                queryset.delete()
            else:
                original_update(queryset, status=status)
            return 0
        pytest.fail('Losing a transition must not move stock')

    with patch.object(QuerySet, 'update', transition_changed):
        if status is None:
            with pytest.raises(Reservation.DoesNotExist):
                confirm_reservation(reservation.pk)
        elif status == 'CONFIRMED':
            assert confirm_reservation(reservation.pk).status == status
        else:
            with pytest.raises(ReservationConflictError) as error:
                confirm_reservation(reservation.pk)
            assert error.value.status == status
    assert balances(reservation) == before_stock

def run_client(operation, reservation_id):
    try:
        with connections['default'].cursor() as cursor:
            cursor.execute("SET lock_timeout = '5s'")
            cursor.execute("SET statement_timeout = '10s'")
        try:
            return operation(reservation_id).status
        except ReservationConflictError as error:
            return ('conflict', error.status)
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('left,right,expired', [
    (expire_reservation, expire_reservation, True),
    (confirm_reservation, confirm_reservation, False),
    (cancel_reservation, cancel_reservation, False),
    (confirm_reservation, cancel_reservation, False),
    (confirm_reservation, expire_reservation, True),
    (cancel_reservation, expire_reservation, True),
])
def test_same_reservation_race(reservation, left, right, expired):
    assert connections['default'].vendor == 'postgresql'
    if expired:
        Reservation.objects.filter(pk=reservation.pk).update(
            expires_at=timezone.now() - timedelta(seconds=1),
        )
    barrier = Barrier(2)
    original_get = QuerySet.get

    def synchronized_get(queryset, *args, **kwargs):
        if queryset.model is Reservation and queryset.query.select_for_update:
            barrier.wait(timeout=10)
        return original_get(queryset, *args, **kwargs)

    with patch.object(QuerySet, 'get', synchronized_get):
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(run_client, op, reservation.pk) for op in (left, right)]
            results = [future.result(timeout=20) for future in futures]
    reservation.refresh_from_db()
    status = reservation.status
    assert status in (['EXPIRED'] if expired else ['CONFIRMED', 'CANCELLED'])
    for operation, result in zip((left, right), results):
        desired = {confirm_reservation: 'CONFIRMED', cancel_reservation: 'CANCELLED',
                   expire_reservation: 'EXPIRED'}[operation]
        assert result == (status if desired == status else ('conflict', status))
    assert balances(reservation) == ((7, 2, 5) if status == 'CONFIRMED' else (10, 2, 8))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('left,right', [
    (confirm_reservation, confirm_reservation),
    (cancel_reservation, cancel_reservation),
    (expire_reservation, expire_reservation),
    (confirm_reservation, cancel_reservation),
    (confirm_reservation, expire_reservation),
])
def test_different_reservations_accumulate(reservation, left, right):
    assert connections['default'].vendor == 'postgresql'
    other = Reservation.objects.create(
        product_id=reservation.product_id, quantity=2, idempotency_key='other',
        expires_at=reservation.expires_at,
    )
    for item, operation in ((reservation, left), (other, right)):
        if operation == expire_reservation:
            Reservation.objects.filter(pk=item.pk).update(
                expires_at=timezone.now() - timedelta(seconds=1),
            )
    barrier = Barrier(2)
    original_first = QuerySet.first

    def synchronized_first(queryset):
        if queryset.model is Stock and queryset.query.select_for_update:
            barrier.wait(timeout=10)
        return original_first(queryset)

    with patch.object(QuerySet, 'first', synchronized_first):
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(run_client, op, item.pk)
                       for item, op in ((reservation, left), (other, right))]
            results = [future.result(timeout=20) for future in futures]
    expected_statuses = {confirm_reservation: 'CONFIRMED', cancel_reservation: 'CANCELLED',
                         expire_reservation: 'EXPIRED'}
    assert results == [expected_statuses[left], expected_statuses[right]]
    reservation.refresh_from_db()
    other.refresh_from_db()
    assert [reservation.status, other.status] == results
    removed = (3 if left == confirm_reservation else 0) + (2 if right == confirm_reservation else 0)
    assert balances(reservation) == (10 - removed, 0, 10 - removed)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('operation', [confirm_reservation, cancel_reservation])
@pytest.mark.parametrize('locked_model', [Reservation, Stock])
def test_clock_sampled_after_lock_wait(reservation, operation, locked_model):
    assert connections['default'].vendor == 'postgresql'
    before = reservation.expires_at - timedelta(microseconds=1)
    after = reservation.expires_at
    attempting = Event()
    clock_called = Event()
    worker_pids = []
    original_get, original_first = QuerySet.get, QuerySet.first

    def notify_get(queryset, *args, **kwargs):
        if locked_model is Reservation and queryset.model is Reservation and queryset.query.select_for_update:
            with connections['default'].cursor() as cursor:
                cursor.execute('SELECT pg_backend_pid()')
                worker_pids.append(cursor.fetchone()[0])
            attempting.set()
        return original_get(queryset, *args, **kwargs)

    def notify_first(queryset):
        if locked_model is Stock and queryset.model is Stock and queryset.query.select_for_update:
            with connections['default'].cursor() as cursor:
                cursor.execute('SELECT pg_backend_pid()')
                worker_pids.append(cursor.fetchone()[0])
            attempting.set()
        return original_first(queryset)

    def clock():
        clock_called.set()
        return after if attempting.is_set() else before

    # Hold the relevant row while the worker attempts its SELECT FOR UPDATE.
    # Advance a controlled clock and verify PostgreSQL actually blocks the worker.
    with patch.object(QuerySet, 'get', notify_get), patch.object(QuerySet, 'first', notify_first):
        with patch('inventory.services.timezone.now', side_effect=clock):
            with ThreadPoolExecutor(max_workers=1) as executor:
                with transaction.atomic():
                    locked_model.objects.select_for_update().get(
                        **({'pk': reservation.pk} if locked_model is Reservation
                           else {'product_id': reservation.product_id})
                    )
                    attempting.clear()
                    future = executor.submit(run_client, operation, reservation.pk)
                    assert attempting.wait(timeout=5)
                    deadline = monotonic() + 4
                    while True:
                        with connections['default'].cursor() as cursor:
                            cursor.execute('SELECT cardinality(pg_blocking_pids(%s))', [worker_pids[-1]])
                            blocked = cursor.fetchone()[0] > 0
                        if blocked:
                            break
                        assert monotonic() < deadline, 'Worker never waited on the held PostgreSQL lock'
                        sleep(0.01)
                    assert not clock_called.is_set()
                assert future.result(timeout=20) == ('conflict', 'EXPIRED')
    reservation.refresh_from_db()
    assert reservation.status == 'EXPIRED'
    assert balances(reservation) == (10, 2, 8)

def snapshot_from_separate_connection():
    def read_snapshot():
        try:
            return snapshot()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(read_snapshot).result(timeout=10)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    'operation', [confirm_reservation, cancel_reservation],
)
def test_caught_expiry_conflict_commits_outer_transaction(
    reservation, operation,
):
    assert connections['default'].vendor == 'postgresql'
    Reservation.objects.filter(pk=reservation.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1),
    )

    with transaction.atomic():
        with pytest.raises(ReservationConflictError) as error:
            operation(reservation.pk)

        assert error.value.status == 'EXPIRED'
        assert error.value.reservation.pk == reservation.pk
        assert not transaction.get_rollback()

        reservation.refresh_from_db()
        assert reservation.status == 'EXPIRED'
        assert balances(reservation) == (10, 2, 8)
        expected = snapshot()

    assert connections['default'].get_autocommit()
    assert snapshot_from_separate_connection() == expected


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    'operation', [confirm_reservation, cancel_reservation],
)
def test_uncaught_expiry_conflict_rolls_back_outer_transaction(
    reservation, operation,
):
    assert connections['default'].vendor == 'postgresql'
    Reservation.objects.filter(pk=reservation.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1),
    )
    before = snapshot()

    with pytest.raises(ReservationConflictError) as error:
        with transaction.atomic():
            operation(reservation.pk)

    assert error.value.status == 'EXPIRED'
    assert error.value.reservation.pk == reservation.pk

    reservation.refresh_from_db()
    assert reservation.status == 'PENDING'
    assert balances(reservation) == (10, 5, 5)
    assert snapshot() == before

    assert connections['default'].get_autocommit()
    assert snapshot_from_separate_connection() == before