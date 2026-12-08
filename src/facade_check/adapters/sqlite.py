from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
import json
from pathlib import Path
import sqlite3

from facade_check.application.ports import InspectionConflict, InspectionNotFound
from facade_check.domain.models import Decision, ObjectCard, Outcome, PageFacts, RuleResult, Status
from facade_check.domain.review import draft_verdict
from facade_check.rules.catalog import CATALOG, RULESET_VERSION
from facade_check.rules.coverage import complete_instruction_coverage

_INSPECTION_FIELDS = (
    'id', 'card', 'created_at', 'status', 'phase', 'ruleset_version', 'started_at', 'finished_at',
    'error', 'vision_model', 'pages', 'results', 'reviews', 'verdict', 'finalized_at',
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _sheet_order(value: int | str | None) -> tuple[int, str]:
    prefix, _, suffix = str(value or 0).partition('.')
    return int(prefix), suffix


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class SqliteInspections:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            yield db

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with self._connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS inspections (
                    id TEXT PRIMARY KEY, card TEXT NOT NULL, created_at TEXT NOT NULL,
                    status TEXT NOT NULL, phase TEXT NOT NULL, ruleset_version TEXT NOT NULL,
                    started_at TEXT, finished_at TEXT, error TEXT, vision_model TEXT,
                    pages TEXT NOT NULL DEFAULT '[]', results TEXT NOT NULL DEFAULT '[]',
                    reviews TEXT NOT NULL DEFAULT '{}', verdict TEXT, finalized_at TEXT
                );
                CREATE INDEX IF NOT EXISTS queue_order ON inspections(status, created_at);
            ''')
        with self._write() as db:
            if not any(row['name'] == 'owner' for row in db.execute('PRAGMA table_info(inspections)')):
                db.execute('ALTER TABLE inspections ADD COLUMN owner TEXT')
            db.execute('''CREATE TABLE IF NOT EXISTS kappa_exports (
                inspection_id TEXT NOT NULL, gateway TEXT NOT NULL, dataset_id INTEGER NOT NULL,
                entity_id TEXT, PRIMARY KEY (inspection_id, gateway, dataset_id)
            )''')

    def create(self, inspection_id: str, card: ObjectCard, *, owner: str | None = None) -> None:
        with self._connect() as db:
            db.execute('''INSERT INTO inspections(id, card, created_at, status, phase, ruleset_version, owner)
                          VALUES(?, ?, ?, ?, ?, ?, ?)''',
                       (inspection_id, _json(asdict(card)), _now(), Status.QUEUED,
                        'Ожидает обработки', RULESET_VERSION, owner))

    @staticmethod
    def _get(db: sqlite3.Connection, inspection_id: str) -> dict:
        row = db.execute('SELECT * FROM inspections WHERE id = ?', (inspection_id,)).fetchone()
        if row is None:
            raise InspectionNotFound('Проверка не найдена.')
        # Project the current fields so extra columns from an older database never leak into reports/API.
        item = {key: row[key] for key in _INSPECTION_FIELDS}
        for key in ('card', 'pages', 'results', 'reviews'):
            item[key] = json.loads(item[key])
        # Keep the reason visible for historical refusals; new ones cannot be issued.
        if item['verdict'] == 'refusal' and 'refusal' in row.keys() and row['refusal']:
            item['refusal'] = json.loads(row['refusal'])
        item['duration_seconds'] = None
        if item['finished_at'] is not None:
            finished = datetime.fromisoformat(item['finished_at'])
            created = datetime.fromisoformat(item['created_at'])
            started = datetime.fromisoformat(item['started_at']) if item['started_at'] else created
            item['duration_seconds'] = round((finished - started).total_seconds(), 2)
            item['queue_seconds'] = round((started - created).total_seconds(), 2)
        item['results'].sort(key=lambda result: (
            result['rule_id'], (result['evidence'] or {}).get('page') or 0,
            _sheet_order((result['evidence'] or {}).get('sheet')),
        ))
        return item

    def get(self, inspection_id: str) -> dict:
        with self._connect() as db:
            return self._get(db, inspection_id)

    def get_for_owner(self, inspection_id: str, owner: str | None) -> dict:
        with self._connect() as db:
            if db.execute('SELECT 1 FROM inspections WHERE id=? AND owner IS ?',
                          (inspection_id, owner)).fetchone() is None:
                raise InspectionNotFound('Проверка не найдена.')
            return self._get(db, inspection_id)

    def kappa_export(self, inspection_id: str, gateway: str, dataset_id: int) -> tuple[bool, str | None]:
        with self._connect() as db:
            row = db.execute('SELECT entity_id FROM kappa_exports WHERE inspection_id=? AND gateway=? AND dataset_id=?',
                             (inspection_id, gateway, dataset_id)).fetchone()
            return (False, None) if row is None else (True, row['entity_id'])

    def reserve_kappa_export(self, inspection_id: str, gateway: str, dataset_id: int) -> bool:
        with self._write() as db:
            return db.execute('INSERT OR IGNORE INTO kappa_exports VALUES(?, ?, ?, NULL)',
                              (inspection_id, gateway, dataset_id)).rowcount == 1

    def release_kappa_export(self, inspection_id: str, gateway: str, dataset_id: int) -> None:
        with self._write() as db:
            db.execute('DELETE FROM kappa_exports WHERE inspection_id=? AND gateway=? AND dataset_id=? AND entity_id IS NULL',
                       (inspection_id, gateway, dataset_id))

    def complete_kappa_export(self, inspection_id: str, gateway: str, dataset_id: int, entity_id: str) -> None:
        with self._write() as db:
            db.execute('UPDATE kappa_exports SET entity_id=? WHERE inspection_id=? AND gateway=? AND dataset_id=? AND entity_id IS NULL',
                       (entity_id, inspection_id, gateway, dataset_id))

    def claim(self, vision_model: str | None) -> str | None:
        with self._write() as db:
            row = db.execute('SELECT id FROM inspections WHERE status = ? ORDER BY created_at LIMIT 1',
                             (Status.QUEUED,)).fetchone()
            if row is None:
                return None
            db.execute('UPDATE inspections SET status=?, started_at=?, phase=?, vision_model=?, ruleset_version=? WHERE id=?',
                       (Status.RUNNING, _now(), 'Чтение PDF', vision_model, RULESET_VERSION, row['id']))
            return row['id']

    def recover_interrupted(self) -> None:
        with self._connect() as db:
            db.execute('''UPDATE inspections SET status=CASE WHEN pages='[]' THEN ? ELSE ? END,
                          finished_at=?, phase=?, error=? WHERE status=?''',
                       (Status.FAILED, Status.PARTIAL, _now(), 'Обработка прервана',
                        'Воркер был перезапущен. Для полного прогона загрузите файл повторно.', Status.RUNNING))

    def phase(self, inspection_id: str, message: str) -> None:
        with self._connect() as db:
            db.execute('UPDATE inspections SET phase=? WHERE id=?', (message, inspection_id))

    def save_pages(self, inspection_id: str, pages: list[PageFacts]) -> None:
        payload = [{**asdict(page.geometry), 'sheet': page.sheet, 'kind': page.kind,
                    'text_source': page.text.source if page.text and page.text.words else None} for page in pages]
        with self._connect() as db:
            db.execute('UPDATE inspections SET pages=? WHERE id=?', (_json(payload), inspection_id))

    def append_results(self, inspection_id: str, results: list[RuleResult]) -> None:
        if not results:
            return
        with self._write() as db:
            row = db.execute('SELECT results FROM inspections WHERE id=?', (inspection_id,)).fetchone()
            if row is None:
                raise InspectionNotFound('Проверка не найдена.')
            payload = json.loads(row['results']) + [asdict(result) for result in results]
            db.execute('UPDATE inspections SET results=? WHERE id=?', (_json(payload), inspection_id))

    def finish(self, inspection_id: str, status: Status, error: str | None = None) -> None:
        phases = {Status.COMPLETED: 'Отчёт готов', Status.PARTIAL: 'Часть проверок не выполнена',
                  Status.FAILED: 'Не удалось обработать PDF'}
        with self._connect() as db:
            db.execute('UPDATE inspections SET status=?, phase=?, finished_at=?, error=? WHERE id=?',
                       (status, phases[status], _now(), error, inspection_id))

    @staticmethod
    def _ensure_reviewable(item: dict) -> None:
        if item['status'] not in (Status.COMPLETED, Status.PARTIAL) or item['finalized_at']:
            raise InspectionConflict('Проверка ещё не готова или заключение уже зафиксировано.')

    def review(self, inspection_id: str, result_id: str, decision: Decision, reason: str) -> None:
        reason = reason.strip()
        if not 1 <= len(reason) <= 1000:
            raise ValueError('Укажите обоснование от 1 до 1000 символов.')
        with self._write() as db:
            item = self._get(db, inspection_id)
            self._ensure_reviewable(item)
            if not any(result['id'] == result_id and result['outcome'] == Outcome.FINDING
                       for result in item['results']):
                raise InspectionNotFound('Замечание не найдено.')
            item['reviews'][result_id] = {'decision': decision, 'reason': reason}
            db.execute('UPDATE inspections SET reviews=? WHERE id=?', (_json(item['reviews']), inspection_id))

    def finalize(self, inspection_id: str) -> None:
        with self._write() as db:
            item = self._get(db, inspection_id)
            if item['finalized_at']:
                return
            self._ensure_reviewable(item)
            findings = [result for result in item['results'] if result['outcome'] == Outcome.FINDING]
            if any(result['id'] not in item['reviews'] for result in findings):
                raise InspectionConflict('Подтвердите или отклоните все замечания.')
            groups = {CATALOG[result['rule_id']].group for result in findings
                      if item['reviews'][result['id']]['decision'] == Decision.CONFIRMED}
            unchecked = (not complete_instruction_coverage(item['ruleset_version'])
                         or any(result['outcome'] == Outcome.NOT_CHECKED for result in item['results']))
            verdict = draft_verdict(Status(item['status']), groups, unchecked)
            db.execute('UPDATE inspections SET verdict=?, finalized_at=? WHERE id=?',
                       (verdict, _now(), inspection_id))
