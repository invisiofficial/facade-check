import re

from facade_check.domain.models import Evidence, Outcome, RuleResult


_SOURCE = 'решение № 469 в редакции от 03.12.2025'
_DIMS = r'(\d{1,8}(?:[.,]\d{1,6})?)\s*(мм|см|м)\b'
_GROUND = r'(?:высота\s+от\s+(?:уровня\s+)?(?:земли|тротуара|отмостки)|высота\s+над\s+земл[её]й|высота\s+от\s+поверхности\s+земли)'
_CLEARANCE = r'расстояние\s+до\s+(?:декора|(?:внешнего\s+|внутреннего\s+)?угла(?:\s+здания)?|(?:оконного\s+|дверного\s+)?про[её]ма|карниза|парапета|водосточной\s+трубы|декоративного\s+элемента)'


def _value(text: str, label: str) -> float | None:
    values = {float(number.replace(',', '.')) * {'мм': 1, 'см': 10, 'м': 1000}[unit]
              for number, unit in re.findall(rf'\b{label}\s*[:=]?\s*{_DIMS}', text)}
    return next(iter(values)) if len(values) == 1 else None


def _statement(text: str, *patterns: str) -> bool:
    return any(re.search(rf'(?:^|[;\n.!?:])\s*(?:{pattern})(?=$|[;\n.!?,])', text) for pattern in patterns)


def _result(rule: str, clause: str, state: Outcome, detail: str, ev: Evidence) -> RuleResult:
    return RuleResult(rule, state, f'{detail} ({_SOURCE}, п. {clause}).', ev)


def check_equipment_item(text: str, ev: Evidence, *, prospective: bool) -> list[RuleResult]:
    text = text.casefold()
    label = re.split(r'[;\n]', text, maxsplit=1)[0]
    if not prospective or re.search(r'\b(?:существующ\w*|демонтаж|демонтиру\w*|отсутствует)\b', label):
        return [RuleResult('equipment', Outcome.NOT_CHECKED,
                           'Элемент упомянут; включение в проект размещения не подтверждено.', ev)]

    def record(clause: str, state: Outcome, detail: str) -> RuleResult:
        return _result('equipment', clause, state, detail, ev)

    results = [record('3.9', Outcome.NOT_CHECKED,
                      'Сверить с проектом здания, фасадными осями, единым решением и способом крепления')]
    if _statement(text, r'основание крепления\s*[:=]\s*(?:элемент декора|архитектурная деталь|ценная архитектурная отделка)',
                  r'(?:размещение|место расположения|крепление)\s*[:=]\s*на (?:элементе декора|пилястре|карнизе|архитектурной детали)'):
        results.append(record('3.9', Outcome.FINDING, 'В проекте указано крепление на архитектурной детали или декоре'))

    antenna = bool(re.search(r'\bантенн\w*\b', label))
    cooling = bool(re.search(r'\b(?:кондиционер\w*|кондиционирован\w*|сплит-систем\w*)\b', label))
    ventilation = bool(re.search(r'\b(?:блок\w*\s+(?:системы\s+)?вентиляци\w*|вентиляционн\w*\s+блок\w*)\b', label))
    if sum((antenna, cooling, ventilation, bool(re.search(r'\bбанкомат\w*\b', label)))) > 1:
        return results
    main = _statement(text, r'фасад\s*[:=]\s*главный', r'(?:размещение|место расположения)\s*[:=]\s*на главном фасаде')
    courtyard = _statement(text, r'фасад\s*[:=]\s*дворовый', r'(?:размещение|место расположения)\s*[:=]\s*на дворовом фасаде')
    arterial = _statement(text, r'улица\s*[:=]\s*магистральная', r'тип улицы\s*[:=]\s*магистральная')
    if antenna:
        prohibited = _statement(text, r'(?:размещение|место расположения)\s*[:=]\s*на (?:парапете|куполе|башне|вентиляционной трубе|ограждении балкона|ограждении кровли|углу фасада)')
        if (main and not courtyard) or prohibited:
            results.append(record('3.14', Outcome.FINDING, 'Указанное проектом место установки антенны запрещено'))
        else:
            results.append(record('3.14', Outcome.NOT_CHECKED, 'Положение антенны относительно фасада, осей и видимости с улицы не подтверждено'))
        results.append(record('3.15', Outcome.NOT_CHECKED, 'Сверить окраску антенны с тоном стены или кровли'))
    if cooling or ventilation:
        if cooling and arterial and main and not courtyard:
            unavailable = _statement(text, r'техническая возможность размещения на дворовом фасаде\s*[:=]\s*(?:нет|отсутствует)')
            available = _statement(text, r'техническая возможность размещения на дворовом фасаде\s*[:=]\s*(?:да|есть)')
            screened = _statement(text, r'маскирующее ограждение\s*[:=]\s*(?:да|есть|предусмотрено)')
            exposed = _statement(text, r'маскирующее ограждение\s*[:=]\s*(?:нет|отсутствует|не предусмотрено)')
            if exposed and not screened or available and not unavailable:
                state, detail = Outcome.FINDING, 'Наружный кондиционер на главном фасаде здания вдоль магистрали; условия исключения по спецификации не выполнены'
            else:
                state, detail = Outcome.NOT_CHECKED, 'Для наружного кондиционера вдоль магистрали подтвердить техническую невозможность дворового размещения и маскирующее ограждение'
            results.append(record('3.11', state, detail))
        elif cooling and not courtyard:
            results.append(record('3.11', Outcome.NOT_CHECKED, 'Подтвердить тип улицы и сторону размещения наружного кондиционера'))
        is_arch = _statement(text, r'(?:размещение|место расположения)\s*[:=]\s*в арочном про[её]ме')
        height = _value(text, _GROUND)
        if is_arch and height is not None:
            results.append(record('3.12', Outcome.FINDING if height < 3000 else Outcome.PASSED,
                                  f'Заявленная высота в арочном проёме {height:g} мм; минимум 3000 мм'))
        else:
            results.append(record('3.12', Outcome.NOT_CHECKED, 'Подтвердить тип места установки и специальные условия наружного блока'))
        results.append(record('3.13', Outcome.NOT_CHECKED, 'Сверить окраску наружного блока с архитектурным фоном'))
    if re.search(r'\bбанкомат\w*\b', label):
        surface = _statement(text, r'(?:размещение|место расположения|монтаж)\s*[:=]\s*накладн\w* на фасаде')
        results.append(record('3.10', Outcome.FINDING if surface else Outcome.NOT_CHECKED,
                              'Указан накладной монтаж банкомата на фасаде' if surface
                              else 'Подтвердить встраивание банкомата и сохранение габаритов проёма'))
    return results


