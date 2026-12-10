"""The web shell reads module-owned counts, never marketplace clients or work queues."""


class Navigation:
    def __init__(self, assembly, orders, returns):
        self.assembly, self.orders, self.returns = assembly, orders, returns

    def counts(self, actor):
        counts = {}
        if actor.can("pack"):
            counts["pack"] = self.assembly.queue_count(actor)
        if actor.can("orders"):
            counts["orders"] = sum(self.orders.shipment_counts(actor).values())
        if actor.can("returns"):
            counts["returns"] = self.returns.pickup_count(actor)
        return counts
