from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from inventory.dto import StockSummaryDTO
from inventory.models import Reservation, Stock
from django.utils import timezone

class InsufficientStockError(Exception):
    """Raised when available stock is insufficient."""

def validate_amount(amount: int) -> None:
    if type(amount) is not int:
        raise TypeError("Amount must be an integer.")
    if  amount <= 0:
        raise ValueError("Invalid amount. Please enter a positive integer.")

def add_stock(product_id: int, amount: int) -> None:
    validate_amount(amount)

    updated_rows = Stock.objects.filter(
        product_id=product_id
    ).update(
        quantity=F('quantity') + amount,
        updated_at=timezone.now()
    )

    if updated_rows == 0:
        raise Stock.DoesNotExist("Stock not found for the given product_id.")

def remove_stock(product_id: int, amount: int) -> None:
    validate_amount(amount)

    updated_rows = Stock.objects.alias(
        available_stock=F("quantity") - F('reserved_quantity')
    ).filter(
        product_id=product_id,
        available_stock__gte=amount
    ).update(
        quantity=F('quantity') - amount,
        updated_at=timezone.now()
    )

    if updated_rows == 0:
        stock_exists = Stock.objects.filter(product_id=product_id).exists()
        if not stock_exists:
            raise Stock.DoesNotExist("Stock not found for the given product_id.")
        
        raise InsufficientStockError("Insufficient stock available for the requested amount.")


def get_stock_summary(product_id: int) -> StockSummaryDTO:
    """Return a stock snapshot without guaranteeing future availability."""
    stock = Stock.objects.get(product_id=product_id)
    return StockSummaryDTO(
        product_id=stock.product_id,
        quantity=stock.quantity,
        reserved_quantity=stock.reserved_quantity,
    )


class IdempotencyConflictError(Exception):
    """Raised when a key is reused with a different reservation payload."""


def _check_reservation_payload(reservation, product_id, quantity):
    if reservation.product_id != product_id or reservation.quantity != quantity:
        raise IdempotencyConflictError(
            "Idempotency key already used with a different payload."
        )
    return reservation


class ReservationConflictError(Exception):
    """The requested operation conflicts with the persisted reservation state."""

    def __init__(self, reservation: Reservation):
        self.reservation = reservation
        self.status = reservation.status
        super().__init__(f"Reservation {reservation.pk} is {reservation.status}.")


class ReservationStockError(Exception):
    """Reservation stock is missing or inconsistent; the transition was rolled back."""


def _transition_reservation(reservation_id: int, target: str) -> Reservation:
    # Lock order is always reservation, then stock. Sample the application clock
    # only after both waits, so a request queued before expiry may expire instead.
    with transaction.atomic():
        reservation = Reservation.objects.select_for_update().get(pk=reservation_id)
        if reservation.status != Reservation.Status.PENDING:
            return reservation

        stock = Stock.objects.select_for_update().filter(
            product_id=reservation.product_id,
        ).first()
        if stock is None:
            raise ReservationStockError("Stock not found for the reservation.")

        reference_time = timezone.now()
        expired = reservation.expires_at <= reference_time
        if target == Reservation.Status.EXPIRED and not expired:
            return reservation
        final_status = Reservation.Status.EXPIRED if expired else target
        eligible = Reservation.objects.filter(
            pk=reservation.pk, status=Reservation.Status.PENDING,
        )
        if expired:
            eligible = eligible.filter(expires_at__lte=reference_time)
        else:
            eligible = eligible.filter(expires_at__gt=reference_time)
        changed = eligible.update(status=final_status, updated_at=reference_time)
        if changed != 1:
            # Zero rows alone says nothing about the cause. Re-read without
            # touching stock; a still-eligible pending row is an inconsistency.
            reservation.refresh_from_db()
            if reservation.status == Reservation.Status.PENDING:
                if target == Reservation.Status.EXPIRED and reservation.expires_at > reference_time:
                    return reservation
                raise ReservationStockError("Pending reservation transition did not apply.")
            return reservation

        amount = reservation.quantity
        updates = {
            'reserved_quantity': F('reserved_quantity') - amount,
            'updated_at': reference_time,
        }
        if final_status == Reservation.Status.CONFIRMED:
            updates['quantity'] = F('quantity') - amount
        changed = Stock.objects.filter(
            pk=stock.pk,
            reserved_quantity__gte=amount,
            reserved_quantity__lte=F('quantity'),
            quantity__gte=amount,
        ).update(**updates)
        if changed != 1:
            raise ReservationStockError("Stock balance cannot cover the reservation.")
        reservation.refresh_from_db()
        return reservation


