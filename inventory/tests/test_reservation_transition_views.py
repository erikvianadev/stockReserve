import pytest
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from inventory.models import Reservation
from inventory.views import ReservationCancelView, ReservationConfirmView
from inventory.services import ReservationConflictError, ReservationStockError

def test_admin_can_confirm_reservation_with_mock():
    factory = APIRequestFactory()
    
    User = get_user_model()

    admin_user = User(
        username='admin_test',
        is_staff=True,
        is_active=True
    )

    request = factory.post('/api/reservations/42/confirm/')

    force_authenticate(request, user=admin_user)

    with patch('inventory.views.confirm_reservation') as mock_confirm:
        reservation_data = {
            'id': 42,
            'product_id': 1,
            'quantity': 3,
            'status': Reservation.Status.CONFIRMED,
            'expires_at': timezone.now()
        }
        
        reservation = Reservation(**reservation_data)

        mock_confirm.return_value = reservation

        response = ReservationConfirmView.as_view()(request, pk=42)

    mock_confirm.assert_called_once_with(42)
    assert response.status_code == 200
    assert response.data['id'] == reservation_data['id']
    assert response.data['product_id'] == reservation_data['product_id']
    assert response.data['quantity'] == reservation_data['quantity']
    assert response.data['status'] == reservation_data['status']

def test_confirm_nonexistent_reservation_returns_404():
    factory = APIRequestFactory()
    
    User = get_user_model()

    admin_user = User(
        username='admin_test',
        is_staff=True,
        is_active=True
    )

    request = factory.post('/api/reservations/42/confirm/')

    force_authenticate(request, user=admin_user)

    with patch('inventory.views.confirm_reservation') as mock_confirm:

        mock_confirm.side_effect = Reservation.DoesNotExist

        response = ReservationConfirmView.as_view()(request, pk=42)

    assert response.status_code == 404
    assert response.data['detail'] == 'Reservation not found.'

def test_confirmed_cancelled_reservation_return_409():
    factory = APIRequestFactory()
    
    User = get_user_model()

    admin_user = User(
        username='admin_test',
        is_staff=True,
        is_active=True
    )

    request = factory.post('/api/reservations/42/confirm/')

    force_authenticate(request, user=admin_user)

    with patch('inventory.views.confirm_reservation') as mock_confirm:
        reservation_data = {
            'id': 42,
            'product_id': 1,
            'quantity': 3,
            'status': Reservation.Status.CANCELLED,
            'expires_at': timezone.now()
        }
        
        reservation = Reservation(**reservation_data)

        mock_confirm.side_effect = ReservationConflictError(reservation)

        response = ReservationConfirmView.as_view()(request, pk=42)

    mock_confirm.assert_called_once_with(42)
    assert response.status_code == 409
    assert response.data['detail'] == 'Reservation cannot be confirmed.'
    assert response.data['current_status'] == Reservation.Status.CANCELLED

def test_confirm_reservation_stock_error_returns_500():
    factory = APIRequestFactory()

    User = get_user_model()

    admin_user = User(
        username='admin_test',
        is_staff=True,
        is_active=True
    )

    request = factory.post('/api/reservations/42/confirm/')

    force_authenticate(request, user=admin_user)

    with patch('inventory.views.confirm_reservation') as mock_confirm:
        mock_confirm.side_effect = ReservationStockError

        response = ReservationConfirmView.as_view()(request, pk=42)

    mock_confirm.assert_called_once_with(42)
    assert response.status_code == 500
    assert response.data['detail'] == 'Unable to complete the reservation operation.'


