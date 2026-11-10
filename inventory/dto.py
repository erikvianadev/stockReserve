from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class StockSummaryDTO:
    product_id: int
    quantity: int
    reserved_quantity: int

    @property
    def available(self) -> int:
        return self.quantity - self.reserved_quantity
