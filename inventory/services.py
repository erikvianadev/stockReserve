from django.db.models import F
from inventory.dto import StockSummaryDTO
from inventory.models import Stock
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
