from typing import BinaryIO
from uuid import uuid4

from facade_check.application.ports import Artifacts, InspectionRepository
from facade_check.domain.models import ObjectCard


class SubmitInspection:
    def __init__(self, repository: InspectionRepository, artifacts: Artifacts, max_bytes: int):
        self.repository = repository
        self.artifacts = artifacts
        self.max_bytes = max_bytes

    def execute(self, card: ObjectCard, source: BinaryIO, *, owner: str | None = None) -> str:
        if card.package_type != 'full':
            raise ValueError('По Инструкции № 2 принимается полный комплект паспорта.')
        inspection_id = uuid4().hex
        self.artifacts.store_pdf(inspection_id, source, self.max_bytes)
        try:
            self.repository.create(inspection_id, card, owner=owner)
        except Exception:
            self.artifacts.remove(inspection_id)
            raise
        return inspection_id
