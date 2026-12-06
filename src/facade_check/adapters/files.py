from pathlib import Path
import re
from shutil import rmtree
from typing import BinaryIO

from facade_check.application.ports import BadUpload, UploadTooLarge


class LocalArtifacts:
    def __init__(self, directory: Path):
        self.directory = directory

    def _job_dir(self, inspection_id: str) -> Path:
        if re.fullmatch(r'[0-9a-f]{32}', inspection_id) is None:
            raise ValueError('Invalid inspection ID')
        return self.directory / inspection_id

    def store_pdf(self, inspection_id: str, source: BinaryIO, limit: int) -> None:
        initial = source.read(1024)
        if b'%PDF-' not in initial:
            raise BadUpload('Файл не похож на PDF.')
        path = self.pdf_path(inspection_id)
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=False)
        try:
            total = 0
            with path.open('xb') as destination:
                chunk = initial
                while chunk:
                    total += len(chunk)
                    if total > limit:
                        raise UploadTooLarge('Превышен допустимый размер PDF.')
                    destination.write(chunk)
                    chunk = source.read(1024 * 1024)
        except Exception:
            self.remove(inspection_id)
            raise

    def remove(self, inspection_id: str) -> None:
        rmtree(self._job_dir(inspection_id), ignore_errors=True)

    def pdf_path(self, inspection_id: str) -> Path:
        return self._job_dir(inspection_id) / 'passport.pdf'

    def preview_path(self, inspection_id: str, page: int) -> Path:
        return self._job_dir(inspection_id) / f'page-{page:d}.jpg'
