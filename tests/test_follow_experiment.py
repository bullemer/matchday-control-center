import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import camera_control as cc
import follow_experiment as fe

RATED = {'online': True, 'score': 60, 'ball': {'part': 0.2}, 'action': {'part': 0.5}}


def phone(detector, tracking=True, **tuning):
    return {'app': 'touchline 0.1.0', 'control': {'tracking': tracking}, 'detector': detector,
            'tuning_active': tuning, 'models': ['a', 'b']}


class FollowExperimentTests(unittest.TestCase):
    def setUp(self):
        cc.reset()
        fe.reset()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name) / 'follow-experiment.csv'
        for target, name, value in ((fe, 'LOG_FILE', self.log), (cc, 'TUNING_FILE', None),
                                    (fe, '_shuffle', lambda order: None)):
            patcher = patch.object(target, name, value)
            patcher.start(); self.addCleanup(patcher.stop)

    def run_block(self, t0, report, score, seconds=60):
        for step in range(int(fe.SETTLE_S), seconds):
            fe.add('cam1', dict(RATED, score=score), report, t0 + step)

    def test_variants_take_turns_and_scores_stay_apart(self):
        variants = [{'label': 'A', 'detector': 'a'}, {'label': 'B', 'detector': 'b'}]
        fe.start('cam1', variants, 60, now=0)
        self.assertEqual(cc.get_detector('cam1'), 'a')
        self.run_block(0, phone('a'), 40)
        fe.add('cam1', RATED, phone('a'), 60)                 # the block is over: on to B
        self.assertEqual(cc.get_detector('cam1'), 'b')
        self.run_block(60, phone('b'), 80)
        fe.add('cam1', RATED, phone('b'), 120)
        self.assertEqual(cc.get_detector('cam1'), 'a')        # a new round
        table = fe.status('cam1', now=121)
        self.assertEqual([(row['label'], row['score'], row['blocks']) for row in table['variants']],
                         [('B', 80.0, 1), ('A', 40.0, 1)])    # best first
        self.assertEqual(table['rounds'], 1)
        self.assertEqual(len(self.log.read_text().splitlines()), 3)

    def test_only_confirmed_following_pictures_count(self):
        fe.start('cam1', [{'label': 'A', 'detector': 'a'}, {'label': 'B', 'detector': 'b'}], 60, now=0)
        self.run_block(0, phone('b'), 90)                     # the phone still runs the other model
        self.run_block(0.5, phone('a', tracking=False), 90)   # nobody follows
        fe.add('cam1', RATED, phone('a'), 60)
        table = fe.status('cam1', now=61)
        self.assertEqual(sum(row['blocks'] for row in table['variants']), 0)

    def test_settle_time_is_left_out(self):
        fe.start('cam1', [{'label': 'A', 'detector': 'a'}, {'label': 'B', 'detector': 'b'}], 60, now=0)
        for second in range(int(fe.SETTLE_S)):
            fe.add('cam1', dict(RATED, score=0), phone('a'), second)
        self.assertEqual(fe.status('cam1', now=10)['rated'], 0)
        self.assertTrue(fe.status('cam1', now=10)['settling'])

    def test_failed_frames_cannot_score_the_selected_model(self):
        variants = [{'label': 'A', 'detector': 'a'}, {'label': 'B', 'detector': 'b'}]
        fe.start('cam1', variants, 60, now=0)
        report = dict(phone('a'), detector_problem='Unsupported output')
        self.run_block(0, report, 100)
        self.assertEqual(fe.status('cam1', now=59)['rated'], 0)

    def test_tuning_variants_and_stop_puts_everything_back(self):
        cc.set_tuning('cam1', {'follow_gain': 40, 'analysis_hz': 5})
        cc.set_detector('cam1', 'a')
        variants = [{'label': 'slow', 'tuning': {'follow_max_deg_s': 10}},
                    {'label': 'fast', 'tuning': {'follow_max_deg_s': 25, 'follow_gain': 60}}]
        fe.start('cam1', variants, 60, now=0)
        self.assertEqual(cc.get_tuning('cam1'), {'follow_gain': 40, 'analysis_hz': 5, 'follow_max_deg_s': 10})
        self.run_block(0, phone('a', follow_max_deg_s=10), 50)
        fe.add('cam1', RATED, phone('a'), 60)
        self.assertEqual(cc.get_tuning('cam1'), {'follow_gain': 60, 'analysis_hz': 5, 'follow_max_deg_s': 25})
        self.run_block(60, phone('a', follow_max_deg_s=25, follow_gain=60), 70)
        table = fe.stop('cam1', now=120)                      # the running block still counts
        self.assertFalse(table['running'])
        self.assertEqual(table['variants'][0]['label'], 'fast')
        self.assertEqual(cc.get_tuning('cam1'), {'follow_gain': 40, 'analysis_hz': 5})
        self.assertEqual(cc.get_detector('cam1'), 'a')

    def test_refuses_what_cannot_be_compared(self):
        cc.record_report('cam1', {'models': ['a', 'b']})
        for variants in ([{'label': 'A', 'detector': 'a'}],
                         [{'label': 'A', 'detector': 'a'}, {'label': 'A', 'detector': 'b'}],
                         [{'label': 'A', 'detector': 'a'}, {'label': 'B', 'detector': 'missing'}],
                         [{'label': 'A', 'detector': 'a'}, {'label': 'B'}]):
            with self.assertRaises(ValueError):
                fe.start('cam1', variants, 60, now=0)
        with self.assertRaises(ValueError):
            fe.start('cam1', [{'label': 'A', 'detector': 'a'}, {'label': 'B', 'detector': 'b'}], 5, now=0)
        fe.start('cam1', [{'label': 'A', 'detector': 'a'}, {'label': 'B', 'detector': 'b'}], 60, now=0)
        with self.assertRaises(ValueError):
            fe.start('cam1', [{'label': 'A', 'detector': 'a'}, {'label': 'B', 'detector': 'b'}], 60, now=1)


if __name__ == '__main__':
    unittest.main()
