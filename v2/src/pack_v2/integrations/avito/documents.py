"""Original Avito PDF, fetched only from the fixed authenticated API endpoint."""

from pack_v2.integrations.documents import LabelTask

from .reader import AvitoReadAdapter
from .transport import error, task_id


class AvitoLabelAdapter(AvitoReadAdapter):
    def create(self, posting_number, size):
        fresh = self.get_shipment(posting_number)
        if fresh is None or fresh.source_id != posting_number or fresh.state != "awaiting_dispatch":
            raise error("invalid_request")
        return self.http.create_label(posting_number)

    def poll(self, task, posting_number):
        task_id(task)
        self.data = self.http.label(task)
        self.download_token = "avito-original:" + task
        return LabelTask("ready", self.download_token) if self.data else LabelTask("pending")

    def download(self, url):
        if url != getattr(self, "download_token", None) or not getattr(self, "data", None):
            raise error("invalid_request")
        return self.data
