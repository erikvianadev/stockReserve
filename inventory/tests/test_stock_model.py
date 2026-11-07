import pytest
from decimal import Decimal
from django.db import transaction
from inventory.models import Product, Stock
from django.db.utils import IntegrityError

@pytest.mark.django_db
def test_stock_cadastrado_corretamente():
    produto = Product.objects.create(
        sku='PROD-005',
        name='Fone de Ouvido',
        price=Decimal('199.90')
    )

    stock_data = {
        'product': produto,
        'quantity': 10,
        'reserved_quantity': 4
    }

    stock_criado = Stock.objects.create(**stock_data)

    stock_persistido = Stock.objects.get(product=produto)

    assert stock_criado.id == stock_persistido.id
    assert stock_persistido.quantity == stock_data['quantity']
    assert stock_persistido.reserved_quantity == stock_data['reserved_quantity']
    assert stock_persistido.available == 6
    assert stock_persistido.product == produto

@pytest.mark.django_db
def test_stock_nao_permite_reservas_maiores_que_estoque():
    produto = Product.objects.create(
        sku='PROD-006',
        name='Monitor ultra grande 2k',
        price=Decimal('2990.90')
    )

    stock_data = {
        'product': produto,
        'quantity': 5,
        'reserved_quantity': 8,
    }

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Stock.objects.create(**stock_data)

    stock_count = Stock.objects.filter(product=produto).count()

    assert stock_count == 0

@pytest.mark.django_db
def test_stock_nao_permite_duplicidade_por_produto():
    produto = Product.objects.create(
        sku='PROD-007',
        name='Teclado Gamer RGB',
        price=Decimal('499.90')
    )

    stock_data = {
        'product': produto,
        'quantity': 10,
        'reserved_quantity': 2
    }

    Stock.objects.create(**stock_data)

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Stock.objects.create(
                product=produto,
                quantity=50,
                reserved_quantity=0
            )

    stock_persistido = Stock.objects.get(product=produto)

    assert Stock.objects.filter(product=produto).count() == 1
    assert stock_persistido.product == produto
    assert stock_persistido.quantity == 10
    assert stock_persistido.reserved_quantity == 2
    assert stock_persistido.available == 8

@pytest.mark.django_db
def test_stock_reserva_padrao_zero():
    produto = Product.objects.create(
        sku='PROD-008',
        name='Cadeira Gamer',
        price=Decimal('899.90')
    )

    stock_data = {
        'product': produto,
        'quantity': 15
    }

    stock_criado = Stock.objects.create(**stock_data)

    stock_persistido = Stock.objects.get(product=produto)

    assert stock_criado.id == stock_persistido.id
    assert stock_persistido.product == produto
    assert stock_persistido.quantity == 15
    assert stock_persistido.reserved_quantity == 0
    assert stock_persistido.available == 15

@pytest.mark.django_db
@pytest.mark.parametrize(
    'quantity, reserved_quantity', [
    (10, -3),
    (-5, 0),
])
def test_stock_nao_permite_quantidade_negativa(quantity, reserved_quantity):
    produto = Product.objects.create(
        sku='PROD-009',
        name='Placa de Video RTX 4090',
        price=Decimal('14990.90')
    )

    stock_data = {
        'product': produto,
        'quantity': quantity,
        'reserved_quantity': reserved_quantity
    }

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Stock.objects.create(**stock_data)

    stock_count = Stock.objects.filter(product=produto).count()

    assert stock_count == 0

@pytest.mark.django_db
def test_excluir_produto_remove_estoque_associado():
    produto = Product.objects.create(
        sku='PROD-010',
        name='SSD NVMe 1TB',
        price=Decimal('499.90')
    )

    stock_data = {
        'product': produto,
        'quantity': 20,
        'reserved_quantity': 5
    }

    stock_criado = Stock.objects.create(**stock_data)
    stock_id = stock_criado.id

    assert Stock.objects.filter(product=produto).count() == 1
    assert stock_criado.product == produto
    assert stock_criado.quantity == 20
    assert stock_criado.reserved_quantity == 5
    assert stock_criado.available == 15

    produto.delete()

    assert not Stock.objects.filter(id=stock_id).exists()