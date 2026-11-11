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


@transaction.atomic
def create_reservation(
    product_id: int, quantity: int, idempotency_key: str
) -> Reservation:
    """Reserve stock once per global key using PostgreSQL READ COMMITTED."""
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
        return _check_reservation_payload(existing, product_id, quantity)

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
        return _check_reservation_payload(existing, product_id, quantity)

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
    return reservation
