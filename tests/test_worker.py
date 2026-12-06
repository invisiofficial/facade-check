from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from facade_check.adapters.sqlite import SqliteInspections
from facade_check.domain.models import ObjectCard, Status
from facade_check.entrypoints.worker import run, worker_lock
from facade_check.settings import Settings


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_second_worker_cannot_recover_an_active_job(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = SqliteInspections(root / 'inspections.sqlite3')
            repo.initialize()
            iid = 'a' * 32
            repo.create(iid, ObjectCard('г. Новосибирск, ул. Лесная, 73', '54:35:101:9', 'II', False))
            self.assertEqual(repo.claim(None), iid)
            with worker_lock(root) as acquired:
                self.assertTrue(acquired)
                with self.assertLogs(level='ERROR'):
                    await run(Settings(root), once=True)
                self.assertEqual(repo.get(iid)['status'], Status.RUNNING)
            await run(Settings(root), once=True)
            self.assertEqual(repo.get(iid)['status'], Status.FAILED)

    def test_worker_lock_is_released_after_exception(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(RuntimeError, 'stop'):
                with worker_lock(root) as acquired:
                    self.assertTrue(acquired)
                    raise RuntimeError('stop')
            with worker_lock(root) as acquired:
                self.assertTrue(acquired)
