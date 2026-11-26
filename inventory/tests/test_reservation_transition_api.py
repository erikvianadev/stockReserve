from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import close_old_connections, connections

import pytest

from inventory.models import Reservation, Stock, Product
from rest_framework.test import APIClient
from django.contrib.auth import get_user_model
from decimal import Decimal
from django.utils import timezone
from datetime import timedelta
from django.urls import reverse

@pytest.mark.django_db
def test_confirm_reservation_twice_is_idempotent():
    client = APIClient()
    User = get_user_model()
    admin_user = User.objects.create_user(
        username='admin_test',
        is_staff=True
    )

    client.force_authenticate(user=admin_user)

    product_data = {
        'sku': 'PROD-001',
        'name': 'Geladeira',
        'price': Decimal('4500')
    }

    product = Product.objects.create(**product_data)

    stock_data = {
        'product': product,
        'quantity': 10,
        'reserved_quantity': 5
    }

    stock = Stock.objects.create(**stock_data)

    expires_at = timezone.now() + timedelta(minutes=15)

    reservation_data_01 = {
        'product': product,
        'quantity': 3,
        'idempotency_key': 'KEY-001',
        'status': Reservation.Status.PENDING,
        'expires_at' : expires_at
    }

    reservation_data_02 = {
        'product': product,
        'quantity': 2,
        'idempotency_key': 'KEY-002',
        'status': Reservation.Status.PENDING,
        'expires_at' : expires_at
    }

    reservation_01 = Reservation.objects.create(**reservation_data_01)
    reservation_02 = Reservation.objects.create(**reservation_data_02)

    assert reservation_01.status == Reservation.Status.PENDING
    assert reservation_02.status == Reservation.Status.PENDING

    url = reverse('reservation-confirm', kwargs={'pk': reservation_01.pk})

    response_01 = client.post(url)

    assert response_01.status_code == 200

    reservation_01.refresh_from_db()
    reservation_02.refresh_from_db()
    stock.refresh_from_db()

    assert reservation_01.status == Reservation.Status.CONFIRMED
    assert response_01.data['status'] == Reservation.Status.CONFIRMED
    assert reservation_02.status == Reservation.Status.PENDING
    assert stock.quantity == 7
    assert stock.reserved_quantity == 2
    assert stock.available == 5

    stock_snapshot = {
        'quantity': stock.quantity,
        'reserved_quantity': stock.reserved_quantity,
        'available': stock.available
    }

    response_02 = client.post(url)

    assert response_02.status_code == 200

    reservation_01.refresh_from_db()
    reservation_02.refresh_from_db()
    stock.refresh_from_db()

    assert reservation_01.status == Reservation.Status.CONFIRMED
    assert response_02.data['status'] == Reservation.Status.CONFIRMED
    assert reservation_02.status == Reservation.Status.PENDING
    assert stock.quantity == stock_snapshot['quantity']
    assert stock.reserved_quantity == stock_snapshot['reserved_quantity']
    assert stock.available == stock_snapshot['available']


@pytest.fixture
def transition_admin_client():
    client = APIClient()
    admin_user = get_user_model().objects.create_user(
        username='transition_admin',
        is_staff=True,
    )
    client.force_authenticate(user=admin_user)
    return client


@pytest.fixture
def pending_reservation():
    product = Product.objects.create(
        sku='TRANSITION-API',
        name='Produto de transicao',
        price=Decimal('10.00'),
    )
    stock = Stock.objects.create(
        product=product,
        quantity=10,
        reserved_quantity=5,
    )
    reservation = Reservation.objects.create(
        product=product,
        quantity=3,
        idempotency_key='transition-api',
        status=Reservation.Status.PENDING,
        expires_at=timezone.now() + timedelta(minutes=15),
    )

    Reservation.objects.create(
        product=product,
        quantity=2,
        idempotency_key='transition-api-2',
        status=Reservation.Status.PENDING,
        expires_at=timezone.now() + timedelta(minutes=15)

    )
    return reservation, stock


def stock_snapshot(stock):
    return (
        stock.quantity,
        stock.reserved_quantity,
        stock.available,
        stock.updated_at,
    )


@pytest.mark.django_db
def test_cancel_reservation_twice_is_idempotent(
    transition_admin_client, pending_reservation,
):
    reservation, stock = pending_reservation
    url = reverse('reservation-cancel', kwargs={'pk': reservation.pk})

    first_response = transition_admin_client.post(url)

    assert first_response.status_code == 200
    assert first_response.data['status'] == Reservation.Status.CANCELLED
    reservation.refresh_from_db()
    stock.refresh_from_db()
    assert reservation.status == Reservation.Status.CANCELLED
    assert stock_snapshot(stock)[:3] == (10, 2, 8)
    after_first_cancel = stock_snapshot(stock)

    second_response = transition_admin_client.post(url)

    assert second_response.status_code == 200
    assert second_response.data['status'] == Reservation.Status.CANCELLED
    reservation.refresh_from_db()
    stock.refresh_from_db()
    assert reservation.status == Reservation.Status.CANCELLED
    assert stock_snapshot(stock) == after_first_cancel


