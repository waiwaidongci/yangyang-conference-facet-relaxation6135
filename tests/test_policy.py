import json
from pathlib import Path
import unittest

from service import policy


class VenueSearch(unittest.TestCase):
    def setUp(self):
        fixture = json.loads((Path(__file__).parents[1] / 'fixtures/inputs.json').read_text())
        self.raw = fixture['rows']
        self.rows = [policy.validate(row) for row in self.raw[:-1]]
        self.query = fixture['query']

    def choose(self, rows=None, **changes):
        return policy.decide(self.rows if rows is None else rows, policy.query(self.query | changes))

    def test_minimal_options_suppress_supersets(self):
        result = self.choose()
        self.assertEqual(result['used'], ['room-elm', 'room-lotus'])
        self.assertEqual(result['choices'][1]['offers'][0]['extra'], {'rental': 150})

    def test_exact_match_dominates(self):
        result = self.choose(target_rental=1060)
        self.assertEqual(result['status'], 'exact')
        self.assertEqual(result['used'], ['room-lotus'])

    def test_priority_reversal(self):
        weights = self.query['weights'] | {'recording': 10}
        self.assertEqual(self.choose(weights=weights)['recommended_change'], ['rental'])

    def test_no_authority_to_relax_hard_cap(self):
        self.assertEqual(self.choose(max_rental=950)['used'], ['room-elm'])
        self.assertEqual(self.choose(seats=200)['status'], 'no-feasible-venue')

    def test_adjacent_windows_merge(self):
        self.assertEqual(self.rows[0]['windows'], [[480, 680]])

    def test_one_minute_gap_blocks_admission(self):
        gap = self.rows[0] | {'windows': [[480, 570], [571, 680]]}
        self.assertEqual(self.choose([gap])['used'], [])

    def test_closed_venue_never_recommended(self):
        self.assertEqual(self.choose([self.rows[0] | {'status': 'suspended'}])['choices'], [])

    def test_building_count_deduplicates_rooms(self):
        rows = self.rows + [self.rows[0] | {'id': 'room-elm-upstairs'}]
        choice = self.choose(rows)['choices'][0]
        self.assertEqual((choice['total'], choice['available_buildings']), (2, 1))

    def test_limit_does_not_corrupt_totals(self):
        result = self.choose(limit=1)
        self.assertEqual((result['used'], result['remaining_plans']), (['room-elm'], 1))

    def test_target_without_weight_is_rejected(self):
        with self.assertRaises(ValueError):
            self.choose(weights={'recording': 1})

    def test_confirmed_relaxation_yields_an_exact_result(self):
        for choice in self.choose()['choices']:
            offer = choice['offers'][0]
            confirmed = self.choose(**offer['on_confirmation'])
            self.assertEqual(confirmed['status'], 'exact')
            self.assertIn(offer['id'], confirmed['used'])

    def test_mandatory_and_preferred_cannot_overlap(self):
        with self.assertRaises(ValueError):
            self.choose(required=['recording'])

    def test_invalid_opening_interval_is_quarantined(self):
        with self.assertRaises(ValueError):
            policy.validate(self.raw[-1])
