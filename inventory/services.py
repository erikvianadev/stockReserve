from django.db.models import F
from inventory.models import Stock
from django.utils import timezone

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
