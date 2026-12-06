import argparse
import asyncio
from contextlib import contextmanager
import fcntl
import logging
from pathlib import Path
import signal

import httpx

from facade_check.adapters.files import LocalArtifacts
from facade_check.adapters.poppler import PopplerPdf
from facade_check.adapters.ocr import TesseractOcr
from facade_check.adapters.pdf_metadata import PopplerMetadata
from facade_check.adapters.sqlite import SqliteInspections
from facade_check.adapters.vision import OpenAIVision
from facade_check.application.inspection import RunInspection
from facade_check.settings import Settings


@contextmanager
def worker_lock(data_dir: Path):
    """Keep restart recovery from touching another worker's active inspection."""
    data_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (data_dir / 'worker.lock').open('a+b') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            # Closing the descriptor releases the lock even after a crash.
            yield True


async def run(settings: Settings, once: bool = False) -> None:
    with worker_lock(settings.data_dir) as acquired:
        if not acquired:
            logging.error('Another worker already owns the inspection data directory.')
            return
        await _run_locked(settings, once)


async def _run_locked(settings: Settings, once: bool) -> None:
    repository = SqliteInspections(settings.data_dir / 'inspections.sqlite3')
    repository.initialize()
    repository.recover_interrupted()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    signals = (signal.SIGINT, signal.SIGTERM)
    installed = []
    try:
        for sig in signals:
            loop.add_signal_handler(sig, stop.set)
            installed.append(sig)
        await _process_queue(settings, repository, stop, once)
    finally:
        for sig in installed:
            loop.remove_signal_handler(sig)


async def _process_queue(settings: Settings, repository: SqliteInspections, stop: asyncio.Event, once: bool) -> None:
    async with httpx.AsyncClient(timeout=httpx.Timeout(12, read=18), follow_redirects=False) as client:
        vision = (OpenAIVision(client, settings.llm_base_url, settings.llm_model, settings.llm_api_key,
                             json_mode=settings.llm_json_mode)
                  if settings.llm_enabled else None)
        pdf = PopplerPdf(timeout=38)
        runner = RunInspection(repository, LocalArtifacts(settings.data_dir / 'files'), pdf,
                               vision, deadline=settings.job_seconds,
                               ocr=TesseractOcr(timeout=12, render_scale_to=2000, min_confidence=55),
                               metadata=PopplerMetadata(pdf_runner=pdf))
        while not stop.is_set():
            inspection_id = repository.claim(settings.llm_model if vision else None)
            if inspection_id is not None:
                logging.info('Processing inspection %s', inspection_id)
                await runner.execute(inspection_id)
            if once:
                break
            if inspection_id is None:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=.5)
                except TimeoutError:
                    pass


def main() -> None:
    cli = argparse.ArgumentParser()
    cli.add_argument('--once', action='store_true', help='Process at most one waiting inspection.')
    args = cli.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    asyncio.run(run(Settings.from_env(), once=args.once))


if __name__ == '__main__':
    main()
