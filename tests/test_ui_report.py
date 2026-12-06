from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient

from facade_check.adapters.files import LocalArtifacts
from facade_check.adapters.sqlite import SqliteInspections
from facade_check.domain.models import (
    Evidence,
    ObjectCard,
    Outcome,
    PageFacts,
    PageGeometry,
    RuleResult,
    Status,
)
from facade_check.entrypoints.web import create_app
from facade_check.settings import Settings

_STATIC_DIR = Path(__file__).resolve().parents[1] / 'src' / 'facade_check' / 'entrypoints' / 'static'


class UiReportTests(unittest.TestCase):
    def _setup_app(self, tmp_dir: str):
        settings = Settings(data_dir=Path(tmp_dir))
        repo = SqliteInspections(settings.data_dir / 'inspections.sqlite3')
        repo.initialize()
        artifacts = LocalArtifacts(settings.data_dir / 'files')
        app = create_app(settings)
        return app, repo, artifacts

    def _seed_inspection(
        self,
        repo: SqliteInspections,
        inspection_id: str,
        *,
        is_heritage: bool = True,
        with_findings: bool = True,
    ) -> None:
        card = ObjectCard(
            address='г. Новосибирск, ул. Ленина, 12',
            cadastral_number='54:35:000000:123',
            territory_category='II',
            is_heritage=is_heritage,
        )
        repo.create(inspection_id, card)
        repo.claim(None)
        repo.save_pages(
            inspection_id,
            [
                PageFacts(PageGeometry(1, 420.0, 297.0), None, sheet=1, kind='Титульный лист'),
                PageFacts(PageGeometry(2, 420.0, 297.0), None, sheet=2, kind='Фасад'),
            ],
        )
        results = [
            RuleResult(
                id='res-pass',
                rule_id='scale',
                outcome=Outcome.PASSED,
                message='Масштаб 1:200 выдержан.',
                evidence=Evidence(page=1, sheet=1, quote='М 1:200', preview=True),
            ),
            RuleResult(
                id='res-nc',
                rule_id='visual',
                outcome=Outcome.NOT_CHECKED,
                message='Визуальный контроль не выполнен.',
                evidence=Evidence(page=2, sheet=2, quote='Лист фасада', preview=True),
            ),
            RuleResult(
                id='res-na',
                rule_id='heritage',
                outcome=Outcome.NOT_APPLICABLE,
                message='Не применимо для объекта.',
                evidence=None,
            ),
        ]
        if with_findings:
            results.insert(
                0,
                RuleResult(
                    id='res-find',
                    rule_id='format',
                    outcome=Outcome.FINDING,
                    message='Неверный формат листа А3.',
                    evidence=Evidence(page=1, sheet=1, quote='Формат 297x420', preview=True),
                ),
            )
        repo.append_results(inspection_id, results)
        repo.finish(inspection_id, Status.PARTIAL)

    def test_inspection_and_report_ui_structure_dedup_and_review_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, repo, _ = self._setup_app(tmp_dir)
            inspection_id = uuid4().hex
            self._seed_inspection(repo, inspection_id, is_heritage=True, with_findings=True)

            with TestClient(app) as client:
                page = client.get(f'/inspections/{inspection_id}')
                self.assertEqual(page.status_code, 200)
                html = page.text

                # No PoC branding/disclaimer, no footer, no matrix, no report.pdf links, single print report link.
                self.assertNotIn('PoC', html)
                self.assertNotIn('poc-notice', html)
                self.assertNotIn('<footer', html)
                self.assertNotIn('Покрытие этапов Инструкции № 2', html)
                self.assertNotIn('report.pdf', html)
                self.assertNotIn('Печатная форма', html)
                self.assertNotIn('Печать / Сохранить PDF', html)
                self.assertEqual(html.count('Отчёт для печати'), 1)

                # Card markers "(указано в карточке)" for category and heritage.
                self.assertEqual(html.count('указано в карточке'), 2)
                self.assertIn('Да (ОКН)', html)

                # Accessible filter bar with counts, default=finding, and no hidden cards in raw HTML (works without JS).
                self.assertIn('data-filter-bar', html)
                self.assertIn('data-default-filter="finding"', html)
                self.assertIn('data-filter="all"', html)
                self.assertIn('data-filter="finding"', html)
                self.assertIn('data-filter="not_checked"', html)
                self.assertIn('data-filter="passed"', html)
                self.assertIn('data-filter="not_applicable"', html)
                self.assertIn('data-filter-empty', html)
                self.assertEqual(len(re.findall(r'class="result-card\b[^"]*"', html)), 4)
                for card_match in re.findall(r'<article[^>]*class="result-card[^"]*"[^>]*>', html):
                    self.assertNotIn('is-filter-hidden', card_match)
                    self.assertNotIn('hidden', card_match)

                # Expert review buttons "Подтвердить" / "Отклонить" and required reason field.
                self.assertIn('Подтвердить', html)
                self.assertIn('Отклонить', html)
                self.assertIn('name="reason"', html)
                self.assertIn('required', html)

                # Preview images are deduplicated in gallery: page 1 appears twice in results but only 1 <img>.
                self.assertEqual(
                    html.count(f'/api/v1/inspections/{inspection_id}/pages/1/preview'),
                    1,
                )
                self.assertEqual(
                    html.count(f'/api/v1/inspections/{inspection_id}/pages/2/preview'),
                    1,
                )
                self.assertEqual(html.count('href="#preview-page-1"'), 2)
                self.assertEqual(html.count('href="#preview-page-2"'), 1)

                # Submit review POST and verify redirect back to #result-res-find and updated decision.
                post_resp = client.post(
                    f'/inspections/{inspection_id}/findings/res-find',
                    data={'decision': 'rejected', 'reason': 'Лист соответствует стандарту'},
                    follow_redirects=False,
                )
                self.assertEqual(post_resp.status_code, 303)
                self.assertEqual(
                    post_resp.headers.get('location'),
                    f'/inspections/{inspection_id}#result-res-find',
                )

                # Compact report view.
                rep = client.get(f'/inspections/{inspection_id}/report')
                self.assertEqual(rep.status_code, 200)
                rep_html = rep.text
                self.assertNotIn('PoC', rep_html)
                self.assertNotIn('poc-notice', rep_html)
                self.assertNotIn('<footer', rep_html)
                self.assertNotIn('Покрытие этапов Инструкции № 2', rep_html)
                self.assertNotIn('report.pdf', rep_html)
                self.assertNotIn('data-filter-bar', rep_html)
                self.assertEqual(rep_html.count('Печать / Сохранить PDF'), 1)
                self.assertIn('Вернуться к проверке', rep_html)
                self.assertIn('report-compact', rep_html)
                self.assertIn('result-card-compact', rep_html)
                self.assertEqual(rep_html.count('указано в карточке'), 2)

                # All required domain data in compact report.
                for expected in (
                    'Неверный формат листа А3.',
                    'Метод проверки:',
                    'BR:',
                    'Источник:',
                    'Рекомендация:',
                    'Стр. 1',
                    'Лист 1',
                    'Формат 297x420',
                    'badge-review-rejected',
                    'Отклонено',
                    'Лист соответствует стандарту',
                ):
                    self.assertIn(expected, rep_html)

                # Deduplicated images in report.html too.
                self.assertEqual(
                    rep_html.count(f'/api/v1/inspections/{inspection_id}/pages/1/preview'),
                    1,
                )
                self.assertEqual(rep_html.count('href="#preview-page-1"'), 2)

    def test_default_filter_is_all_when_no_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, repo, _ = self._setup_app(tmp_dir)
            inspection_id = uuid4().hex
            self._seed_inspection(repo, inspection_id, is_heritage=False, with_findings=False)

            with TestClient(app) as client:
                page = client.get(f'/inspections/{inspection_id}')
                self.assertEqual(page.status_code, 200)
                self.assertIn('data-default-filter="all"', page.text)
                self.assertIn('Нет <span class="muted">(указано в карточке)</span>', page.text)

    def test_print_stylesheet_restores_filtered_results(self) -> None:
        css = (_STATIC_DIR / 'app.css').read_text(encoding='utf-8')
        self.assertNotIn('.poc-notice', css)
        self.assertNotIn('.site-footer', css)
        print_block = css.split('@media print', 1)[1]
        self.assertIn('.result-card.is-filter-hidden', print_block)
        self.assertIn('.rule-group.is-filter-hidden', print_block)
        self.assertIn('display: block !important;', print_block)
        self.assertIn('.filter-bar', print_block)
        self.assertIn('.review-form', print_block)
        self.assertIn('display: none !important;', print_block)

    @unittest.skipUnless(shutil.which('node') is not None, 'node is not installed')
    def test_status_js_client_filtering_and_hash_target_visibility(self) -> None:
        status_js = (_STATIC_DIR / 'status.js').read_text(encoding='utf-8')
        node_script = """
const assert = require('assert');
const vm = require('vm');
const statusJsCode = __STATUS_JS__;

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add(c) { set.add(c); },
    remove(c) { set.delete(c); },
    contains(c) { return set.has(c); },
    toggle(c, force) {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return !!force;
    },
  };
}

function makeEl(tag, opts = {}) {
  const listeners = {};
  const attrs = Object.assign({}, opts.attrs || {});
  const el = {
    tagName: tag.toUpperCase(),
    id: opts.id || '',
    dataset: Object.assign({}, opts.dataset || {}),
    classList: makeClassList(opts.classes || []),
    textContent: opts.textContent || '',
    children: opts.children || [],
    scrolledIntoView: false,
    addEventListener(type, fn) {
      listeners[type] = listeners[type] || [];
      listeners[type].push(fn);
    },
    click() {
      for (const fn of (listeners.click || [])) fn({ target: el });
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k]; },
    scrollIntoView() { el.scrolledIntoView = true; },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      if (sel === '.filter-label') return el.children.filter(c => c.classList.contains('filter-label'));
      if (sel === '.result-card[data-outcome]') return el.children.filter(c => c.classList.contains('result-card') && c.dataset.outcome);
      return [];
    },
  };
  return el;
}

function runScenario(defaultFilter, hash) {
  const buttons = [
    makeEl('button', { dataset: { filter: 'all' }, classes: ['filter-btn', 'is-active'], attrs: { 'aria-pressed': 'true' }, children: [makeEl('span', { classes: ['filter-label'], textContent: 'Все' })] }),
    makeEl('button', { dataset: { filter: 'finding' }, classes: ['filter-btn'], attrs: { 'aria-pressed': 'false' }, children: [makeEl('span', { classes: ['filter-label'], textContent: 'Замечания' })] }),
    makeEl('button', { dataset: { filter: 'not_checked' }, classes: ['filter-btn'], attrs: { 'aria-pressed': 'false' }, children: [makeEl('span', { classes: ['filter-label'], textContent: 'Не проверено' })] }),
    makeEl('button', { dataset: { filter: 'passed' }, classes: ['filter-btn'], attrs: { 'aria-pressed': 'false' }, children: [makeEl('span', { classes: ['filter-label'], textContent: 'Проверено' })] }),
    makeEl('button', { dataset: { filter: 'not_applicable' }, classes: ['filter-btn'], attrs: { 'aria-pressed': 'false' }, children: [makeEl('span', { classes: ['filter-label'], textContent: 'Неприменимо' })] }),
  ];

  const cardFinding = makeEl('article', { id: 'result-f1', classes: ['result-card'], dataset: { outcome: 'finding' } });
  const cardPassed = makeEl('article', { id: 'result-p1', classes: ['result-card'], dataset: { outcome: 'passed' } });
  const group1 = makeEl('div', { classes: ['rule-group'], children: [cardFinding] });
  const group2 = makeEl('div', { classes: ['rule-group'], children: [cardPassed] });
  const emptyEl = makeEl('p', { classes: ['filter-empty-state', 'is-filter-hidden'] });
  const printBtn = makeEl('button', { dataset: { action: 'print' } });

  const filterBar = makeEl('div', { dataset: { defaultFilter } });
  filterBar.querySelectorAll = (sel) => (sel === '[data-filter]' ? buttons : []);

  const docListeners = {};
  const winListeners = {};
  let printed = 0;

  const sandbox = {
    window: {
      location: { hash: hash || '', reload() {} },
      print() { printed += 1; },
      setTimeout() {},
      addEventListener(type, fn) { (winListeners[type] = winListeners[type] || []).push(fn); },
    },
    document: {
      addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
      getElementById(id) { return [cardFinding, cardPassed].find(c => c.id === id) || null; },
      querySelector(sel) {
        if (sel === '[data-filter-bar]') return filterBar;
        if (sel === '[data-filter-empty]') return emptyEl;
        if (sel === '[data-poll-url]') return null;
        return null;
      },
      querySelectorAll(sel) {
        if (sel === '[data-action="print"]') return [printBtn];
        if (sel === '.result-card[data-outcome]') return [cardFinding, cardPassed];
        if (sel === '.rule-group') return [group1, group2];
        return [];
      },
    },
  };

  vm.runInNewContext(statusJsCode, sandbox);
  for (const fn of (docListeners.DOMContentLoaded || [])) fn();
  return { buttons, cardFinding, cardPassed, group1, group2, emptyEl, printBtn, getPrinted: () => printed, winListeners, sandbox };
}

// 1) Default filter = finding hides passed and group2
const s1 = runScenario('finding', '');
assert.strictEqual(s1.cardFinding.classList.contains('is-filter-hidden'), false);
assert.strictEqual(s1.cardPassed.classList.contains('is-filter-hidden'), true);
assert.strictEqual(s1.group1.classList.contains('is-filter-hidden'), false);
assert.strictEqual(s1.group2.classList.contains('is-filter-hidden'), true);
assert.strictEqual(s1.buttons[1].getAttribute('aria-pressed'), 'true');
assert.strictEqual(s1.emptyEl.classList.contains('is-filter-hidden'), true);

// 2) Clicking empty filter shows empty message
s1.buttons[2].click(); // not_checked (0 cards)
assert.strictEqual(s1.emptyEl.classList.contains('is-filter-hidden'), false);
assert.ok(s1.emptyEl.textContent.includes('Не проверено'));
assert.strictEqual(s1.group1.classList.contains('is-filter-hidden'), true);

// 3) Clicking print button invokes window.print()
s1.printBtn.click();
assert.strictEqual(s1.getPrinted(), 1);

// 4) Hash target #result-p1 after POST forces target card visible even when defaultFilter=finding
const s2 = runScenario('finding', '#result-p1');
assert.strictEqual(s2.cardPassed.classList.contains('is-filter-hidden'), false);
assert.strictEqual(s2.group2.classList.contains('is-filter-hidden'), false);
assert.strictEqual(s2.cardPassed.classList.contains('is-targeted'), true);
assert.strictEqual(s2.cardPassed.scrolledIntoView, true);
assert.strictEqual(s2.buttons[3].getAttribute('aria-pressed'), 'true');

// 5) Default filter = all shows everything
const s3 = runScenario('all', '');
assert.strictEqual(s3.cardFinding.classList.contains('is-filter-hidden'), false);
assert.strictEqual(s3.cardPassed.classList.contains('is-filter-hidden'), false);
assert.strictEqual(s3.buttons[0].getAttribute('aria-pressed'), 'true');
""".replace('__STATUS_JS__', json.dumps(status_js))
        proc = subprocess.run(
            ['node', '-e', node_script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
