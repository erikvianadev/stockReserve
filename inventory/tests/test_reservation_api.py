from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.test import APIClient
from django.contrib.auth import get_user_model
from inventory.models import Product, Reservation, Stock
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

    assert response.status_code == 401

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

@pytest.mark.django_db
def test_admin_can_create_reservation_via_api():
    client = APIClient()
    User = get_user_model()

    admin_user = User.objects.create_user(
            'admin_user_test',
            is_staff=True
        )

    client.force_authenticate(user=admin_user)

    product = Product.objects.create(
        sku='TEST-005',
        name='Produto teste',
        price=Decimal('20.00'),
    )

    stock_data = {
        'product': product,
        'quantity': 10,
        'reserved_quantity': 0,
    }

    stock = Stock.objects.create(**stock_data)

    assert stock.product == product
    assert stock.quantity == 10
    assert stock.reserved_quantity == 0
    assert stock.available == 10

    payload = {
        'product_id': product.pk,
        'quantity': 5
    }

    response = client.post(reverse('reservation-create'), payload, HTTP_IDEMPOTENCY_KEY='test-005')
    stock.refresh_from_db()

    expected_fields = {'id', 'product_id', 'quantity', 'status', 'expires_at'}

    reservation = Reservation.objects.get(pk=response.data['id'])

    assert response.status_code == 201
    assert response.data['product_id'] == product.pk
    assert response.data['quantity'] == 5

    assert reservation.product_id == product.pk
    assert reservation.quantity == 5
    assert response.data['status'] == Reservation.Status.PENDING
    assert reservation.status == Reservation.Status.PENDING
    assert Reservation.objects.count() == 1
    assert set(response.data.keys()) == expected_fields

    assert stock.product == product
    assert stock.quantity == 10
    assert stock.reserved_quantity == 5
    assert stock.available == 5


def reservation_api_snapshot():
    return (
        list(Stock.objects.order_by('pk').values()),
        list(Reservation.objects.order_by('pk').values()),
    )


