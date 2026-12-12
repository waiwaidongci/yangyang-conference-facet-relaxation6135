"""Find the inclusion-minimal preference changes that recover a venue search."""
from collections import defaultdict
from dataclasses import dataclass
import re


FACETS = {'rental', 'walk', 'display', 'breakout', 'recording', 'daylight'}
TRAITS = FACETS - {'rental', 'walk'}
IDENTIFIER = re.compile(r'[a-z][a-z0-9-]{0,39}\Z')


def slug(value, field):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f'{field} requires a lowercase slug')
    return value


def count(value, field, lower=0, upper=10**8):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f'Invalid {field}')
    return value


def labels(values, allowed, field):
    if not isinstance(values, list) or any(not isinstance(item, str) or item not in allowed for item in values):
        raise ValueError(f'Unknown {field}')
    if len(set(values)) != len(values):
        raise ValueError(f'Repeated {field}')
    return sorted(values)


def interval(raw):
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError('Supply two minute offsets')
    start, end = [count(item, 'minute', 0, 1440) for item in raw]
    if start >= end:
        raise ValueError('An interval cannot be empty or reversed')
    return [start, end]


def coalesce(windows):
    if not isinstance(windows, list) or len(windows) > 48:
        raise ValueError('Supply at most 48 open intervals')
    merged = []
    for start, end in sorted(map(interval, windows)):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    return merged


def validate(row):
    status = row.get('status')
    if status not in ('open', 'suspended'):
        raise ValueError('Unknown venue status')
    return {'id': row['id'], 'building': slug(row.get('building'), 'building'),
            'district': slug(row.get('district'), 'district'), 'day': count(row.get('day'), 'day'),
            'capacity': count(row.get('capacity'), 'capacity', 1, 20000), 'status': status,
            'traits': labels(row.get('traits'), TRAITS, 'trait'), 'windows': coalesce(row.get('windows')),
            'rental': count(row.get('rental'), 'rental'), 'walk': count(row.get('walk'), 'walk', 0, 180)}


def query(body):
    preferred = body.get('weights')
    if not isinstance(preferred, dict) or preferred.keys() - FACETS:
        raise ValueError('Supply preference weights from supported facets')
    weights = {field: count(value, 'priority', 1, 100) for field, value in preferred.items()}
    required = labels(body.get('required', []), TRAITS, 'mandatory equipment')
    if set(required).intersection(weights):
        raise ValueError('A required trait cannot be relaxed')
    ceilings = {'rental': count(body.get('max_rental'), 'max_rental'),
                'walk': count(body.get('max_walk'), 'max_walk', 0, 180)}
    caps = {'rental': count(body.get('target_rental', ceilings['rental']), 'target_rental'),
            'walk': count(body.get('target_walk', ceilings['walk']), 'target_walk', 0, 180)}
    for field, target in caps.items():
        if target > ceilings[field] or (target < ceilings[field] and field not in weights):
            raise ValueError('Each target below its hard ceiling requires a weight')
    return {'district': slug(body.get('district'), 'district'), 'day': count(body.get('day'), 'day'),
            'time': interval(body.get('time')), 'seats': count(body.get('seats'), 'seats', 1, 20000),
            'required': required, 'weights': weights, 'hard': ceilings, 'targets': caps,
            'limit': count(body.get('limit', 4), 'limit', 1, 12)}


def eligible(row, request):
    if row['status'] != 'open' or row['capacity'] < request['seats']:
        return False
    if (row['district'], row['day']) != (request['district'], request['day']):
        return False
    if not set(request['required']).issubset(row['traits']):
        return False
    if any(row[name] > ceiling for name, ceiling in request['hard'].items()):
        return False
    start, end = request['time']
    return any(left <= start and end <= right for left, right in row['windows'])


@dataclass(frozen=True)
class Plan:
    dropped: frozenset
    priority: int
    buildings: int
    venues: tuple

    @property
    def ordering(self):
        return self.priority, len(self.dropped), -self.buildings, tuple(sorted(self.dropped))


def omitted_traits(row, request):
    missing = (request['weights'].keys() & TRAITS) - set(row['traits'])
    excess = {name for name, threshold in request['targets'].items() if row[name] > threshold}
    return frozenset(missing | excess)


def frontier(rows, request):
    groups = defaultdict(list)
    for row in rows:
        if eligible(row, request):
            groups[omitted_traits(row, request)].append(row)
    for dropped, venues in groups.items():
        if any(other < dropped for other in groups):
            continue
        ordered = sorted(venues, key=lambda row: (row['rental'], row['walk'], row['id']))
        locations = {row['building'] for row in venues}
        cost = sum(request['weights'][facet] for facet in dropped)
        yield Plan(dropped, cost, len(locations), tuple(ordered))


def option(plan, request):
    offers = []
    for venue in plan.venues[:request['limit']]:
        extra = {name: venue[name] - request['targets'][name] for name in plan.dropped & {'walk', 'rental'}}
        adjustment = {field: venue[field] for field in extra}
        removed = sorted(plan.dropped & TRAITS)
        new_targets = request['targets'] | adjustment
        next_weights = {name: cost for name, cost in request['weights'].items() if name not in removed}
        offer = {'id': venue['id'], 'rental': venue['rental'], 'walk': venue['walk'], 'extra': extra}
        offer['on_confirmation'] = {'target_rental': new_targets['rental'], 'target_walk': new_targets['walk'],
                                    'weights': next_weights}
        offers.append(offer)
    return {'relax': sorted(plan.dropped), 'penalty': plan.priority, 'available_buildings': plan.buildings,
            'total': len(plan.venues), 'offers': offers}


def decide(rows, request):
    plans = sorted(frontier(rows, request), key=lambda plan: plan.ordering)
    if not plans:
        return {'status': 'no-feasible-venue', 'used': [], 'choices': []}
    choices = [option(plan, request) for plan in plans[:request['limit']]]
    used = [offer['id'] for choice in choices for offer in choice['offers']]
    status = 'exact' if not plans[0].dropped else 'confirm-relaxation'
    return {'status': status, 'used': used, 'choices': choices,
            'recommended_change': choices[0]['relax'], 'remaining_plans': len(plans) - len(choices)}
