from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken, UntypedToken

from inventory.models import Product, Reservation, Stock


def jwt_session(username, *, is_staff=False):
    password = 'jwt-logout-password'
    user = get_user_model().objects.create_user(
        username=username,
        password=password,
        is_staff=is_staff,
    )
    client = APIClient()
    response = client.post(
        reverse('authenticate'),
        {'username': username, 'password': password},
        format='json',
    )
    assert response.status_code == 200
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
    return client, user, response.data['access'], response.data['refresh']


@pytest.mark.django_db
def test_logout_is_idempotent_for_authenticated_non_staff_user():
    client, _, _, refresh = jwt_session('logout_regular_user')

    first_response = client.post(
        reverse('logout'), {'refresh': refresh}, format='json',
    )
    second_response = client.post(
        reverse('logout'), {'refresh': refresh}, format='json',
    )

    assert first_response.status_code == 204
    assert first_response.content == b''
    assert second_response.status_code == 204
    assert second_response.content == b''

    jti = UntypedToken(refresh)['jti']
    assert BlacklistedToken.objects.filter(token__jti=jti).count() == 1

    refresh_response = APIClient().post(
        reverse('refresh-token'), {'refresh': refresh}, format='json',
    )
    assert refresh_response.status_code == 401
    assert 'access' not in refresh_response.data


@pytest.mark.django_db
def test_logout_does_not_invalidate_previously_issued_access_token(
    reservation_and_stock,
):
    reservation, _ = reservation_and_stock
    client, _, _, refresh = jwt_session(
        'logout_staff_user', is_staff=True,
    )

    logout_response = client.post(
        reverse('logout'), {'refresh': refresh}, format='json',
    )
    reservation_response = client.get(
        reverse('reservation-detail', kwargs={'pk': reservation.pk}),
    )

    assert logout_response.status_code == 204
    assert reservation_response.status_code == 200
    assert reservation_response.data['id'] == reservation.pk


@pytest.mark.django_db
def test_logout_cannot_revoke_another_users_refresh_token():
    client, _, _, _ = jwt_session('logout_token_owner')
    _, _, _, other_refresh = jwt_session('logout_other_owner')
    jti = UntypedToken(other_refresh)['jti']

    response = client.post(
        reverse('logout'), {'refresh': other_refresh}, format='json',
    )

    assert response.status_code == 403
    assert not BlacklistedToken.objects.filter(token__jti=jti).exists()

    refresh_response = APIClient().post(
        reverse('refresh-token'), {'refresh': other_refresh}, format='json',
    )
    assert refresh_response.status_code == 200
    assert 'access' in refresh_response.data


@pytest.mark.django_db
def test_logout_rejects_refresh_token_with_tampered_signature():
    client, _, _, refresh = jwt_session('logout_tampered_signature')
    header, payload, signature = refresh.split('.')
    replacement = 'A' if signature[0] != 'A' else 'B'
    tampered_refresh = '.'.join((header, payload, replacement + signature[1:]))
    jti = UntypedToken(refresh)['jti']

    response = client.post(
        reverse('logout'), {'refresh': tampered_refresh}, format='json',
    )

    assert response.status_code == 400
    assert not BlacklistedToken.objects.filter(token__jti=jti).exists()


@pytest.mark.django_db
def test_logout_returns_forbidden_for_another_users_blacklisted_refresh_token():
    owner_client, _, _, refresh = jwt_session('logout_blacklist_owner')
    requester_client, _, _, _ = jwt_session('logout_blacklist_requester')
    jti = UntypedToken(refresh)['jti']

    owner_response = owner_client.post(
        reverse('logout'), {'refresh': refresh}, format='json',
    )
    requester_response = requester_client.post(
        reverse('logout'), {'refresh': refresh}, format='json',
    )

    assert owner_response.status_code == 204
    assert requester_response.status_code == 403
    assert BlacklistedToken.objects.filter(token__jti=jti).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize('payload', [
    {},
    {'refresh': None},
    {'refresh': 123},
    {'refresh': []},
    {'refresh': 'not-a-refresh-token'},
])
def test_logout_rejects_missing_wrong_type_or_malformed_refresh(payload):
    client, _, _, _ = jwt_session('logout_bad_refresh')

    response = client.post(reverse('logout'), payload, format='json')

    assert response.status_code == 400


