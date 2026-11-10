import pytest
from dataclasses import FrozenInstanceError
from unittest.mock import patch
from datetime import timedelta

from inventory.models import Stock, Product
from inventory.dto import StockSummaryDTO
from inventory.services import InsufficientStockError, add_stock, get_stock_summary, remove_stock
from decimal import Decimal
from django.db import connections

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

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

@pytest.mark.django_db
def test_remove_stock_decreases_quantity():
    product = Product.objects.create(
        sku='PROD-009',
        name='Cadeira Gamer',
        price=Decimal('999.90')
    )

    stock_data = {
        'product': product,
        'quantity': 20,
        'reserved_quantity': 8
    }

    stock = Stock.objects.create(**stock_data)

    date_before = stock.updated_at
    expected_time = date_before + timedelta(seconds=1)

    with patch('inventory.services.timezone.now', return_value=expected_time):
        result = remove_stock(product_id=product.id, amount=5)

    assert result is None

    stock.refresh_from_db()

    assert stock.updated_at == expected_time
    assert stock.quantity == 15
    assert stock.reserved_quantity == 8
    assert stock.available == 7
    assert stock.product == product

@pytest.mark.django_db
def test_remove_stock_exactly_available():
    product = Product.objects.create(
        sku='PROD-010', name='Produto limite', price=Decimal('99.90')
    )
    stock = Stock.objects.create(product=product, quantity=20, reserved_quantity=8)
    expected_time = stock.updated_at + timedelta(seconds=1)

    with patch('inventory.services.timezone.now', return_value=expected_time):
        result = remove_stock(product_id=product.id, amount=12)

    stock.refresh_from_db()

    assert result is None
    assert stock.quantity == 8
    assert stock.reserved_quantity == 8
    assert stock.available == 0
    assert stock.product_id == product.id
    assert stock.updated_at == expected_time


@pytest.mark.django_db
def test_remove_stock_insufficient_stock_preserves_state():
    product = Product.objects.create(
        sku='PROD-011', name='Produto insuficiente', price=Decimal('99.90')
    )
    stock = Stock.objects.create(product=product, quantity=20, reserved_quantity=8)
    date_before = stock.updated_at
    expected_time = date_before + timedelta(seconds=1)

    with patch('inventory.services.timezone.now', return_value=expected_time):
        with pytest.raises(InsufficientStockError):
            remove_stock(product_id=product.id, amount=13)

    stock.refresh_from_db()

    assert stock.quantity == 20
    assert stock.reserved_quantity == 8
    assert stock.available == 12
    assert stock.product_id == product.id
    assert stock.updated_at == date_before


@pytest.mark.django_db
@pytest.mark.parametrize(
    'amount, expected_exception',
    [
        (0, ValueError),
        (-5, ValueError),
        ('5', TypeError),
        (True, TypeError),
        (False, TypeError),
        (2.5, TypeError),
        (Decimal('2'), TypeError),
        (None, TypeError),
    ],
)
def test_remove_stock_invalid_amount_preserves_state(amount, expected_exception):
    product = Product.objects.create(
        sku='PROD-012', name='Produto validacao', price=Decimal('99.90')
    )
    stock = Stock.objects.create(product=product, quantity=20, reserved_quantity=8)
    date_before = stock.updated_at
    expected_time = date_before + timedelta(seconds=1)

    with patch('inventory.services.timezone.now', return_value=expected_time):
        with pytest.raises(expected_exception):
            remove_stock(product_id=product.id, amount=amount)

    stock.refresh_from_db()

    assert stock.quantity == 20
    assert stock.reserved_quantity == 8
    assert stock.available == 12
    assert stock.product_id == product.id
    assert stock.updated_at == date_before


@pytest.mark.django_db
def test_remove_stock_without_existing_stock():
    product = Product.objects.create(
        sku='PROD-013', name='Produto sem estoque', price=Decimal('99.90')
    )
    assert not Stock.objects.filter(product=product).exists()

    with pytest.raises(Stock.DoesNotExist):
        remove_stock(product_id=product.id, amount=1)

    assert not Stock.objects.filter(product=product).exists()


