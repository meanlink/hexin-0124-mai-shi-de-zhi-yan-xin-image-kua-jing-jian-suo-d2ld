import threading
import time

from runtime.dispatch import invoke
from runtime.errors import BusinessError
from tests.support import ServiceCase, contains


def make_bore(case, record_id="BH-T1"):
    return invoke('register-bore', {'record_id': record_id, 'site': 'Test-W', 'final_cm': 9000,
                                    'collar_cm': 0, 'datum': 'collar', 'condition': 'charted'},
                  'operator', case.database)


def make_slab(case, record_id, bore, top_cm, bottom_cm, recovery=75, rock='shale'):
    return invoke('ingest-core', {'record_id': record_id, 'bore': bore, 'top_cm': top_cm,
                                  'bottom_cm': bottom_cm, 'recovery': recovery, 'rock': rock},
                  'operator', case.database)


class StockingTests(ServiceCase):
    def test_pairs_reconcile_photo_registration(self):
        result = invoke('core-stocking', {'record_id': 'K3-011'}, 'viewer', self.database)
        self.assertEqual(len(result['pairs']), 64)
        self.assertEqual(result['unpaired'], [])
        for pair in result['pairs']:
            first, second = pair['segments']
            self.assertEqual(first['expected_cm'], 76.5)
            self.assertEqual(second['expected_cm'], 76.5)
            self.assertEqual(pair['total_cm'], 153)
            self.assertEqual(first['quota_cm'] + second['quota_cm'], pair['total_cm'])
            for segment in pair['segments']:
                self.assertLess(abs(segment['quota_cm'] - segment['expected_cm']), 1)
        self.assertEqual(result['planned_quota_cm'], 64 * 153)
        result = invoke('core-continuity', {'record_id': 'K3-011'}, 'viewer', self.database)
        contains(self, result, {'expected_recovered_cm': 76})

    def test_segment_order_sets_quota_and_shift_assay(self):
        result = invoke('core-stocking', {'record_id': 'K3-011'}, 'viewer', self.database)
        contains(self, result, {'bore': 'BH-K3', 'segment': 'K3-011', 'segment_pair': 1,
                                'claims_paused': False})
        pair = result['pairs'][0]
        contains(self, pair, {
            'total_cm': 153,
            'segments': [
                {'record_id': 'K3-011', 'rock': 'shale', 'quota_cm': 77,
                 'test': 'lamination', 'test_ready': True},
                {'record_id': 'K3-012', 'rock': 'sandstone', 'quota_cm': 76,
                 'test': 'permeability', 'test_ready': False},
            ],
            'ready_tests': ['lamination'],
            'deferred_tests': ['permeability'],
            'claim': None,
        })
        result = invoke('core-stocking', {'record_id': 'K3-012'}, 'viewer', self.database)
        self.assertEqual(result['segment_pair'], 1)
        self.assertEqual(result['pairs'][0]['segments'][0]['quota_cm'], 77)

    def test_rounding_follows_segment_number_not_rock(self):
        make_bore(self)
        make_slab(self, 'T-01', 'BH-T1', 100, 202, rock='sandstone')
        make_slab(self, 'T-02', 'BH-T1', 202, 304, rock='shale')
        result = invoke('core-stocking', {'record_id': 'T-01'}, 'viewer', self.database)
        pair = result['pairs'][0]
        contains(self, pair, {
            'segments': [
                {'record_id': 'T-01', 'rock': 'sandstone', 'quota_cm': 77, 'test_ready': True},
                {'record_id': 'T-02', 'rock': 'shale', 'quota_cm': 76, 'test_ready': False},
            ],
            'ready_tests': ['permeability'],
            'deferred_tests': ['lamination'],
        })

    def test_unpaired_segment_is_reported(self):
        make_bore(self)
        make_slab(self, 'T-01', 'BH-T1', 100, 202, rock='shale')
        make_slab(self, 'T-02', 'BH-T1', 202, 304, rock='sandstone')
        make_slab(self, 'T-03', 'BH-T1', 304, 406, rock='shale')
        result = invoke('core-stocking', {'record_id': 'T-03'}, 'viewer', self.database)
        self.assertEqual(len(result['pairs']), 1)
        self.assertEqual(result['unpaired'], ['T-03'])
        self.assertIsNone(result['segment_pair'])

    def test_repeated_queries_stay_within_budget(self):
        samples = []
        for _ in range(5):
            start = time.perf_counter()
            result = invoke('core-stocking', {'record_id': 'K3-011'}, 'viewer', self.database)
            samples.append(time.perf_counter() - start)
        self.assertEqual(len(result['pairs']), 64)
        fast = sum(1 for elapsed in samples if elapsed <= 0.080)
        self.assertGreaterEqual(fast, 3, samples)

    def test_claim_is_visible_by_segment(self):
        result = invoke('claim-core-stock', {'segments': ['K3-011', 'K3-012'], 'shift': 'morning'},
                        'operator', self.database)
        contains(self, result, {
            'bore': 'BH-K3', 'shift': 'morning', 'total_cm': 153, 'revision': 1,
            'allocations': [{'record_id': 'K3-011', 'quota_cm': 77},
                            {'record_id': 'K3-012', 'quota_cm': 76}],
        })
        result = invoke('core-stocking', {'record_id': 'K3-012'}, 'viewer', self.database)
        contains(self, result['pairs'][0], {
            'claim': {'shift': 'morning',
                      'allocations': [{'record_id': 'K3-011', 'quota_cm': 77},
                                      {'record_id': 'K3-012', 'quota_cm': 76}]},
        })

    def test_other_shift_cannot_claim_occupied_pair(self):
        invoke('claim-core-stock', {'segments': ['K3-011', 'K3-012'], 'shift': 'morning'},
               'operator', self.database)
        with self.assertRaises(BusinessError) as rejected:
            invoke('claim-core-stock', {'segments': ['K3-012', 'K3-011'], 'shift': 'evening'},
                   'operator', self.database)
        self.assertEqual(rejected.exception.status, 409)
        self.assertEqual(rejected.exception.code, 'claimed')
        result = invoke('core-stocking', {'record_id': 'K3-011'}, 'viewer', self.database)
        self.assertEqual(result['pairs'][0]['claim']['shift'], 'morning')

    def test_retry_same_shift_does_not_occupy_twice(self):
        first = invoke('claim-core-stock', {'segments': ['K3-011', 'K3-012'], 'shift': 'morning'},
                       'operator', self.database)
        retry = invoke('claim-core-stock', {'segments': ['K3-012', 'K3-011'], 'shift': 'morning'},
                       'operator', self.database)
        self.assertEqual(retry, first)
        result = invoke('core-stocking', {'record_id': 'K3-011'}, 'viewer', self.database)
        claimed = [pair for pair in result['pairs'] if pair['claim'] is not None]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]['claim']['shift'], 'morning')

    def test_simultaneous_claims_leave_single_occupant(self):
        barrier = threading.Barrier(2)
        outcomes = []

        def worker(shift):
            barrier.wait()
            try:
                receipt = invoke('claim-core-stock',
                                 {'segments': ['K3-021', 'K3-022'], 'shift': shift},
                                 'operator', self.database)
                outcomes.append(('ok', receipt))
            except BusinessError as error:
                outcomes.append(('error', error))

        threads = [threading.Thread(target=worker, args=(shift,))
                   for shift in ('morning', 'evening')]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(kind for kind, _ in outcomes), ['error', 'ok'])
        error = next(payload for kind, payload in outcomes if kind == 'error')
        self.assertEqual(error.status, 409)
        self.assertEqual(error.code, 'claimed')
        receipt = next(payload for kind, payload in outcomes if kind == 'ok')
        result = invoke('core-stocking', {'record_id': 'K3-021'}, 'viewer', self.database)
        pair = next(pair for pair in result['pairs'] if pair['pair_key'] == receipt['pair_key'])
        self.assertEqual(pair['claim']['shift'], receipt['shift'])

    def test_isolation_pauses_claims_but_keeps_attribution(self):
        receipt = invoke('claim-core-stock', {'segments': ['K3-031', 'K3-032'], 'shift': 'morning'},
                         'operator', self.database)
        result = invoke('isolate-bore', {'record_id': 'BH-K3', 'expected': 1}, 'admin', self.database)
        contains(self, result, {'revision': 2, 'condition': 'isolated'})
        result = invoke('core-stocking', {'record_id': 'K3-031'}, 'viewer', self.database)
        self.assertEqual(result['claims_paused'], True)
        pair = next(pair for pair in result['pairs'] if pair['pair_key'] == receipt['pair_key'])
        self.assertEqual(pair['claim']['shift'], 'morning')
        with self.assertRaises(BusinessError) as rejected:
            invoke('claim-core-stock', {'segments': ['K3-041', 'K3-042'], 'shift': 'evening'},
                   'operator', self.database)
        self.assertEqual(rejected.exception.status, 422)
        self.assertEqual(rejected.exception.code, 'isolation')
        retry = invoke('claim-core-stock', {'segments': ['K3-031', 'K3-032'], 'shift': 'morning'},
                       'operator', self.database)
        self.assertEqual(retry, receipt)

    def test_claim_rejects_unknown_or_cross_bore_segments(self):
        with self.assertRaises(BusinessError) as rejected:
            invoke('claim-core-stock', {'segments': ['K3-011', 'missing'], 'shift': 'morning'},
                   'operator', self.database)
        self.assertEqual(rejected.exception.status, 404)
        self.assertEqual(rejected.exception.code, 'not_found')
        with self.assertRaises(BusinessError) as rejected:
            invoke('claim-core-stock', {'segments': ['K3-011', 'C-12'], 'shift': 'morning'},
                   'operator', self.database)
        self.assertEqual(rejected.exception.status, 422)
        self.assertEqual(rejected.exception.code, 'pairing')

    def test_claim_rejects_unpaired_segments(self):
        make_bore(self)
        make_slab(self, 'T-01', 'BH-T1', 100, 225, recovery=61, rock='shale')
        make_slab(self, 'T-02', 'BH-T1', 225, 350, recovery=61, rock='sandstone')
        with self.assertRaises(BusinessError) as rejected:
            invoke('claim-core-stock', {'segments': ['T-01', 'T-02'], 'shift': 'morning'},
                   'operator', self.database)
        self.assertEqual(rejected.exception.status, 422)
        self.assertEqual(rejected.exception.code, 'pairing')

    def test_claim_input_validation(self):
        with self.assertRaises(BusinessError) as rejected:
            invoke('claim-core-stock', {'segments': 'K3-011', 'shift': 'morning'},
                   'operator', self.database)
        self.assertEqual(rejected.exception.status, 400)
        self.assertEqual(rejected.exception.code, 'input')
        with self.assertRaises(BusinessError) as rejected:
            invoke('claim-core-stock', {'segments': ['K3-011', 'K3-011'], 'shift': 'morning'},
                   'operator', self.database)
        self.assertEqual(rejected.exception.status, 400)
        self.assertEqual(rejected.exception.code, 'input')
        with self.assertRaises(BusinessError) as rejected:
            invoke('claim-core-stock', {'segments': ['K3-011', 'K3-012'], 'shift': 'x'},
                   'operator', self.database)
        self.assertEqual(rejected.exception.status, 400)
        self.assertEqual(rejected.exception.code, 'input')

    def test_claim_requires_editor_role(self):
        with self.assertRaises(BusinessError) as rejected:
            invoke('claim-core-stock', {'segments': ['K3-011', 'K3-012'], 'shift': 'morning'},
                   'viewer', self.database)
        self.assertEqual(rejected.exception.status, 403)
        self.assertEqual(rejected.exception.code, 'forbidden')

    def test_silt_segments_carry_no_assay(self):
        make_bore(self)
        make_slab(self, 'T-01', 'BH-T1', 100, 202, rock='silt')
        make_slab(self, 'T-02', 'BH-T1', 202, 304, rock='silt')
        result = invoke('core-stocking', {'record_id': 'T-01'}, 'viewer', self.database)
        contains(self, result['pairs'][0], {
            'segments': [{'record_id': 'T-01', 'test': None, 'test_ready': False},
                         {'record_id': 'T-02', 'test': None, 'test_ready': False}],
            'ready_tests': [],
            'deferred_tests': [],
        })
