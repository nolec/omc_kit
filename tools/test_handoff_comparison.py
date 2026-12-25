from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

import handoff_comparison as h

from handoff_comparison import measure, per_success


class ComparisonTests(unittest.TestCase):
    def test_usage(self):
        a = dict(input_tokens=800, output_tokens=90, cached_input_tokens=460)
        b = dict(input_tokens=300, output_tokens=40, input_tokens_details=dict(cached_tokens=0),
                 output_tokens_details=dict(reasoning_tokens=20), total_tokens=340)
        rows = [('a', a), ('a', a), ('b', b)]
        self.assertEqual(measure(rows, ['a', 'b'], 1230),
                         dict(inputs=1100, outputs=130, total=1230, cached=460, uncached=640))
        self.assertIsNone(measure([('a', dict(input_tokens=1, output_tokens=1))], ['a'])['cached'])
        for value in [True, -1, 801, 0.5]:
            with self.assertRaises(ValueError):
                measure([('a', dict(a, cached_input_tokens=value))], ['a'])
        for bad in [dict(a, total_tokens=900), dict(a, input_tokens_details={'cached_tokens': 0})]:
            with self.assertRaises(ValueError):
                measure([('a', bad)], ['a'])
        for events, total in [(rows[:1], None), (rows, 1231), (rows + [('a', b)], None)]:
            with self.assertRaises(ValueError):
                measure(events, ['a', 'b'], total)

    def test_failures(self):
        self.assertEqual(per_success([(2000, True)] * 24 + [(2000, False)] * 8), 64000/24)
        self.assertIsNone(per_success([(2000, False)]))

    def test_malformed_or_missing_counters(self):
        for field in [dict(reasoning_output_tokens=3), dict(output_tokens_details={'reasoning_tokens': True}),
                      dict(input_tokens=-1), dict(cached_tokens=4, cached_input_tokens=3)]:
            with self.assertRaises(ValueError):
                measure([('id', dict({'input_tokens': 5, 'output_tokens': 2}, **field))], ['id'])
        with self.assertRaises(ValueError):
            measure([], [])
        with self.assertRaises(ValueError):
            per_success([(None, False)])

    def test_read_cap(self):
        from handoff_comparison import read_budget
        self.assertEqual(read_budget(5, 0), 6)
        self.assertEqual(read_budget(6, 1), 8)
        with self.assertRaises(ValueError):
            read_budget(7, 1)

    def test_prompt_cache(self):
        row = dict(input_tokens=10, output_tokens=2, prompt_tokens_details={'cached_tokens': 6})
        with self.assertRaises(ValueError):
            h.normalize(dict(row, cached_input_tokens=0))
        self.assertEqual(h.normalize(row), (10, 2, 6))
        with self.assertRaises(ValueError):
            h.normalize(dict(row, prompt_tokens_details=None))


class OfflineTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'project'
        self.root.mkdir()

    def test_missing_body(self):
        capture = h.capture

        def dropped(fn, *args, **kwargs):
            return capture(fn, *args, **kwargs).replace('공통 본문', '')

        with patch.object(h, 'capture', dropped), self.assertRaises(ValueError):
            h.run_arm(self.root, '공통 본문', [], 'A')

    def test_reverse_replay(self):
        run = h.run_arm

        def replay(root, body, refs, arm):
            if arm == 'reverse':
                return prior[0]
            result = run(root, body, refs, arm)
            if arm == 'B':
                prior.append(result)
            return result

        prior = []
        with patch.object(h.subprocess, 'check_output', return_value=b'sample'), \
                patch.object(h, 'run_arm', replay), self.assertRaises(ValueError):
            h.exercise(self.root, 'P3', self.root.parent)

    def test_wrong_peers(self):
        with patch.object(h.subprocess, 'check_output', return_value=b'sample'):
            facts = {}
            body, refs, _ = h.prepare(self.root, 'P3', self.root.parent, facts=facts)
        output = h.run_arm(self.root, body, refs, 'B')[1][1]
        with self.assertRaises(ValueError):
            h.verdict('P3', refs, output.replace('결과 상충(#1)', '결과 상충(#2)'), facts)

    def test_controls(self):
        results = h.controls()
        self.assertEqual(list(results.values()), [4]*4)
        self.assertEqual(set(results), {'empty', 'valid', 'broken', 'missing_module'})

    def test_manifest(self):
        with patch.object(h.subprocess, 'check_output', return_value=b'sample'):
            row = h.exercise(self.root, 'S1', self.root.parent)
        self.assertEqual(row['fingerprints']['source'], h.sha256(b'sample').hexdigest())
        self.assertNotIn(str(self.root), str(row))

    def test_saved_order(self):
        with patch.object(h.subprocess, 'check_output', return_value=b'sample'):
            body, refs, _ = h.prepare(self.root, 'S1', self.root.parent)
        build = h.wip._verification_payload

        def swapped(*args):
            payload = build(*args)
            payload['verification_refs'].reverse()
            return payload

        with patch.object(h.wip, '_verification_payload', swapped), self.assertRaisesRegex(ValueError, 'saved order'):
            h.run_arm(self.root, body, refs, 'B')

    def test_quoted_body(self):
        with patch.object(h.subprocess, 'check_output', return_value=b'sample'):
            _, refs, _ = h.prepare(self.root, 'S1', self.root.parent)
        body = '작업 "확인"\n둘째 줄'
        for arm in ('A', 'B', 'C'):
            h.run_arm(self.root, body, refs, arm)

    def sample(self, case='S2'):
        with patch.object(h.subprocess, 'check_output', return_value=b'sample'):
            return h.exercise(self.root, case, self.root.parent)

    def test_false_facts(self):
        run = h.run_arm
        for index, (case, old, new) in enumerate([
                ('S2', '"mock"', '"qa"'), ('S2', '목록 갱신', '누락'),
                ('P3', '과거 실패', '과거 통과'), ('S1', '최초 등록', '재등록'),
                ('S1', 'reported', 'unavailable')]):
            self.root = self.root.parent / str(index) / 'project'

            def changed(*args):
                base, (save, output, status), reads = run(*args)
                return base, (save, output.replace(old, new), status), reads

            with self.subTest(old=old), patch.object(h, 'run_arm', changed), self.assertRaises(ValueError):
                self.sample(case)

    def test_hollow_detail(self):
        lookup = h.lookup

        def hollow(root, action, *args, **kwargs):
            if action == 'show':
                return {'status': 'found'}
            return lookup(root, action, *args, **kwargs)

        with patch.object(h, 'lookup', hollow), self.assertRaises(ValueError):
            self.sample()

    def test_frozen_inputs(self):
        first = self.sample()
        self.root = self.root.parent / 'second' / 'project'
        second = self.sample()
        self.assertEqual(first['inputs'], second['inputs'])
        self.assertEqual(set(first['inputs']), {'A', 'B', 'C', 'reverse'})
        self.assertNotEqual(first['inputs']['B']['raw'], first['inputs']['reverse']['raw'])
        self.assertNotEqual(first['inputs']['C']['raw'], first['inputs']['C']['normalized'])

    def test_clipped_content_cannot_be_replaced_by_formatter(self):
        display = h.verification._display_fields

        def wrong(view):
            fields = display(view)
            fields['expected'] = ('기대', '"다른 조건…"', '축약')
            return fields

        with patch.object(h.verification, '_display_fields', wrong), self.assertRaises(ValueError):
            with patch.object(h.subprocess, 'check_output',
                              return_value=b'official EPUBCheck zero errors, two actual EPUB readers'):
                h.exercise(self.root, 'P2', self.root.parent)

    def test_ref_normalization_preserves_order_and_content(self):
        a = h.input_digests('note:x note:y', ['note:x', 'note:y'])
        b = h.input_digests('note:p note:q', ['note:p', 'note:q'])
        self.assertNotEqual(a['raw'], b['raw'])
        self.assertEqual(a['normalized'], b['normalized'])
        for changed in ('note:q note:p', 'note:p note:q changed'):
            self.assertNotEqual(a['normalized'], h.input_digests(changed, ['note:p', 'note:q'])['normalized'])
