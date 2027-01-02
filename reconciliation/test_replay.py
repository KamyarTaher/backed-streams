"""Run with python3 -B -m unittest discover -s reconciliation."""
import unittest
from collections import Counter

import replay
import sources as src


class Day(unittest.TestCase):
    def setUp(self):
        self.data = replay.load()

    def test_day(self):
        rows = replay.reconcile(self.data)
        self.assertEqual(Counter(r['decision'] for r in rows), {
            'exclude: SRA': 39, 'outside Warm Storage': 2,
            'hold: open quarter': 329, 'exclude: zero': 146})
        warm = [r for r in rows if r['operator'] == src.WARM]
        self.assertEqual(len(warm), 475)
        self.assertEqual(len({r['rail'] for r in warm}), 173)
        self.assertEqual(len({r['dataset'] for r in warm}), 173)
        self.assertEqual(len({r['provider_id'] for r in warm}), 20)
        self.assertEqual(len({r['payer'] for r in warm}), 21)
        self.assertEqual(len({r['payer'] for r in warm if r['gross_units']}), 18)
        self.assertEqual(sum(r['gross_units'] for r in warm), 9246282698858361226)
        self.assertEqual(sum(r['net_units'] for r in warm), 9200051285364069399)
        self.assertEqual(sum(r['fee_units'] for r in warm), 46231413494291827)
        self.assertEqual(sum(r['commission_units'] for r in warm), 0)
        self.assertEqual(len(list(replay.by_pair(rows))), 24)
        replay.check_files(rows)

    def test_rate_updates(self):
        rows = replay.reconcile(self.data)
        pdp = [r for r in rows if r['rate_log'] != '']
        self.assertEqual(len(pdp), 282)
        self.assertEqual(sum(r['gross_units'] for r in pdp), 4252000000000000000)
        self.assertEqual((pdp[0]['rail'], pdp[0]['rate_log']), (3374, 15))
        self.data['rates'] = [event for event in self.data['rates']
                              if event['transactionHash'] != pdp[0]['tx']]
        with self.assertRaisesRegex(ValueError, 'missing rate update'):
            replay.reconcile(self.data)

    def test_sra_credit(self):
        bound = [r for r in replay.reconcile(self.data) if r['orchestrator']]
        self.assertEqual({r['orchestrator'] for r in bound}, {src.GTM})
        self.assertEqual({r['rail'] for r in bound}, {3580})
        self.assertEqual({r['binding_log'] for r in bound}, {136})
        self.assertEqual(sum(r['gross_units'] for r in bound), 61589699)
        self.assertTrue(all(r['token_address'] == src.AXL for r in bound))

    def test_registration_cutoff(self):
        rows = replay.reconcile(self.data)
        self.assertEqual(replay.registration_example(rows, src.CUTOFF - 1),
                         (199, 3330775134551536936))
        self.assertEqual(replay.registration_example(rows, src.CUTOFF), (0, 0))
        self.assertEqual(sum(r['decision'].startswith('hold') for r in rows), 329)

    def test_transaction_is_not_event_identity(self):
        rows = replay.reconcile(self.data)
        cdn = [r for r in rows if r.get('role') == 'CDN']
        self.assertEqual([r['log_index'] for r in cdn], [876, 879, 882])
        self.assertEqual(len({r['tx'] for r in cdn}), 1)
        self.assertEqual(len({r['rail_payee'] for r in cdn}), 1)
        self.assertEqual(len({r['dataset_payee'] for r in cdn}), 3)
        self.assertTrue(all(r['dataset_payee'] != r['rail_payee'] for r in cdn))
        self.assertEqual(sum(r['gross_units'] for r in cdn), 290478410740776)
        self.assertEqual([r['dataset'] for r in cdn], [1375, 1376, 1777])

    def test_native_units(self):
        rows = replay.reconcile(self.data)
        amounts = [r['gross_units'] for r in rows if r['token_address'] == src.USDFC]
        self.assertEqual(sum(amounts), 138145450812284287153)
        self.assertEqual(sum(amounts)//10**12 - sum(n//10**12 for n in amounts), 21)
        self.assertEqual(replay.amount(1, 18), '0.000000000000000001')

    def test_page_boundary_zero_substitution(self):
        missing, extra = replay.page_check(replay.reconcile(self.data))
        self.assertEqual(missing[1:], (58, 6670684, 3400, 0))
        self.assertEqual(extra[1:], (59, 6670684, 3402, 0))
        rows = self.data['fpv']
        index = next(i for i, row in enumerate(rows) if row['transactionHash'] == missing[0])
        rows[index] = next(row for row in rows if row['transactionHash'] == extra[0])
        with self.assertRaisesRegex(ValueError, 'duplicate indexer'):
            replay.reconcile(self.data)

    def test_order_independent(self):
        for field in ('pay', 'fpv', 'registry'):
            self.data[field].reverse()
        replay.check_files(replay.reconcile(self.data))

    def test_one_unit_mismatch(self):
        row = self.data['fpv'][0]
        row['totalAmountBaseUnits'] = str(int(row['totalAmountBaseUnits']) + 1)
        with self.assertRaisesRegex(ValueError, 'FPV disagreement'):
            replay.reconcile(self.data)

    def test_missing_log(self):
        self.data['pay'].pop()
        with self.assertRaises(ValueError):
            replay.reconcile(self.data)

    def test_missing_dataset(self):
        self.data['clients'].popitem()
        with self.assertRaisesRegex(ValueError, 'missing dataset'):
            replay.reconcile(self.data)

    def test_sra_contradiction(self):
        calls = self.data['bindingOf']
        owner = next(key for key in calls if int(calls[key], 16))
        calls[owner] = '0x' + '0'*64
        with self.assertRaisesRegex(ValueError, 'history/state'):
            replay.reconcile(self.data)

    def test_cancellation_needs_review(self):
        event = next(e for e in self.data['registry'] if src.position(e)[0] == 6623784)
        event['topics'][0] = src.CANCELED
        with self.assertRaisesRegex(ValueError, 'contested'):
            replay.reconcile(self.data)

    def test_unsupported_asset(self):
        rail = self.data['getRail']['3580']
        self.data['getRail']['3580'] = '0x' + '0'*64 + rail[66:]
        with self.assertRaisesRegex(ValueError, 'asset'):
            replay.reconcile(self.data)

    def test_bad_event(self):
        event = next(e for e in self.data['pay'] if e['topics'][0] == src.SETTLED)
        event['data'] = '0x' + 'f'*64 + event['data'][66:]
        with self.assertRaisesRegex(ValueError, 'inconsistent'):
            replay.reconcile(self.data)


if __name__ == '__main__':
    unittest.main()
