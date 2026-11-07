import pytest
from decimal import Decimal
from django.db import transaction
from inventory.models import Product
from django.core.exceptions import ValidationError
from django.db.utils import IntegrityError


@pytest.mark.django_db
def test_produto_cadastrado_corretamente():
    produto = {
        'sku': 'PROD-001',
        'name': 'Teclado Mecanico',
        'price': Decimal("249.90")
    }

    produto_criado = Product.objects.create(**produto)

    produto_persistido = Product.objects.get(sku=produto['sku'])

    assert produto_criado.id == produto_persistido.id
    assert produto_persistido.id is not None
    assert produto_persistido.sku == produto['sku']
    assert produto_persistido.name == produto['name']
    assert produto_persistido.price == produto['price']

@pytest.mark.django_db
def test_produto_cadastrado_com_nome_vazio():
    produto = {
        'sku': 'PROD-002',
        'name': '',
        'price': Decimal('149.90')
    }

    produto_criado = Product(**produto)

    with pytest.raises(ValidationError) as exec_info:
        produto_criado.full_clean()
    assert 'name' in exec_info.value.message_dict
    
@pytest.mark.django_db
def test_produto_cadastrado_com_preco_negativo():
    produto = {
        'sku': 'PROD-003',
        'name': 'Monitor Oled',
        'price': Decimal('-559.90')
    }

    with pytest.raises(IntegrityError) as exec_info:
        Product.objects.create(**produto)
    assert 'inventory_product_price_non_negative' in str(exec_info.value)

@pytest.mark.django_db
def test_produtos_diferentes_com_sku_iguais():
    produto_1 = {
            'sku': 'PROD-004',
            'name': 'Mouse Gamer',
            'price': Decimal('359.90')
        }

    produto_2 = {
            'sku': 'PROD-004',
            'name': 'PS5 Pro',
            'price': Decimal('5590.90')
        }

    produto_original = Product.objects.create(**produto_1)

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Product.objects.create(**produto_2)

    produto_salvo = Product.objects.get(sku='PROD-004')

    assert Product.objects.filter(sku='PROD-004').count() == 1
    assert produto_original.pk == produto_salvo.pk
