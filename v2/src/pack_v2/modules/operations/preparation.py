"""Native packaging for bulk readiness; physical scanning remains owned by assembly."""

from pack_v2.integrations.public import ReadError, SourceChanged
from pack_v2.shared.errors import Conflict


class Preparation:
    def __init__(self, operations):
        self.o = operations

    def ozon(self, job, source, manifest, plan):
        """Reconcile children after a single durable /ship split intent."""
        targets, groups = plan["targets"], plan["groups"]
        if not targets:
            with self.o.connections.instance_client(source) as client:
                posting = client.posting(manifest.posting_number)
            related = (posting.get("related_postings") or {}).get("related_posting_numbers")
            if (
                not isinstance(related, list)
                or any(not isinstance(v, str) or not v or len(v) > 256 for v in related)
                or len(set(related)) != len(related)
            ):
                raise ReadError("incomplete")
            targets = list(related)
            if len(targets) == len(groups) - 1 and manifest.posting_number not in targets:
                targets.append(manifest.posting_number)
            if len(targets) != len(groups):
                raise ReadError("incomplete")
            plan = {**plan, "targets": targets}
            self.o.write(job, lambda tx, row, *_: setattr(row, "preparation", plan))
        try:
            with self.o.connections.reader_for_sync(source) as reader:
                snapshots = [reader.get_shipment(number) for number in targets]
        except ReadError as error:
            if error.status != 404:
                raise
            self.o.finish(job, "Ozon создаёт новые отправления. Проверяем результат", retry=True)
            return
        if any(s is None for s in snapshots):
            self.o.finish(job, "Ozon создаёт новые отправления. Проверяем результат", retry=True)
            return
        if any(
            s.source != source or s.source_id != number for s, number in zip(snapshots, targets, strict=True)
        ):
            raise SourceChanged("Не подтверждены новые отправления Ozon")
        if any(s.state != "awaiting_dispatch" or s.transition_failed for s in snapshots):
            self.o.finish(job, "Ozon готовит новые отправления. Проверяем результат", retry=True)
            return
        with self.o.connections.instance_client(source) as client:
            proofs = self.o.instances.prove_split(client, plan["evidence"], groups, snapshots)

        def accept(tx, row, actor, source, manifest):
            # Retained parent/children may already have been seen by background sync.
            self.o.guard_mutation(tx, row, manifest)
            children = self.o.orders.packing_confirm_split(
                tx,
                row.shipment_id,
                snapshots,
                {number: proof["mapping"] for number, proof in proofs.items()},
                source,
            )
            self.o.instances.accept_split(tx, children, proofs, source)
            self.o.documents.invalidate(tx, row.shipment_id)
            for child, *_ in children:
                self.o.documents.request(tx, source, child.id, retry=True)
            self.o._success(tx, job, row)

        self.o.write(job, accept)

    def yandex(self, job, source, manifest, fresh, plan):
        """One box per unit; never overwrite supplemental data or an existing partial layout."""
        native = fresh.posting["yandex"]
        if native["status"] != "PROCESSING" or native["substatus"] != "STARTED":
            raise SourceChanged("Статус Яндекс Маркета изменился. Обновите заказы")
        if not plan:
            self.o.instances.bulk_plain(fresh)
            if any("partialCount" in e for b in native["boxes"] for e in b["items"]):
                raise Conflict("В заказе есть многоместный товар. Проверьте грузоместа в окне сборки")
            if not 2 <= sum(p["quantity"] for p in fresh.products) <= 100:
                raise Conflict("Можно автоматически разделить от двух до ста единиц товара")
            boxes = [
                {"items": [{"id": int(p["product_id"]), "fullCount": 1}]}
                for p in sorted(fresh.products, key=lambda p: int(p["product_id"]))
                for _ in range(p["quantity"])
            ]
            plan = {
                "kind": "yandex",
                "boxes": boxes,
                "campaign_id": native["campaign_id"],
                "data_digest": native["data_digest"],
                "write_started": False,
            }
        if native["campaign_id"] != plan["campaign_id"] or native["data_digest"] != plan["data_digest"]:
            raise SourceChanged("Данные экземпляров Яндекс Маркета изменились. Откройте сборку")
        if self.o.instances.bulk_boxes_match(fresh, plan):
            return True
        if not plan["write_started"]:
            with self.o.connections.instance_client(source) as client:
                checked = self.o.instances.bulk_preflight(client, manifest)
                if (
                    checked.posting["yandex"]["data_digest"] != plan["data_digest"]
                    or checked.posting["yandex"]["layout_digest"] != native["layout_digest"]
                    or checked.posting["yandex"]["status"] != "PROCESSING"
                    or checked.posting["yandex"]["substatus"] != "STARTED"
                ):
                    raise SourceChanged("Яндекс Маркет изменил грузоместа. Повторите сверку")
                plan = {**plan, "write_started": True}

                def intent(tx, row, actor, source, manifest):
                    self.o.guard_mutation(tx, row, manifest)
                    self.o.instances.bulk_guard_plain(tx, manifest)
                    row.preparation = plan

                self.o.write(job, intent)
                try:
                    client.submit({"posting_number": manifest.posting_number, **plan})
                except ReadError as error:
                    if error.status is not None and 400 <= error.status < 500:
                        self.o.write(job, lambda tx, row, *_: setattr(row, "preparation", {}))
                    raise
        self.o.finish(job, "Яндекс Маркет сохраняет грузоместа. Проверяем результат", retry=True)
        return False
