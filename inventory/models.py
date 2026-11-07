from decimal import Decimal
from django.db import models
from django.db.models import CheckConstraint, Q, F
from django.core.validators import MinValueValidator
from django.db.models.functions import Length, Trim
from django.db.models.lookups import GreaterThan


class Product(models.Model):
    sku = models.CharField(
        max_length=50,
        unique=True
    )

    name = models.CharField(
        max_length=150,
    )

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.00'))]
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        constraints = [
            CheckConstraint(
                condition=Q(price__gte=0),
                name='inventory_product_price_non_negative'
            ),
            CheckConstraint(
                condition=GreaterThan(Length(Trim("name")), 0),
                name="inventory_product_name_not_blank",
            ),
            CheckConstraint(
                condition=GreaterThan(Length(Trim("sku")), 0),
                name='inventory_product_sku_not_blank'
            )
        ]

class Stock(models.Model):
    product = models.OneToOneField(
        to=Product,
        on_delete=models.CASCADE,
        related_name='stock',
    )
    quantity = models.PositiveIntegerField()
    reserved_quantity = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(
        auto_now_add=True,
    )
    updated_at = models.DateTimeField(
        auto_now=True,
    )

    @property
    def available(self):
        return self.quantity - self.reserved_quantity

    class Meta:
        constraints = [
            CheckConstraint(
                condition=Q(reserved_quantity__lte=F('quantity')),
                name='inventory_stock_reserved_lte_quantity'
            )
        ]