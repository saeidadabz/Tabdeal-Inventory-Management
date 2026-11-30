from inventory.models import InventoryTransaction
from inventory.services import change_stock


def increase_stock(**kwargs):
    return change_stock(
        transaction_type=InventoryTransaction.TransactionType.IN, **kwargs
    )


def decrease_stock(**kwargs):
    return change_stock(
        transaction_type=InventoryTransaction.TransactionType.OUT, **kwargs
    )
