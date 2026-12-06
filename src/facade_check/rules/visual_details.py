from dataclasses import dataclass

from facade_check.domain.models import Evidence, Outcome, PageFacts, RuleResult


@dataclass(frozen=True, slots=True)
class VisualQuestion:
    prompt: str
    fields: tuple[tuple[str, str], ...]
    rule_id: str = 'sheet_picture_fields'


QUESTIONS = {
    0: VisualQuestion('Inspect the cover sheet itself, not the text of its instructions.', (
        ('emblem', 'герб на титульном листе'), ('main_view', 'изображение главного фасада'),
    )),
    1: VisualQuestion('Inspect the site map, not any decorative red line elsewhere. For building_red_outline, '
                      'look for a distinct red perimeter stroke tracing the checked building. An orange or red fill '
                      'without a separate red stroke is absent, as is a red line along a street. '
                      'Use unknown if the target or its boundary cannot be distinguished at this resolution.', (
        ('site_map', 'изображение ситуационного плана'), ('building_red_outline', 'красный контур здания на плане'),
    ), 'situation_outline'),
    18: VisualQuestion('Inspect actual facade photographs, not renders or elevation plans. A label alone does not count as a photo. '
                       'For roof_photo, look for a dedicated view of the roof itself; a roof edge in a facade photo or a stamp label does not count. '
                       'For street_captions, inspect the captions under the photographs. Use present only if the '
                       'captions identify the street rather than only axes or facade direction. Use absent when '
                       'readable captions lack street names even if another caption or the stamp names a street.', (
        ('front_photo', 'фотография главного фасада'), ('courtyard_photo', 'фотография дворового фасада'),
        ('side_photo', 'фотография бокового фасада'), ('roof_photo', 'фотография кровли'),
        ('street_captions', 'уличные подписи у фотографий'),
    )),
    19: VisualQuestion('Count only distinct computer-generated facade views, not photos or elevation plans.', (
        ('four_render_views', 'четыре отдельных ракурса 3D-визуализации'),
    )),
    20: VisualQuestion('Inspect the architectural lighting plan and its distinct panels.', (
        ('night_view', 'ночной общий вид здания'), ('lighting_layout', 'схема размещения светильников'),
        ('three_lighting_panels', 'три поля листа освещения'),
    )),
}


def evaluate_details(page: PageFacts, question: VisualQuestion, observations: dict[str, str]) -> list[RuleResult]:
    results = []
    for key, label in question.fields:
        state = observations[key]
        outcome, message = {
            'present': (Outcome.PASSED, 'модель обнаружила'),
            'absent': (Outcome.FINDING, 'модель не обнаружила на читаемом изображении; эксперт сверяет'),
            'unknown': (Outcome.NOT_CHECKED, 'не удалось определить по изображению'),
        }[state]
        results.append(RuleResult(question.rule_id, outcome, f'{label.capitalize()}: {message}.',
            Evidence(page.geometry.number, page.sheet, f'{key}: {state}', True, 'vision')))
    return results


FILM_QUESTION = VisualQuestion(
    'Inspect the full prospective facade scheme and all its notes and legends. Look for a visible '
    'inscription stating that decorative film on the surface of glazing is prohibited '
    '(«Декоративная плёнка на поверхности остекления — запрещена»). A glazing label, an '
    'existing-film label, or a sign behind glazing is not a prohibition. Use absent only if all '
    'candidate areas and their text are legible and the statement is not present; otherwise use unknown.',
    (('film_prohibition_note', 'обязательная надпись о запрете декоративной плёнки'),), 'decorative_film',
)


_ELEVATION = VisualQuestion(
    'Inspect only the actual elevation drawing. A mark in the title block does not count. '
    'For datum_marks, look for elevations attached to the drawing, such as +0,000. '
    'For axis_grid, look for coordination axis lines with labels. '
    'For linear_dimensions, look for labelled dimension lines, not free-standing numbers.', (
        ('datum_marks', 'высотные отметки фасада'),
        ('axis_grid', 'координационные оси'),
        ('linear_dimensions', 'линейные размеры на чертеже'),
    ), 'drawing_fields')
QUESTIONS.update(dict.fromkeys((2, 3, 4), _ELEVATION))
QUESTIONS[17] = VisualQuestion(
    'Inspect the area to the right of the construction tables, above the title block. '
    'Look for graphical symbols that denote types of constructions, in any layout; no separate legend heading is required. '
    'Table text and the title block do not count. Use unknown if the area is cropped or not readable.',
    (('construction_symbol_legend', 'графические обозначения конструкций справа от ведомости'),), 'drawing_fields')
