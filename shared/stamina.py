"""One hamburger per verified input; the UI supplies its global daily policy."""
from dataclasses import asdict, dataclass


class RefillError(RuntimeError):
    pass


@dataclass(frozen=True)
class StaminaMenu:
    stamina: int | None
    inventory: int
    quantity: int
    item: str
    extra_resource: bool = False
    gain: int = 50


class StaminaService:
    def __init__(self, ledger, enabled=False):
        self.ledger, self.enabled = ledger, enabled

    def replenish(self, port, context, required_stamina, quantity=1, *, requested=False):
        if not self.enabled:
            raise RefillError("auto_refill_disabled")
        port.guard()
        before = port.read_stamina_menu()
        if not isinstance(before, StaminaMenu) or before.item != "hamburger" or before.quantity != 1 or before.extra_resource:
            raise RefillError("unverified_hamburger_quantity_one")
        if type(quantity) is not int or not 1 <= quantity <= 10:
            raise RefillError('invalid_refill_quantity')
        if before.inventory < quantity:
            raise RefillError("hamburger_inventory_empty")
        if before.gain <= 0 or (not requested and (required_stamina <= 0 or before.stamina >= required_stamina)):
            raise RefillError("refill_not_necessary_or_gain_unreadable")
        for index in range(quantity):
            port.guard()
            if index:
                before=port.read_stamina_menu()
                if before != after or before.quantity != 1 or before.extra_resource:
                    raise RefillError('hamburger_batch_context_changed_no_retry')
            proof = getattr(port, 'evidence', None)
            extra = dict(evidence=proof) if proof else {}
            reservation = self.ledger.reserve("hamburger", context=context, before=asdict(before), **extra)
            port.guard()
            port.use_one_hamburger()
            # Unknown outcomes retain the durable reservation across restarts.
            after = port.read_stamina_menu()
            if (not isinstance(after, StaminaMenu) or after.item != "hamburger" or after.extra_resource or after.quantity!=1 or after.gain!=before.gain
                    or after.inventory != before.inventory - 1):
                raise RefillError("hamburger_effect_unverified_no_retry")
            proof = getattr(port, 'evidence', None)
            self.ledger.verify(reservation, after=asdict(after), **(dict(evidence=proof) if proof else {}))
        port.close_stamina_menu()
        return after
