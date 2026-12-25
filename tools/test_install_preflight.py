import json
import unittest

from install_preflight import classify, replay


class UsageTests(unittest.TestCase):
    def test_levels(self):
        usage = dict(input_tokens=9, output_tokens=3)
        turn = dict(type='turn.completed', usage=usage)
        self.assertEqual(classify(json.dumps(turn), [])['level'], 'turn_only')
        self.assertEqual(classify(json.dumps(turn), [], whole_run=True)['level'], 'total_only')
        request = dict(type='request.completed', request_id='r', usage=usage)
        self.assertEqual(classify(json.dumps(request), ['r'])['level'], 'total_only')
        self.assertEqual(classify(json.dumps(request), [])['level'], 'unverified')
        self.assertEqual(classify('{', [])['level'], 'unverified')

    def test_invalid(self):
        row = dict(type='request.completed', request_id='r', usage=dict(input_tokens=9, output_tokens=3))
        for other in [dict(row, usage=dict(input_tokens=2, output_tokens=2)),
                      dict(type='session.completed', total_tokens=10),
                      dict(type='unknown', usage=row['usage'])]:
            self.assertEqual(classify(json.dumps(row)+'\n'+json.dumps(other), ['r'])['level'], 'unverified')

    def test_replay(self):
        result = replay()
        self.assertEqual(result['requests']['total'], 1230)
        self.assertEqual(result['requests']['cached'], 460)
        self.assertEqual(result['timeout'], 'unverified')

    def test_duplicate_json_counter(self):
        raw = ('{"type":"request.completed","request_id":"a",'
               '"usage":{"input_tokens":100,"input_tokens":1,"output_tokens":5}}')
        self.assertEqual(classify(raw, ['a'])['level'], 'unverified')

    def test_whole_turn_ambiguous(self):
        turn = json.dumps(dict(type='turn.completed', usage=dict(input_tokens=1, output_tokens=2)))
        self.assertEqual(classify(turn+'\n'+turn, [], whole_run=True)['level'], 'unverified')
        self.assertEqual(classify(turn, ['missing'], whole_run=True)['level'], 'unverified')
