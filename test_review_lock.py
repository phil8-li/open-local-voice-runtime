"""Lock and reviewer input contract, also run against the receiver."""
import json
from pathlib import Path
import threading
import unittest

from local_voice_runtime.review import ReviewController

DATA = json.loads((Path(__file__).parent / 'fixtures/review-lock-parity.json').read_text(encoding='utf-8'))


class ReviewLockTests(unittest.TestCase):
    def test_parity(self):
        for case in DATA['cases']:
            when = case['lock']
            entered, release, calls = threading.Event(), threading.Event(), []

            def review(request):
                calls.append(request)
                entered.set()
                if when == 'during':
                    release.wait(5)
                return [DATA['edit']]

            with self.subTest(when=when), ReviewController(review) as controller:
                if when == 'before':
                    self.assertEqual(controller.lock('a').state, 'listening')
                choices = list(DATA['alternatives'])
                controller.commit('a', DATA['text'], alternatives=choices, context=DATA['context'])
                choices.clear()
                if when == 'during':
                    self.assertTrue(entered.wait(5))
                else:
                    self.assertTrue(controller.wait(5))
                if when == 'undone':
                    self.assertTrue(controller.undo('a').can_redo)
                result = controller.lock('a')
                release.set()
                self.assertTrue(controller.wait(5))
                self.assertEqual((result.state, result.display_text), (case['state'], case['display']))
                self.assertEqual((result.error, result.can_undo, result.can_redo), (None, False, False))
                for action in (controller.lock, controller.undo, controller.redo):
                    self.assertEqual(action('a'), result)
                self.assertEqual(controller.supersede('a', 'next').state, 'skipped')
                self.assertTrue(controller.wait(5))
                if when == 'during':  # One worker: a second review is a fence for the late first answer.
                    controller.commit('b', DATA['text'])
                    self.assertTrue(controller.wait(5))
                    self.assertEqual(controller.stats()['late'], 1)
                    calls.pop()
                self.assertEqual(len(calls), case['calls'])
                if calls:
                    self.assertEqual(calls[0].alternatives, tuple(DATA['alternatives']))
                    self.assertEqual(calls[0].context, DATA['context'])
                    self.assertNotIn(DATA['context'], repr(calls[0]))
                    self.assertNotIn(DATA['alternatives'][0], repr(calls[0]))

    def test_fifo_lock_bound(self):
        with ReviewController(lambda request: []) as controller:
            for n in range(4096):
                controller.lock(str(n))
            controller.lock('0')  # Not an LRU.
            controller.lock('next')
            self.assertEqual(controller.commit('0', 'ok').state, 'committed')
            self.assertEqual(controller.commit('1', 'ok').state, 'skipped')
            self.assertEqual(controller.supersede('next', 'ok').state, 'skipped')

    def test_bad_inputs_do_not_leak(self):
        with ReviewController(lambda request: []) as controller:
            for value in ('', None, 1):
                with self.assertRaises(ValueError):
                    controller.lock(value)
            for args in ({'context': 1}, {'alternatives': 'secret'}, {'alternatives': [1]}):
                with self.assertRaises(ValueError) as raised:
                    controller.commit('a', 'secret', **args)
                self.assertNotIn('secret', str(raised.exception))