def test_admin_can_cancel_reservation_with_mock():
    factory = APIRequestFactory()
    admin_user = get_user_model()(
        username='admin_cancel_test',
        is_staff=True,
        is_active=True,
    )
    expires_at = timezone.now()
    reservation = Reservation(
        id=42,
        product_id=1,
        quantity=3,
        status=Reservation.Status.CANCELLED,
        expires_at=expires_at,
    )
    request = factory.post(reverse('reservation-cancel', kwargs={'pk': 42}))
    force_authenticate(request, user=admin_user)

    with patch('inventory.views.cancel_reservation') as mock_cancel:
        mock_cancel.return_value = reservation
        response = ReservationCancelView.as_view()(request, pk=42)

    mock_cancel.assert_called_once_with(42)
    assert response.status_code == 200
    assert response.data == {
        'id': 42,
        'product_id': 1,
        'quantity': 3,
        'status': Reservation.Status.CANCELLED,
        'expires_at': expires_at.isoformat().replace('+00:00', 'Z'),
    }


def test_cancel_nonexistent_reservation_returns_404():
    factory = APIRequestFactory()
    admin_user = get_user_model()(
        username='admin_cancel_test',
        is_staff=True,
        is_active=True,
    )
    request = factory.post(reverse('reservation-cancel', kwargs={'pk': 42}))
    force_authenticate(request, user=admin_user)

    with patch('inventory.views.cancel_reservation') as mock_cancel:
        mock_cancel.side_effect = Reservation.DoesNotExist
        response = ReservationCancelView.as_view()(request, pk=42)

    mock_cancel.assert_called_once_with(42)
    assert response.status_code == 404
    assert response.data['detail'] == 'Reservation not found.'


@pytest.mark.parametrize(
    'current_status',
    [Reservation.Status.CONFIRMED, Reservation.Status.EXPIRED],
)
def test_cancel_conflicting_reservation_returns_409(current_status):
    factory = APIRequestFactory()
    admin_user = get_user_model()(
        username='admin_cancel_test',
        is_staff=True,
        is_active=True,
    )
    reservation = Reservation(
        id=42,
        product_id=1,
        quantity=3,
        status=current_status,
        expires_at=timezone.now(),
    )
    request = factory.post(reverse('reservation-cancel', kwargs={'pk': 42}))
    force_authenticate(request, user=admin_user)

    with patch('inventory.views.cancel_reservation') as mock_cancel:
        mock_cancel.side_effect = ReservationConflictError(reservation)
        response = ReservationCancelView.as_view()(request, pk=42)

    mock_cancel.assert_called_once_with(42)
    assert response.status_code == 409
    assert response.data['detail'] == 'Reservation cannot be cancelled.'
    assert response.data['current_status'] == current_status


def test_cancel_reservation_stock_error_returns_500():
    factory = APIRequestFactory()
    admin_user = get_user_model()(
        username='admin_cancel_test',
        is_staff=True,
        is_active=True,
    )
    request = factory.post(reverse('reservation-cancel', kwargs={'pk': 42}))
    force_authenticate(request, user=admin_user)

    with patch('inventory.views.cancel_reservation') as mock_cancel:
        mock_cancel.side_effect = ReservationStockError
        response = ReservationCancelView.as_view()(request, pk=42)

    mock_cancel.assert_called_once_with(42)
    assert response.status_code == 500
    assert response.data['detail'] == 'Unable to complete the reservation operation.'


@pytest.mark.parametrize(
    'user_kind, expected_status, expected_detail',
    [
        ('anonymous', 401, 'Authentication credentials were not provided.'),
        ('regular', 403, 'You do not have permission to perform this action.'),
    ],
)
def test_user_without_permission_cannot_cancel_reservation(
    user_kind, expected_status, expected_detail,
):
    factory = APIRequestFactory()
    request = factory.post(reverse('reservation-cancel', kwargs={'pk': 42}))

    if user_kind == 'regular':
        regular_user = get_user_model()(
            username='regular_cancel_test',
            is_staff=False,
            is_active=True,
        )
        force_authenticate(request, user=regular_user)

    with patch('inventory.views.cancel_reservation') as mock_cancel:
        response = ReservationCancelView.as_view()(request, pk=42)

    mock_cancel.assert_not_called()
    assert response.status_code == expected_status
    assert response.data['detail'] == expected_detail
