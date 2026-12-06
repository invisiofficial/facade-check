from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from PIL import Image

from facade_check.adapters.poppler import PopplerPdf
from facade_check.application.ports import PdfReadError


class PopplerPixels:
    def __init__(self, pdf: PopplerPdf, timeout: float = 12):
        self.pdf = pdf
        self.timeout = timeout

    async def sample[T](self, path: Path, page: int,
                        evaluate: Callable[[tuple[int, int], Callable[[tuple[int, int]], tuple[int, int, int]]], T]) -> T:
        with TemporaryDirectory(prefix='facade-pixels-') as directory:
            prefix = Path(directory) / 'page'
            await self.pdf._run_command(['pdftoppm', '-cropbox', '-scale-to', '1800', '-png', '-singlefile',
                                         '-f', str(page), '-l', str(page), str(path), str(prefix)],
                                        time.monotonic() + self.timeout)
            try:
                with Image.open(prefix.with_suffix('.png')) as encoded, encoded.convert('RGB') as raster:
                    return evaluate(raster.size, raster.getpixel)
            except OSError as error:
                raise PdfReadError('Lossless page rendering unavailable') from error