@pytest.mark.django_db
def test_confirm_cancelled_reservation_returns_conflict_without_stock_changes(
    transition_admin_client, pending_reservation,
):
    reservation, stock = pending_reservation
    cancelled = transition_admin_client.post(
        reverse('reservation-cancel', kwargs={'pk': reservation.pk}),
    )
    assert cancelled.status_code == 200

    reservation.refresh_from_db()
    stock.refresh_from_db()
    before_conflict = stock_snapshot(stock)
    response = transition_admin_client.post(
        reverse('reservation-confirm', kwargs={'pk': reservation.pk}),
    )

    assert response.status_code == 409
    assert response.data['current_status'] == Reservation.Status.CANCELLED
    reservation.refresh_from_db()
    stock.refresh_from_db()
    assert reservation.status == Reservation.Status.CANCELLED
    assert stock_snapshot(stock) == before_conflict


@pytest.mark.django_db
def test_cancel_confirmed_reservation_returns_conflict_without_stock_changes(
    transition_admin_client, pending_reservation,
):
    reservation, stock = pending_reservation
    confirmed = transition_admin_client.post(
        reverse('reservation-confirm', kwargs={'pk': reservation.pk}),
    )
    assert confirmed.status_code == 200

    reservation.refresh_from_db()
    stock.refresh_from_db()
    before_conflict = stock_snapshot(stock)
    response = transition_admin_client.post(
        reverse('reservation-cancel', kwargs={'pk': reservation.pk}),
    )

    assert response.status_code == 409
    assert response.data['current_status'] == Reservation.Status.CONFIRMED
    reservation.refresh_from_db()
    stock.refresh_from_db()
    assert reservation.status == Reservation.Status.CONFIRMED
    assert stock_snapshot(stock) == before_conflict


@pytest.mark.parametrize(
    'route, detail',
    [
        ('reservation-confirm', 'Reservation cannot be confirmed.'),
        ('reservation-cancel', 'Reservation cannot be cancelled.'),
    ],
    ids=['confirm', 'cancel'],
)
@pytest.mark.django_db
def test_expired_pending_reservation_releases_reserved_stock_and_returns_conflict(
    transition_admin_client, pending_reservation, route, detail,
):
    reservation, stock = pending_reservation
    Reservation.objects.filter(pk=reservation.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1),
    )

    response = transition_admin_client.post(
        reverse(route, kwargs={'pk': reservation.pk}),
    )

    assert response.status_code == 409
    assert response.data['detail'] == detail
    assert response.data['current_status'] == Reservation.Status.EXPIRED
    reservation.refresh_from_db()
    stock.refresh_from_db()
    assert reservation.status == Reservation.Status.EXPIRED
    assert stock.quantity == 10
    assert stock.reserved_quantity == 2
    assert stock.available == 8


@pytest.mark.django_db
def test_inconsistent_reserved_stock_returns_server_error_without_partial_changes(
    transition_admin_client, pending_reservation,
):
    reservation, stock = pending_reservation
    Stock.objects.filter(pk=stock.pk).update(reserved_quantity=2)
    reservation.refresh_from_db()
    stock.refresh_from_db()
    assert stock.reserved_quantity <= stock.quantity
    assert stock.reserved_quantity < reservation.quantity
    before_stock = stock_snapshot(stock)

    response = transition_admin_client.post(
        reverse('reservation-confirm', kwargs={'pk': reservation.pk}),
    )

    assert response.status_code == 500
    assert response.data['detail'] == 'Unable to complete the reservation operation.'
    reservation.refresh_from_db()
    stock.refresh_from_db()
    assert reservation.status == Reservation.Status.PENDING
    assert stock_snapshot(stock) == before_stock


@pytest.mark.django_db(transaction=True)
def test_concurrent_confirm_and_cancel_return_consistent_http_responses(
    pending_reservation,
):
    assert connections['default'].vendor == 'postgresql'
    reservation, stock = pending_reservation
    admin_user = get_user_model().objects.create_user(
        username='concurrent_transition_admin',
        is_staff=True,
    )
    operations = [
        ('confirm', 'reservation-confirm'),
        ('cancel', 'reservation-cancel'),
    ]
    urls = [
        reverse(route, kwargs={'pk': reservation.pk})
        for _, route in operations
    ]
    barrier = Barrier(2)

    def post_from_independent_connection(url):
        close_old_connections()
        try:
            with connections['default'].cursor() as cursor:
                cursor.execute("SET lock_timeout = '5s'")
                cursor.execute("SET statement_timeout = '10s'")
            client = APIClient()
            client.force_authenticate(user=admin_user)
            barrier.wait(timeout=10)
            return client.post(url)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(post_from_independent_connection, url)
            for url in urls
        ]
        responses = [future.result(timeout=20) for future in futures]

    reservation.refresh_from_db()
    stock.refresh_from_db()
    assert reservation.status in (
        Reservation.Status.CONFIRMED,
        Reservation.Status.CANCELLED,
    )
    assert sorted(response.status_code for response in responses) == [200, 409]

    for (action, _), response in zip(operations, responses):
        if response.status_code == 200:
            assert response.data['status'] == reservation.status
            continue
        expected_detail = (
            'Reservation cannot be confirmed.'
            if action == 'confirm'
            else 'Reservation cannot be cancelled.'
        )
        assert response.data['detail'] == expected_detail
        assert response.data['current_status'] == reservation.status

    if reservation.status == Reservation.Status.CONFIRMED:
        assert stock_snapshot(stock)[:3] == (7, 2, 5)
    else:
        assert stock_snapshot(stock)[:3] == (10, 2, 8)