def run_remove_stock(product_id: int, amount: int, barrier: Barrier):
    try:
        barrier.wait(timeout=10)
        return remove_stock(product_id=product_id, amount=amount)
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
def test_remove_stock_concurrent_updates_respect_available_stock():
    assert connections['default'].vendor == 'postgresql', 'This test requires PostgreSQL.'
    product = Product.objects.create(
        sku='PROD-014', name='Produto concorrencia', price=Decimal('99.90')
    )
    stock = Stock.objects.create(product=product, quantity=20, reserved_quantity=8)
    barrier = Barrier(2)
    successes = 0
    insufficient_stock_errors = 0

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(run_remove_stock, product.id, 8, barrier)
            for _ in range(2)
        ]
        for future in futures:
            try:
                result = future.result(timeout=15)
            except InsufficientStockError:
                insufficient_stock_errors += 1
            else:
                assert result is None
                successes += 1

    stock.refresh_from_db()

    assert successes == 1
    assert insufficient_stock_errors == 1
    assert stock.quantity == 12
    assert stock.reserved_quantity == 8
    assert stock.available == 4
    assert stock.product_id == product.id


@pytest.mark.django_db
@pytest.mark.parametrize('quantity, reserved_quantity', [(20, 8), (20, 20)])
def test_get_stock_summary_returns_typed_snapshot(quantity, reserved_quantity):
    product = Product.objects.create(
        sku='PROD-015', name='Produto resumo', price=Decimal('99.90')
    )
    Stock.objects.create(
        product=product, quantity=quantity, reserved_quantity=reserved_quantity
    )

    result = get_stock_summary(product_id=product.id)

    assert isinstance(result, StockSummaryDTO)
    assert result.product_id == product.id
    assert result.quantity == quantity
    assert result.reserved_quantity == reserved_quantity
    assert result.available == quantity - reserved_quantity


@pytest.mark.django_db
def test_get_stock_summary_without_existing_stock():
    product = Product.objects.create(
        sku='PROD-016', name='Produto sem resumo', price=Decimal('99.90')
    )

    with pytest.raises(Stock.DoesNotExist):
        get_stock_summary(product_id=product.id)

    assert not Stock.objects.filter(product=product).exists()


@pytest.mark.django_db
def test_get_stock_summary_preserves_database_state():
    product = Product.objects.create(
        sku='PROD-017', name='Produto consulta', price=Decimal('99.90')
    )
    stock = Stock.objects.create(product=product, quantity=20, reserved_quantity=8)
    stocks_before = list(Stock.objects.order_by('pk').values())
    products_before = list(Product.objects.order_by('pk').values())
    expected_time = stock.updated_at + timedelta(seconds=1)

    with patch('inventory.services.timezone.now', return_value=expected_time):
        get_stock_summary(product_id=product.id)

    assert list(Stock.objects.order_by('pk').values()) == stocks_before
    assert list(Product.objects.order_by('pk').values()) == products_before


@pytest.mark.parametrize('attribute', ['product_id', 'quantity', 'reserved_quantity'])
def test_stock_summary_dto_is_immutable(attribute):
    summary = StockSummaryDTO(product_id=1, quantity=20, reserved_quantity=8)

    with pytest.raises(FrozenInstanceError):
        setattr(summary, attribute, 99)


@pytest.mark.django_db
def test_get_stock_summary_is_independent_of_later_stock_changes():
    product = Product.objects.create(
        sku='PROD-018', name='Produto snapshot', price=Decimal('99.90')
    )
    Stock.objects.create(product=product, quantity=20, reserved_quantity=8)
    summary = get_stock_summary(product_id=product.id)

    Stock.objects.filter(product=product).update(quantity=30, reserved_quantity=10)

    assert summary.product_id == product.id
    assert summary.quantity == 20
    assert summary.reserved_quantity == 8
    assert summary.available == 12
