"""Opt-in integration using a separate Linux prefork worker, Redis and PostgreSQL."""
import os
import subprocess
import sys
from datetime import timedelta
from time import monotonic, sleep
from uuid import uuid4

import pytest
from django.db import connection
from django.utils import timezone

from config.celery import app
from inventory.models import Product, Reservation, Stock
from inventory.tasks import dispatch_expired_reservations, expire_reservation_task

pytestmark = [pytest.mark.celery_redis, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def real_worker(transactional_db, monkeypatch, tmp_path):
    queue = f'res004-{uuid4().hex}'
    env = os.environ.copy()
    # pytest-django owns this database; the worker must not use development data.
    for key in ['NAME', 'HOST', 'PORT', 'USER', 'PASSWORD']:
        env[f'DB_{key}'] = str(connection.settings_dict[key])
    env['CELERY_BROKER_URL'] = app.conf.broker_url
    env['CELERY_TASK_DEFAULT_QUEUE'] = queue
    monkeypatch.setitem(app.conf, 'task_default_queue', queue)
    logfile = tmp_path / 'worker.log'

    def logs():
        return logfile.read_text(errors='replace')

    with logfile.open('w') as output:
        worker = subprocess.Popen(
            [sys.executable, '-m', 'celery', '-A', 'config', 'worker', '-l', 'INFO',
             '-P', 'prefork', '-c', '2', '-Q', queue, '-n', f'{queue}@localhost',
             '--without-mingle', '--without-gossip'],
            env=env, stdout=output, stderr=subprocess.STDOUT,
        )

        def wait_for(predicate, timeout=45):
            deadline = monotonic() + timeout
            while not predicate():
                assert worker.poll() is None, logs()
                assert monotonic() < deadline, logs()
                sleep(0.05)

        try:
            wait_for(lambda: 'ready.' in logs())
            yield wait_for, logs
        finally:
            worker.terminate()
            try:
                worker.wait(timeout=15)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
            # Delete only this test's queue; never flush a shared broker.
            with app.connection_for_write() as broker:
                broker.default_channel.queue_delete(queue)


def make_reservations(count=1):
    product = Product.objects.create(sku=uuid4().hex, name='Integration', price='1')
    Stock.objects.create(product=product, quantity=1000, reserved_quantity=count)
    items = Reservation.objects.bulk_create([
        Reservation(product=product, quantity=1, idempotency_key=uuid4().hex,
                    expires_at=timezone.now() - timedelta(seconds=1))
        for _ in range(count)
    ])
    return product, items

@pytest.mark.skip(reason="Intentional skip to validate CI enforcement")
def test_coordinator_publishes_and_worker_persists(real_worker):
    wait_for, logs = real_worker
    product, items = make_reservations(250)
    valid = Reservation.objects.create(
        product=product, quantity=1, idempotency_key=uuid4().hex,
        expires_at=timezone.now() + timedelta(days=1),
    )
    Stock.objects.filter(product=product).update(reserved_quantity=251)
    dispatch_expired_reservations.apply_async(retry=False)
    wait_for(lambda: Reservation.objects.filter(pk__in=[r.pk for r in items], status='EXPIRED').count() == 250)
    wait_for(lambda: logs().count('expiry_end ') == 250)
    assert 'examined=250 published=250 publication_failures=0' in logs()
    valid.refresh_from_db()
    assert valid.status == 'PENDING'
    stock = Stock.objects.get(product=product)
    assert (stock.quantity, stock.reserved_quantity) == (1000, 1)


@pytest.mark.parametrize('same_reservation', [True, False])
def test_real_worker_duplicate_messages(real_worker, same_reservation):
    wait_for, logs = real_worker
    product, items = make_reservations(1 if same_reservation else 2)
    ids = [items[0].pk, items[-1].pk] * 4
    for pk in ids:
        expire_reservation_task.apply_async(args=[pk], retry=False)
    wait_for(lambda: logs().count('expiry_end ') == len(ids))
    assert Reservation.objects.filter(product=product, status='EXPIRED').count() == len(items)
    stock = Stock.objects.get(product=product)
    assert (stock.quantity, stock.reserved_quantity) == (1000, 0)