@pytest.mark.django_db
class TestCreateReservation:
    @pytest.fixture
    def admin_client(self):
        client = APIClient()
        user = get_user_model().objects.create_user(
            username='reservation_admin', is_staff=True,
        )
        client.force_authenticate(user=user)
        return client

    @pytest.fixture
    def stock(self):
        product = Product.objects.create(
            sku='RES-API', name='Reserva API', price=Decimal('10.00'),
        )
        return Stock.objects.create(
            product=product, quantity=10, reserved_quantity=4,
        )

    @pytest.fixture
    def payload(self, stock):
        return {'product_id': stock.product_id, 'quantity': 6}

    def test_same_key_and_payload_returns_original_without_stock_changes(
        self, admin_client, stock, payload,
    ):
        first = admin_client.post(
            reverse('reservation-create'), payload, format='json',
            HTTP_IDEMPOTENCY_KEY='retry-key',
        )
        assert first.status_code == 201
        stock.refresh_from_db()
        assert (stock.quantity, stock.reserved_quantity, stock.available) == (10, 10, 0)
        before_retry = reservation_api_snapshot()

        second = admin_client.post(
            reverse('reservation-create'), payload, format='json',
            HTTP_IDEMPOTENCY_KEY='retry-key',
        )

        assert second.status_code == 200
        assert second.data == first.data
        assert second.data['id'] == first.data['id']
        assert Reservation.objects.count() == 1
        reservation = Reservation.objects.get(pk=second.data['id'])
        assert reservation.product_id == stock.product_id
        assert reservation.quantity == 6
        assert reservation.idempotency_key == 'retry-key'
        assert reservation.status == Reservation.Status.PENDING
        assert reservation_api_snapshot() == before_retry

    @pytest.mark.parametrize('changed_field', ['quantity', 'product_id'])
    def test_same_key_with_different_payload_returns_409_without_changes(
        self, admin_client, stock, payload, changed_field,
    ):
        first = admin_client.post(
            reverse('reservation-create'), payload, format='json',
            HTTP_IDEMPOTENCY_KEY='conflict-key',
        )
        assert first.status_code == 201
        conflicting_payload = {**payload, 'quantity': 1}
        if changed_field == 'product_id':
            other = Product.objects.create(
                sku='RES-API-OTHER', name='Outro', price=Decimal('20.00'),
            )
            Stock.objects.create(product=other, quantity=10)
            conflicting_payload = {**payload, 'product_id': other.pk}
        before = reservation_api_snapshot()

        response = admin_client.post(
            reverse('reservation-create'), conflicting_payload, format='json',
            HTTP_IDEMPOTENCY_KEY='conflict-key',
        )

        assert response.status_code == 409
        assert Reservation.objects.count() == 1
        assert Reservation.objects.get().pk == first.data['id']
        assert reservation_api_snapshot() == before

    @pytest.mark.parametrize('quantity', [7, 11], ids=['exceeds_available', 'exceeds_total'])
    def test_insufficient_stock_returns_409_without_changes(
        self, admin_client, payload, quantity,
    ):
        before = reservation_api_snapshot()

        response = admin_client.post(
            reverse('reservation-create'), {**payload, 'quantity': quantity},
            format='json', HTTP_IDEMPOTENCY_KEY='insufficient-key',
        )

        assert response.status_code == 409
        assert Reservation.objects.count() == 0
        assert reservation_api_snapshot() == before

    @pytest.mark.parametrize(
        'key', [None, '', '   ', 'x' * 256],
        ids=['missing', 'empty', 'spaces', 'too_long'],
    )
    def test_invalid_idempotency_header_returns_400_without_changes(
        self, admin_client, payload, key,
    ):
        headers = {} if key is None else {'HTTP_IDEMPOTENCY_KEY': key}
        before = reservation_api_snapshot()

        response = admin_client.post(
            reverse('reservation-create'), payload, format='json', **headers,
        )

        assert response.status_code == 400
        assert 'detail' in response.data
        assert Reservation.objects.count() == 0
        assert reservation_api_snapshot() == before

    @pytest.mark.parametrize('field', ['product_id', 'quantity'])
    @pytest.mark.parametrize(
        'value, expected_code',
        [('invalid', 'invalid'), (1.5, 'invalid'), (True, 'invalid'),
         (None, 'null'), (0, 'min_value'), (-1, 'min_value')],
        ids=['text', 'fraction', 'boolean', 'null', 'zero', 'negative'],
    )
    def test_invalid_payload_returns_400_without_changes(
        self, admin_client, payload, field, value, expected_code,
    ):
        before = reservation_api_snapshot()

        response = admin_client.post(
            reverse('reservation-create'), {**payload, field: value},
            format='json', HTTP_IDEMPOTENCY_KEY='invalid-payload-key',
        )

        assert response.status_code == 400
        assert response.data[field][0].code == expected_code
        assert Reservation.objects.count() == 0
        assert reservation_api_snapshot() == before

    @pytest.mark.parametrize('field', ['product_id', 'quantity'])
    def test_missing_required_field_returns_400_without_changes(
        self, admin_client, payload, field,
    ):
        incomplete_payload = payload.copy()
        del incomplete_payload[field]
        before = reservation_api_snapshot()

        response = admin_client.post(
            reverse('reservation-create'), incomplete_payload, format='json',
            HTTP_IDEMPOTENCY_KEY='missing-field-key',
        )

        assert response.status_code == 400
        assert response.data[field][0].code == 'required'
        assert Reservation.objects.count() == 0
        assert reservation_api_snapshot() == before

    @pytest.mark.parametrize(
        'user_kind, expected_status',
        [('anonymous', 401), ('regular', 403), ('inactive_admin', 401)],
    )
    def test_denied_reservation_creation_leaves_state_unchanged(
        self, payload, user_kind, expected_status,
    ):
        client = APIClient()
        if user_kind != 'anonymous':
            credentials = {
                'username': 'unauthorized_user',
                'password': 'reservation-test-password',
            }
            get_user_model().objects.create_user(
                **credentials,
                is_staff=user_kind == 'inactive_admin',
                is_active=user_kind != 'inactive_admin',
            )
            login_response = client.post(reverse('authenticate'), credentials, format='json')
            if user_kind == 'inactive_admin':
                assert login_response.status_code == 401
                assert 'access' not in login_response.data
            else:
                assert login_response.status_code == 200
                client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_response.data['access']}")
        before = reservation_api_snapshot()

        response = client.post(
            reverse('reservation-create'), payload, format='json',
            HTTP_IDEMPOTENCY_KEY='unauthorized-key',
        )

        assert response.status_code == expected_status
        assert Reservation.objects.count() == 0
        assert reservation_api_snapshot() == before

    def test_existing_product_without_stock_returns_404_without_changes(
        self, admin_client, stock,
    ):
        product = Product.objects.create(
            sku='RES-NO-STOCK', name='Sem estoque', price=Decimal('10.00'),
        )
        assert not Stock.objects.filter(product=product).exists()
        before = reservation_api_snapshot()

        response = admin_client.post(
            reverse('reservation-create'), {'product_id': product.pk, 'quantity': 1},
            format='json', HTTP_IDEMPOTENCY_KEY='missing-stock-key',
        )

        assert response.status_code == 404
        assert Reservation.objects.count() == 0
        assert reservation_api_snapshot() == before

    @pytest.mark.django_db(transaction=True)
    def test_nonexistent_product_returns_404_without_changes(self, admin_client, stock):
        product = Product.objects.create(
            sku='RES-DELETED', name='Inexistente', price=Decimal('10.00'),
        )
        product_id = product.pk
        product.delete()
        assert not Product.objects.filter(pk=product_id).exists()
        before = reservation_api_snapshot()

        # Use real transaction boundaries and let APIClient propagate server
        # exceptions, so a foreign-key IntegrityError cannot look like a 404.
        response = admin_client.post(
            reverse('reservation-create'), {'product_id': product_id, 'quantity': 1},
            format='json', HTTP_IDEMPOTENCY_KEY='missing-product-key',
        )

        assert response.status_code == 404
        assert Reservation.objects.count() == 0
        assert reservation_api_snapshot() == before
