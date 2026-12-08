import json


def dataset_entity(inspection: dict) -> dict:
    snapshot = {
        'schema_version': 1,
        'inspection_id': inspection['id'],
        'ruleset_version': inspection['ruleset_version'],
        'status': inspection['status'],
        'verdict': inspection['verdict'],
        'results': [],
    }
    for result in inspection['results']:
        evidence = result.get('evidence') or {}
        decision = (inspection['reviews'].get(result['id']) or {}).get('decision')
        snapshot['results'].append({
            'rule_id': result['rule_id'], 'outcome': result['outcome'],
            'page': evidence.get('page'), 'sheet': evidence.get('sheet'),
            'decision': decision if result['outcome'] == 'finding' else None,
        })
    return {
        'dsEntityName': f"facade-{inspection['id']}",
        'entitySource': 'facade-check',
        'collectedOn': inspection['finalized_at'],
        'labelingAlgo': 'default',
        'dsEntityInfo': {'report_json': json.dumps(snapshot, ensure_ascii=False, separators=(',', ':'), allow_nan=False)},
    }
