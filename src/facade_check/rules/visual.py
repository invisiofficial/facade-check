from facade_check.domain.models import Evidence, Outcome, PageFacts, RuleResult, StampObservation, VisualObservation

EXPECTED_VISUAL = {18: 'photo', 19: 'render'}
_LABELS = {'photo': 'фотофиксация', 'render': '3D-визуализация', 'drawing': 'чертёж',
           'mixed': 'смешанное содержимое', 'other': 'другое', 'unknown': 'не определён'}


def evaluate_visual(page: PageFacts, sheet: int, observation: VisualObservation) -> RuleResult:
    expected = EXPECTED_VISUAL[sheet]
    if observation.kind in {'unknown', 'mixed', 'other'}:
        outcome = Outcome.NOT_CHECKED
    else:
        outcome = Outcome.PASSED if observation.kind == expected else Outcome.FINDING
    return RuleResult('visual', outcome,
                      f'Наблюдение модели: {_LABELS[observation.kind]}. Ожидается: {_LABELS[expected]}.',
                      Evidence(page.geometry.number, sheet, observation.detail, preview=True))



def evaluate_stamp(page: PageFacts, observation: StampObservation) -> list[RuleResult]:
    evidence = Evidence(page.geometry.number, 1, observation.detail, preview=True, source='vision')
    states = {
        'visible': (Outcome.PASSED, 'модель видит отметку; подлинность не проверялась'),
        'empty': (Outcome.FINDING, 'по наблюдению модели поле пустое; требуется проверка специалистом'),
        'unknown': (Outcome.NOT_CHECKED, 'модель не смогла надёжно прочитать поле'),
    }
    results = []
    for label, state in (('Выполнил', observation.performed), ('Проверил', observation.checked)):
        outcome, message = states[state]
        results.append(RuleResult('stamp_signatures', outcome, f'«{label}»: {message}.', evidence))
    return results