@pytest.mark.django_db
def test_logout_rejects_expired_or_wrong_type_refresh_token():
    client, user, _, _ = jwt_session('logout_expired_refresh')
    expired_refresh = RefreshToken.for_user(user)
    expired_refresh.set_exp(lifetime=timedelta(seconds=-1))
    access_token = AccessToken.for_user(user)

    expired_response = client.post(
        reverse('logout'), {'refresh': str(expired_refresh)}, format='json',
    )
    wrong_type_response = client.post(
        reverse('logout'), {'refresh': str(access_token)}, format='json',
    )

    assert expired_response.status_code == 400
    assert wrong_type_response.status_code == 400
    assert not BlacklistedToken.objects.filter(
        token__jti=expired_refresh['jti'],
    ).exists()


@pytest.mark.django_db
@pytest.mark.parametrize('token_kind', ['missing', 'invalid', 'expired'])
def test_logout_requires_a_valid_access_token(token_kind):
    client, user, _, refresh = jwt_session('logout_access_auth')
    if token_kind == 'missing':
        client.credentials()
    elif token_kind == 'invalid':
        client.credentials(HTTP_AUTHORIZATION='Bearer invalid-access-token')
    else:
        expired_access = AccessToken.for_user(user)
        expired_access.set_exp(lifetime=timedelta(seconds=-1))
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {expired_access}')

    response = client.post(
        reverse('logout'), {'refresh': refresh}, format='json',
    )

    assert response.status_code == 401
    jti = UntypedToken(refresh)['jti']
    assert not BlacklistedToken.objects.filter(token__jti=jti).exists()


@pytest.mark.django_db
def test_refresh_token_rotation_blacklists_old_token():
    client = APIClient()

    User = get_user_model()

    User.objects.create_user(
        username='admin_test',
        password='password_test',
    )

    url_authenticate = reverse('authenticate')

    response_01 = client.post(url_authenticate, data={'username': 'admin_test', 'password': 'password_test'}, format='json')

    assert response_01.status_code == 200
    assert 'access' in response_01.data
    assert 'refresh' in response_01.data

    refresh_token_a = response_01.data['refresh']

    url_refresh = reverse('refresh-token')

    response_02 = client.post(url_refresh, data={'refresh': refresh_token_a}, format='json')

    assert response_02.status_code == 200
    assert 'access' in response_02.data
    assert 'refresh' in response_02.data

    refresh_token_b = response_02.data['refresh']

    assert refresh_token_a != refresh_token_b

    response_03 = client.post(url_refresh, data={'refresh': refresh_token_a}, format='json')

    assert response_03.status_code == 401

    response_04 = client.post(url_refresh, data={'refresh': refresh_token_b}, format='json')

    assert response_04.status_code == 200
    assert 'access' in response_04.data
    assert 'refresh' in response_04.data

    refresh_token_c = response_04.data['refresh']

    assert refresh_token_c != refresh_token_b


@pytest.mark.django_db
def test_admin_with_valid_jwt_can_get_reservation():
    credentials = {
        'username': 'reservation_admin',
        'password': 'reservation-test-password',
    }
    get_user_model().objects.create_user(**credentials, is_staff=True)

    product = Product.objects.create(
        sku='JWT-RES-001',
        name='Produto para teste de JWT',
        price=Decimal('10.00'),
    )
    reservation = Reservation.objects.create(
        idempotency_key='jwt-reservation-test',
        product=product,
        quantity=1,
        status=Reservation.Status.PENDING,
        expires_at=timezone.now() + timedelta(minutes=15),
    )

    client = APIClient()
    response = client.post(reverse('authenticate'), data=credentials, format='json')

    assert response.status_code == 200
    access_token = response.data['access']
    assert access_token

    url = reverse('reservation-detail', kwargs={'pk': reservation.pk})

    client.credentials(HTTP_AUTHORIZATION=f'Bearer {access_token}')

    reservation_response = client.get(url)

    assert reservation_response.status_code == 200
    assert reservation_response.data['id'] == reservation.pk


@pytest.fixture
def reservation_and_stock():
    product = Product.objects.create(
        sku='JWT-AUTH-PRODUCT', name='Produto JWT', price=Decimal('10.00'),
    )
    stock = Stock.objects.create(product=product, quantity=10, reserved_quantity=3)
    reservation = Reservation.objects.create(
        idempotency_key='jwt-existing-reservation', product=product,
        quantity=3, status=Reservation.Status.PENDING,
        expires_at=timezone.now() + timedelta(minutes=15),
    )
    return reservation, stock


