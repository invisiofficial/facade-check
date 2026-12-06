from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from PIL import Image

from facade_check.domain.models import PageFacts, PageText, Word


def _one(words: list[Word], label: str) -> Word | None:
    matches = [w for w in words if w.text.casefold().strip('.:') == label]
    return matches[0] if len(matches) == 1 else None


def _stamp_box(text: PageText) -> tuple[float, float, float, float] | None:
    words = [w for w in text.words if w.x0 >= text.width * .46 and w.y0 >= text.height * .83]
    performed, checked, signature, date = (_one(words, label) for label in ('выполнил', 'проверил', 'подпись', 'дата'))
    if performed is None or checked is None or signature is None or date is None:
        return None
    if not (signature.y0 < performed.y0 < checked.y0 and
            max(performed.x1, checked.x1) < signature.x0 < date.x0 and
            abs(date.y0 - signature.y0) <= text.height * .01 and
            abs(performed.x0 - checked.x0) <= text.width * .025 and
            checked.y1 - signature.y0 < text.height * .12):
        return None
    return (min(performed.x0, checked.x0) - text.width * .012, signature.y0 - text.height * .012,
            date.x1 + text.width * .023, checked.y1 + text.height * .012)


def _plan_box(text: PageText) -> tuple[float, float, float, float] | None:
    words = [w for w in text.words if w.x0 >= text.width * .48]
    title = [w for w in words if w.y0 < text.height * .20 and
             re.fullmatch(r'ситуационн\w*', w.text, re.I) and
             any(p is not w and p.x0 >= w.x1 and p.x0 - w.x1 < text.width * .025 and
                 abs(p.y0 - w.y0) <= max(2, (w.y1 - w.y0) * .35) and
                 re.fullmatch(r'(?:план(?:[-–—]схема)?|схема)[:.]?', p.text, re.I) for p in words)]
    # Trim below the plan only where the next panel is independently identified.
    below = [w for w in words if text.height * .25 < w.y0 < text.height * .68 and
             w.text.casefold() == 'план' and
             any(re.match(r'координационн', p.text, re.I) and 0 <= p.x0 - w.x1 < text.width * .025 and
                 abs(p.y0 - w.y0) <= max(2, (w.y1 - w.y0) * .35) for p in words)]
    if (len(title) != 1 or len(below) != 1 or
            abs(title[0].x0 - below[0].x0) > text.width * .055):
        return None
    # Include the entire right-hand panel width, even when its labels are indented.
    left = min(text.width * .48, min(title[0].x0, below[0].x0) - text.width * .09)
    return (left, 0, text.width, below[0].y0)


def _prepare(preview: Path, output: Path, page: PageFacts, rule_id: str) -> Path:
    text = page.text
    box = None
    if text and text.source == 'pdf_text' and text.width > 0 and text.height > 0:
        if rule_id == 'situation_outline':
            box = _plan_box(text)
        elif rule_id == 'stamp_signatures':
            box = _stamp_box(text)
    photo = page.sheet == 18 and rule_id == 'sheet_picture_fields'
    if not (box or photo):
        return preview
    try:
        with Image.open(preview) as image:
            w, h = image.size
            if not (0 < w * h <= 12_000_000):
                return preview
            if box is not None and abs((w / h) / (text.width / text.height) - 1) <= .02:
                x0, y0, x1, y1 = box
                bounds = (max(0, int(x0 * w / text.width)), max(0, int(y0 * h / text.height)),
                          min(w, round(x1 * w / text.width)), min(h, round(y1 * h / text.height)))
                if bounds[2] - bounds[0] >= 100 and bounds[3] - bounds[1] >= 36:
                    with image.crop(bounds) as region:
                        region.save(output, 'JPEG', quality=90)
                    return output
            if photo and max(w, h) > 1400:
                # Preserve the entire page: a photo or caption may overlap the height of the stamp.
                image.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
                image.save(output, 'JPEG', quality=76)
                if output.stat().st_size < preview.stat().st_size:
                    return output
    except (OSError, ValueError, Image.DecompressionBombError):
        pass
    return preview


@contextmanager
def model_input(preview: Path, page: PageFacts, rule_id: str) -> Iterator[Path]:
    if not (rule_id in {'situation_outline', 'stamp_signatures'} or
            rule_id == 'sheet_picture_fields' and page.sheet == 18):
        yield preview
        return
    try:
        directory = TemporaryDirectory(prefix='facade-vision-', ignore_cleanup_errors=True)
    except OSError:
        yield preview
        return
    with directory as tmp:
        yield _prepare(preview, Path(tmp) / 'input.jpg', page, rule_id)