def check_sign_placement(text: str, ev: Evidence, *, bottom_mm: float | None) -> list[RuleResult]:
    text = text.casefold()

    def record(clause: str, state: Outcome, detail: str) -> RuleResult:
        return _result('address_placement', clause, state, detail, ev)

    fence = _statement(text, r'(?:размещение|место расположения|основание крепления)\s*[:=]\s*на ограждении индивидуального жилого дома')
    building = _statement(text, r'(?:размещение|место расположения|основание крепления)\s*[:=]\s*на (?:главном |уличном )?фасаде')
    height = _value(text, _GROUND)
    if bottom_mm is not None and height is not None and bottom_mm != height:
        height = None
    elif height is None:
        height = bottom_mm
    if height is not None and fence and not building:
        result = record('3.17', Outcome.FINDING if height < 1500 else Outcome.PASSED,
                        f'Высота указателя на ограждении индивидуального жилого дома {height:g} мм; минимум 1500 мм')
    elif height is not None and building and not fence:
        result = record('3.18', Outcome.PASSED if 2500 <= height <= 5000 else Outcome.FINDING,
                        f'Заявленная высота указателя на фасаде {height:g} мм; диапазон 2500–5000 мм')
    else:
        result = record('3.17–3.18', Outcome.NOT_CHECKED, 'Не подтверждены место крепления и высота указателя')
    results = [result, record('3.17–3.18', Outcome.NOT_CHECKED,
                              'Сверить сторону размещения, длину фасада, положение у входа или перекрёстка и уровень соседних указателей')]
    clearance = _value(text, _CLEARANCE)
    if building and not fence and clearance is not None:
        results.append(record('3.18', Outcome.FINDING if clearance < 200 else Outcome.PASSED,
                              f'Указанный отступ от элемента фасада {clearance:g} мм; минимум 200 мм'))
    hidden = _statement(text, r'(?:способ крепления|крепление|монтаж)\s*[:=]\s*скрыт\w*')
    exposed = _statement(text, r'(?:способ крепления|крепление|монтаж)\s*[:=]\s*открыт\w*')
    non_individual = _statement(text, r'тип здания\s*[:=]\s*(?:нежилое|многоквартирный жилой дом|общественное здание)')
    if hidden and not exposed:
        results.append(record('3.19', Outcome.PASSED, 'В спецификации указано скрытое крепление'))
    elif exposed and not hidden and non_individual and not fence:
        results.append(record('3.19', Outcome.FINDING, 'Открытое крепление на здании без исключения для индивидуального жилого дома'))
    else:
        results.append(record('3.19', Outcome.NOT_CHECKED, 'Проверить способ крепления и применимость исключения для индивидуального жилого дома'))
    return results