def authenticated_client(*, is_staff):
    credentials = {
        'username': 'jwt_admin' if is_staff else 'jwt_regular',
        'password': 'jwt-test-password',
    }
    user = get_user_model().objects.create_user(**credentials, is_staff=is_staff)
    client = APIClient()
    response = client.post(reverse('authenticate'), credentials, format='json')
    assert response.status_code == 200
    assert response.data['access']
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
    return client, user, response.data['access']


def protected_request(client, route, reservation, stock):
    url = reverse(route, kwargs={'pk': reservation.pk} if route != 'reservation-create' else None)
    if route == 'reservation-detail':
        return client.get(url)
    if route == 'reservation-create':
        return client.post(
            url, {'product_id': stock.product_id, 'quantity': 2},
            format='json', HTTP_IDEMPOTENCY_KEY='jwt-new-reservation',
        )
    return client.post(url)


def state_snapshot():
    return (
        list(Reservation.objects.order_by('pk').values()),
        list(Stock.objects.order_by('pk').values()),
    )


@pytest.mark.django_db
@pytest.mark.parametrize('route', [
    'reservation-detail', 'reservation-create',
    'reservation-confirm', 'reservation-cancel',
])
@pytest.mark.parametrize('actor, expected_status', [
    ('regular', 403), ('anonymous', 401),
])
def test_denied_jwt_requests_preserve_reservation_and_stock(
    reservation_and_stock, route, actor, expected_status,
):
    reservation, stock = reservation_and_stock
    client = authenticated_client(is_staff=False)[0] if actor == 'regular' else APIClient()
    before = state_snapshot()

    response = protected_request(client, route, reservation, stock)

    assert response.status_code == expected_status
    assert state_snapshot() == before


@pytest.mark.django_db
@pytest.mark.parametrize('route, expected_status, reservation_status, stock_values', [
    ('reservation-create', 201, Reservation.Status.PENDING, (10, 5)),
    ('reservation-confirm', 200, Reservation.Status.CONFIRMED, (7, 0)),
    ('reservation-cancel', 200, Reservation.Status.CANCELLED, (10, 0)),
])
def test_admin_jwt_can_mutate_reservations(
    reservation_and_stock, route, expected_status, reservation_status, stock_values,
):
    reservation, stock = reservation_and_stock
    client, _, _ = authenticated_client(is_staff=True)

    response = protected_request(client, route, reservation, stock)

    assert response.status_code == expected_status
    stock.refresh_from_db()
    assert (stock.quantity, stock.reserved_quantity) == stock_values
    if route == 'reservation-create':
        created = Reservation.objects.get(pk=response.data['id'])
        assert created.quantity == 2
        assert created.product_id == stock.product_id
        assert created.status == reservation_status
        assert Reservation.objects.count() == 2
    else:
        reservation.refresh_from_db()
        assert reservation.status == reservation_status
        assert response.data['id'] == reservation.pk


@pytest.mark.django_db
@pytest.mark.parametrize('token_kind', ['invalid', 'expired'])
def test_invalid_or_expired_access_token_cannot_change_state(
    reservation_and_stock, token_kind,
):
    reservation, stock = reservation_and_stock
    client, user, _ = authenticated_client(is_staff=True)
    if token_kind == 'expired':
        token = AccessToken.for_user(user)
        token.set_exp(lifetime=timedelta(seconds=-1))
        token = str(token)
    else:
        token = 'invalid-access-token'
    client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
    before = state_snapshot()

    response = protected_request(client, 'reservation-confirm', reservation, stock)

    assert response.status_code == 401
    assert state_snapshot() == before


@pytest.mark.django_db
def test_deactivated_admin_cannot_reuse_issued_access_token(reservation_and_stock):
    reservation, stock = reservation_and_stock
    client, user, _ = authenticated_client(is_staff=True)
    get_user_model().objects.filter(pk=user.pk).update(is_active=False)
    before = state_snapshot()

    response = protected_request(client, 'reservation-cancel', reservation, stock)

    assert response.status_code == 401
    assert state_snapshot() == before
