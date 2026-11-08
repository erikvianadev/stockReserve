import pytest
from unittest.mock import patch
from datetime import timedelta

from inventory.models import Stock, Product
from inventory.services import add_stock
from decimal import Decimal
from django.db import connections

from concurrent.futures import ThreadPoolExecutor

def run_add_stock(product_id: int, amount: int):
    try:
        return add_stock(product_id=product_id, amount=amount)
    finally:
        connections.close_all()

@pytest.mark.django_db
def test_add_stock_increases_quantity():
    product = Product.objects.create(
        sku='PROD-005',
        name='Fone de Ouvido',
        price=Decimal('199.90')
    )

    stock_data = {
        'product': product,
        'quantity': 10,
        'reserved_quantity': 4
    }

    stock = Stock.objects.create(**stock_data)

    date_before = stock.updated_at
    expected_time = date_before + timedelta(seconds=1)

    with patch('inventory.services.timezone.now', return_value=expected_time):
        result = add_stock(product_id=product.id, amount=5)

    assert result is None

    stock.refresh_from_db()

    assert stock.updated_at == expected_time
    assert stock.quantity == 15
    assert stock.reserved_quantity == 4
    assert stock.available == 11
    assert stock.product == product

@pytest.mark.django_db
@pytest.mark.parametrize(
    "amount, expected_exception",
    [
        (0, ValueError),
        (-5, ValueError),
        ("5", TypeError),
        (True, TypeError),
        (False, TypeError),
        (2.5, TypeError),
    ]
)
def test_add_stock_invalid_amount(amount, expected_exception):
    product = Product.objects.create(
        sku='PROD-006',
        name='Monitor ultra grande 2k',
        price=Decimal('2990.90')
    )

    stock_data = {
        'product': product,
        'quantity': 10,
        'reserved_quantity': 4
    }

    stock = Stock.objects.create(**stock_data)

    date_before = stock.updated_at

    with pytest.raises(expected_exception):
        add_stock(product_id=product.id, amount=amount)

    stock.refresh_from_db()

    assert stock.quantity == 10
    assert stock.reserved_quantity == 4
    assert stock.available == 6
    assert stock.product == product
    assert stock.updated_at == date_before

@pytest.mark.django_db
def test_add_stock_without_existing_stock():
    product = Product.objects.create(
        sku='PROD-007',
        name='Teclado Gamer RGB',
        price=Decimal('499.90')
    )

    assert not Stock.objects.filter(product=product).exists()

    with pytest.raises(Stock.DoesNotExist):
        add_stock(product_id=product.id, amount=5)

    assert not Stock.objects.filter(product=product).exists()

@pytest.mark.django_db(transaction=True)
def test_add_stock_concurrent_updates():
    product = Product.objects.create(
        sku='PROD-008',
        name='Mouse Gamer RGB',
        price=Decimal('299.90')
    )

    stock_data = {
        'product': product,
        'quantity': 10,
        'reserved_quantity': 4
    }

    stock = Stock.objects.create(**stock_data)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(run_add_stock, product_id=product.id, amount=5),
            executor.submit(run_add_stock, product_id=product.id, amount=7),
        ]

        for future in futures:
            future.result()

    stock.refresh_from_db()

    assert stock.quantity == 22
    assert stock.reserved_quantity == 4
    assert stock.available == 18
    assert stock.product == product