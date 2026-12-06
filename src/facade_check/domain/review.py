from facade_check.domain.models import Status, Verdict


def draft_verdict(status: Status, confirmed_groups: set[str], has_unchecked: bool) -> Verdict:
    if 'В' in confirmed_groups:
        return Verdict.EXPERT
    if confirmed_groups & {'А', 'Б'}:
        return Verdict.REVISION
    if status == Status.PARTIAL or has_unchecked:
        return Verdict.EXPERT
    return Verdict.CONFORMS
