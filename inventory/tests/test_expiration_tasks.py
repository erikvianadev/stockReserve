from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
import pytest
from celery.exceptions import Retry
from django.db import OperationalError, connections
from django.db.models.query import QuerySet
from django.utils import timezone
from kombu.exceptions import OperationalError as PublishError

from config.celery import app
from inventory.models import Product, Reservation, Stock
from inventory.services import ReservationStockError
from inventory.tasks import (
    dispatch_expired_reservations, expire_reservation_task,
    is_transient_database_error,
)


@pytest.fixture
def reservations(db):
    product = Product.objects.create(sku='TASK', name='Task product', price='1')
    Stock.objects.create(product=product, quantity=1000, reserved_quantity=0)

    def create(count=1, status='PENDING', expires_at=None):
        items = Reservation.objects.bulk_create([
            Reservation(product=product, quantity=1, idempotency_key=uuid4().hex,
                        status=status, expires_at=expires_at or timezone.now() - timedelta(seconds=1))
            for i in range(count)
        ])
        if status == 'PENDING':
            stock = Stock.objects.get(product=product)
            stock.reserved_quantity += count
            stock.save()
        return items
    return create


def test_schedule_and_delivery_configuration():
    schedule = app.conf.beat_schedule['expire-due-reservations']
    assert schedule == {'task': dispatch_expired_reservations.name, 'schedule': 300.0}
    for task, soft, hard in [(expire_reservation_task, 30, 60),
                              (dispatch_expired_reservations, 240, 270)]:
        assert task.acks_late
        assert task.max_retries == 1
        assert (task.soft_time_limit, task.time_limit) == (soft, hard)
    assert not app.conf.task_reject_on_worker_lost
    assert app.conf.task_acks_on_failure_or_timeout
    assert app.conf.broker_transport_options['visibility_timeout'] == 600
    assert app.conf.result_backend is None


@pytest.mark.parametrize('count', [0, 1, 100, 250])
def test_cursor_batches(reservations, count):
    items = reservations(count)
    batches = []
    original = QuerySet._fetch_all

    def fetch(query):
        if query.model is Reservation and query._fields == ('pk',) and query._result_cache is None:
            batches.append((query.query.low_mark, query.query.high_mark))
        return original(query)

    with patch.object(QuerySet, '_fetch_all', fetch), patch.object(expire_reservation_task, 'apply_async') as publish:
        result = dispatch_expired_reservations.run()
    assert result['examined'] == result['published'] == count
    assert [call.kwargs for call in publish.call_args_list] == [
        {'args': [item.pk], 'retry': False} for item in items
    ]
    expected_nonempty = (count + 99) // 100
    assert batches == [(0, 100)] * (expected_nonempty + 1)


def test_selection_and_fixed_cutoff(reservations):
    cutoff = timezone.now()
    eligible = reservations(101, expires_at=cutoff)
    reservations(expires_at=cutoff + timedelta(microseconds=1))
    for status in ['EXPIRED', 'CONFIRMED', 'CANCELLED']:
        reservations(status=status, expires_at=cutoff - timedelta(days=1))
    with patch('inventory.tasks.timezone.now', return_value=cutoff) as clock:
        with patch.object(expire_reservation_task, 'apply_async') as publish:
            dispatch_expired_reservations.run()
    clock.assert_called_once_with()
    assert [call.kwargs['args'][0] for call in publish.call_args_list] == [r.pk for r in eligible]


def test_status_changes_do_not_skip_next_page(reservations):
    items = reservations(250)
    seen = []

    def consume(args, **kwargs):
        seen.append(args[0])
        expire_reservation_task.run(args[0])

    with patch.object(expire_reservation_task, 'apply_async', side_effect=consume):
        dispatch_expired_reservations.run()
    assert seen == [r.pk for r in items]
    assert Reservation.objects.filter(status='EXPIRED').count() == 250
    assert Stock.objects.get().reserved_quantity == 0


def test_terminal_change_between_batches(reservations):
    items = reservations(250)
    seen = []

    def publish(args, **kwargs):
        seen.append(args[0])
        if args[0] == items[99].pk:
            Reservation.objects.filter(pk=items[100].pk).update(status='CANCELLED')

    with patch.object(expire_reservation_task, 'apply_async', side_effect=publish):
        result = dispatch_expired_reservations.run()
    assert seen == [item.pk for item in items if item.pk != items[100].pk]
    assert result['published'] == 249


@pytest.mark.django_db(transaction=True)
def test_overlapping_coordinators_publish_safe_duplicates(reservations):
    items = reservations(3)
    barrier = Barrier(2)
    original = QuerySet._fetch_all

    def fetch(query):
        synchronize = (query.model is Reservation and query._fields == ('pk',)
                       and query._result_cache is None
                       and any(getattr(condition, 'lookup_name', None) == 'gt'
                               and condition.rhs == 0 for condition in query.query.where.children))
        result = original(query)
        if synchronize:
            barrier.wait(timeout=5)
        return result

    def scan():
        try:
            return dispatch_expired_reservations.run()
        finally:
            connections.close_all()

    with patch.object(QuerySet, '_fetch_all', fetch), patch.object(expire_reservation_task, 'apply_async') as publish:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [future.result(timeout=15) for future in [pool.submit(scan), pool.submit(scan)]]
    assert all(result['published'] == 3 for result in results)
    ids = [call.kwargs['args'][0] for call in publish.call_args_list]
    assert sorted(ids) == sorted([r.pk for r in items] * 2)
    for pk in ids:
        expire_reservation_task.run(pk)
    assert Stock.objects.get().reserved_quantity == 0