def confirm_reservation(reservation_id: int) -> Reservation:
    """Confirm once, or persist expiry and report its actual state as a conflict."""
    reservation = _transition_reservation(reservation_id, Reservation.Status.CONFIRMED)
    # Deliberately outside the transition's atomic block: reporting expiry must
    # not undo the stock release. An enclosing caller transaction still owns commit.
    if reservation.status != Reservation.Status.CONFIRMED:
        raise ReservationConflictError(reservation)
    return reservation


def cancel_reservation(reservation_id: int) -> Reservation:
    """Cancel once before expiry; an expired pending reservation becomes EXPIRED."""
    reservation = _transition_reservation(reservation_id, Reservation.Status.CANCELLED)
    if reservation.status != Reservation.Status.CANCELLED:
        raise ReservationConflictError(reservation)
    return reservation


def expire_reservation(reservation_id: int) -> Reservation:
    """Release a due reservation once; an early call returns unchanged PENDING."""
    reservation = _transition_reservation(reservation_id, Reservation.Status.EXPIRED)
    if reservation.status not in (Reservation.Status.PENDING, Reservation.Status.EXPIRED):
        raise ReservationConflictError(reservation)
    return reservation

@transaction.atomic
def _create_reservation_internal(
    product_id: int, quantity: int, idempotency_key: str
) -> tuple[Reservation, bool]:
    validate_amount(quantity)
    if type(product_id) is not int:
        raise TypeError("Product ID must be an integer.")
    if product_id <= 0:
        raise ValueError("Product ID must be positive.")
    if not isinstance(idempotency_key, str):
        raise TypeError("Idempotency key must be a string.")
    if not idempotency_key.strip() or len(idempotency_key) > 255:
        raise ValueError("Idempotency key must contain 1 to 255 characters and not be blank.")

    existing = Reservation.objects.filter(idempotency_key=idempotency_key).first()
    if existing is not None:
        return (_check_reservation_payload(existing, product_id, quantity), False)

    ttl = settings.RESERVATION_TTL_SECONDS
    if type(ttl) is not int or ttl <= 0:
        raise ValueError("RESERVATION_TTL_SECONDS must be a positive integer.")

    try:
        # Claim the key before touching stock. A duplicate insert waits for the
        # winning transaction; the savepoint keeps this transaction usable.
        with transaction.atomic():
            reservation = Reservation.objects.create(
                product_id=product_id,
                quantity=quantity,
                idempotency_key=idempotency_key,
                status=Reservation.Status.PENDING,
                expires_at=timezone.now() + timedelta(seconds=ttl),
            )
    except IntegrityError:
        existing = Reservation.objects.filter(idempotency_key=idempotency_key).first()
        if existing is None:
            raise
        return (_check_reservation_payload(existing, product_id, quantity), False)

    updated_rows = Stock.objects.alias(
        available_stock=F('quantity') - F('reserved_quantity')
    ).filter(
        product_id=product_id,
        available_stock__gte=quantity,
    ).update(
        reserved_quantity=F('reserved_quantity') + quantity,
        updated_at=timezone.now(),
    )
    if updated_rows == 0:
        if not Stock.objects.filter(product_id=product_id).exists():
            raise Stock.DoesNotExist("Stock not found for the given product_id.")
        raise InsufficientStockError("Insufficient stock available for the requested amount.")
    return (reservation, True)

def create_reservation(
    product_id: int, quantity: int, idempotency_key: str
) -> Reservation:
    """Reserve stock once per global key using PostgreSQL READ COMMITTED."""
    reservation, _ = _create_reservation_internal(product_id, quantity, idempotency_key)
    return reservation

def create_reservation_with_result(
    product_id: int, quantity: int, idempotency_key: str
) -> tuple[Reservation, bool]:
    return _create_reservation_internal(product_id, quantity, idempotency_key)