def test_partial_publication_and_next_cycle(reservations, caplog):
    items = reservations(100)
    calls = 0

    def publish(args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 61:
            raise PublishError('broker unavailable')

    with patch.object(expire_reservation_task, 'apply_async', side_effect=publish):
        with pytest.raises(PublishError):
            dispatch_expired_reservations.run()
    assert 'examined=100 published=60 publication_failures=1' in caplog.text
    assert Reservation.objects.filter(status='PENDING').count() == 100
    # Client acceptance did not mean consumption; the next scan republishes all.
    with patch.object(expire_reservation_task, 'apply_async') as publish_mock:
        dispatch_expired_reservations.run()
    assert [c.kwargs['args'][0] for c in publish_mock.call_args_list] == [r.pk for r in items]
    for item in items:
        expire_reservation_task.run(item.pk)
        expire_reservation_task.run(item.pk)
    assert Stock.objects.get().reserved_quantity == 0


@pytest.mark.parametrize('status', ['PENDING', 'EXPIRED', 'CONFIRMED', 'CANCELLED'])
def test_individual_states(reservations, status):
    item = reservations(status=status)[0]
    result = expire_reservation_task.run(item.pk)
    item.refresh_from_db()
    expected = 'EXPIRED' if status == 'PENDING' else status
    assert item.status == result['status'] == expected
    assert Stock.objects.get().reserved_quantity == 0
    assert Stock.objects.get().quantity == 1000
    expire_reservation_task.run(item.pk)
    assert Stock.objects.get().reserved_quantity == 0


def test_early_and_missing(reservations):
    item = reservations(expires_at=timezone.now() + timedelta(days=1))[0]
    assert expire_reservation_task.run(item.pk)['status'] == 'PENDING'
    assert Stock.objects.get().reserved_quantity == 1
    assert expire_reservation_task.run(item.pk + 100)['outcome'] == 'missing'


def test_stock_error_rolls_back(reservations, caplog):
    item = reservations()[0]
    Stock.objects.update(reserved_quantity=0)
    with patch.object(expire_reservation_task, 'retry') as retry:
        with pytest.raises(ReservationStockError):
            expire_reservation_task.run(item.pk)
    retry.assert_not_called()
    item.refresh_from_db()
    assert item.status == 'PENDING'
    assert Stock.objects.get().quantity == 1000
    assert 'expiry_stock_failed' in caplog.text


def database_error(state):
    error = OperationalError('database error')
    driver_error = type('DriverError', (psycopg.OperationalError,), {'sqlstate': state})('driver error')
    error.__cause__ = driver_error
    return error


@pytest.mark.parametrize('state,expected', [
    ('08001', True), ('08003', True), ('08006', True), ('57P01', True),
    ('57P02', True), ('57P03', True), ('40001', True), ('40P01', True),
    ('28P01', False), ('23514', False), ('53300', False), ('57014', False),
])
def test_database_error_classification(state, expected):
    assert is_transient_database_error(database_error(state)) is expected


@pytest.mark.parametrize('probe_fails', [True, False])
def test_uncoded_connection_error(probe_fails):
    fake = SimpleNamespace(in_atomic_block=False)
    with patch('inventory.tasks.connection', fake):
        with patch.object(fake, 'close', create=True) as close:
            with patch.object(fake, 'ensure_connection', create=True,
                              side_effect=OperationalError() if probe_fails else None):
                assert is_transient_database_error(database_error(None)) is probe_fails
        close.assert_called_once()


def test_uncoded_error_inside_atomic_is_not_retried():
    with patch('inventory.tasks.connection', SimpleNamespace(in_atomic_block=True)):
        assert not is_transient_database_error(database_error(None))
    assert not is_transient_database_error(OperationalError('unknown'))


@pytest.mark.parametrize('task', [expire_reservation_task, dispatch_expired_reservations])
@pytest.mark.parametrize('retries', [0, 1])
def test_retry_once(task, retries, caplog):
    error = database_error('08006')
    target = 'inventory.tasks.expire_reservation' if task == expire_reservation_task else 'inventory.tasks.Reservation.objects.filter'
    task.push_request(retries=retries, id='retry-test')
    try:
        with patch(target, side_effect=error), patch.object(task, 'retry', side_effect=Retry()) as retry:
            with pytest.raises(Retry if retries == 0 else OperationalError):
                task.run(*([123] if task == expire_reservation_task else []))
        if retries == 0:
            retry.assert_called_once_with(exc=error, countdown=15, max_retries=1)
        else:
            retry.assert_not_called()
        assert 'failed' in caplog.text
    finally:
        task.pop_request()


def test_permanent_database_error_no_retry():
    with patch('inventory.tasks.expire_reservation', side_effect=database_error('28P01')):
        with patch.object(expire_reservation_task, 'retry') as retry:
            with pytest.raises(OperationalError):
                expire_reservation_task.run(123)
    retry.assert_not_called()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('same_reservation', [True, False])
def test_concurrent_task_calls(reservations, same_reservation):
    items = reservations(1 if same_reservation else 2)
    ids = [items[0].pk, items[-1].pk]
    barrier = Barrier(2)

    def execute(pk):
        try:
            with connections['default'].cursor() as cursor:
                cursor.execute("SET lock_timeout = '5s'")
            barrier.wait(timeout=5)
            return expire_reservation_task.run(pk)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result(timeout=15) for future in [pool.submit(execute, pk) for pk in ids]]
    assert all(result['status'] == 'EXPIRED' for result in results)
    assert Stock.objects.get().reserved_quantity == 0
    assert Stock.objects.get().quantity == 1000
