import importlib.util
import os
import unittest


REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', '..', '..')
)


def _load_check_heroku_dynos():
    script_path = os.path.join(REPO_ROOT, 'bin', 'check_heroku_dynos.py')
    spec = importlib.util.spec_from_file_location('check_heroku_dynos', script_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_heroku_dynos = _load_check_heroku_dynos()


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class TestCheckHerokuDynos(unittest.TestCase):
    def test_succeeds_when_all_formation_dynos_up_on_expected_commit(self):
        clock = FakeClock()

        def fetcher(path, api_key, extra_headers=None):
            if path == '/apps/fc-firebot/formation':
                return [
                    {'type': 'web', 'quantity': 1},
                    {'type': 'worker', 'quantity': 1},
                    {'type': 'beat', 'quantity': 1},
                ]
            if path == '/apps/fc-firebot/releases':
                return [{
                    'id': 'rel-347',
                    'version': 347,
                    'status': 'succeeded',
                    'slug': {'id': 'slug-347'},
                }]
            if path == '/apps/fc-firebot/slugs/slug-347':
                return {'commit': 'abcdef1234567890'}
            if path == '/apps/fc-firebot/dynos':
                return [
                    {'name': 'web.1', 'type': 'web', 'state': 'up', 'release': {'id': 'rel-347', 'version': 347}},
                    {'name': 'worker.1', 'type': 'worker', 'state': 'up', 'release': {'id': 'rel-347', 'version': 347}},
                    {'name': 'beat.1', 'type': 'beat', 'state': 'up', 'release': {'id': 'rel-347', 'version': 347}},
                ]
            raise AssertionError(f'Unexpected path: {path}')

        result = check_heroku_dynos.wait_for_dynos(
            app='fc-firebot',
            api_key='test-key',
            expected_commit='abcdef1234567890',
            timeout_seconds=30,
            interval_seconds=5,
            fetcher=fetcher,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )
        self.assertEqual(result['release_version'], 347)
        self.assertEqual(clock.now, 0.0)

    def test_polls_until_starting_dynos_reach_up(self):
        clock = FakeClock()
        dyno_calls = {'count': 0}

        def fetcher(path, api_key, extra_headers=None):
            if path == '/apps/fc-firebot/formation':
                return [
                    {'type': 'web', 'quantity': 1},
                    {'type': 'worker', 'quantity': 1},
                ]
            if path == '/apps/fc-firebot/releases':
                return [{
                    'id': 'rel-347',
                    'version': 347,
                    'status': 'succeeded',
                    'slug': {'id': 'slug-347'},
                }]
            if path == '/apps/fc-firebot/slugs/slug-347':
                return {'commit': 'abcdef1234567890'}
            if path == '/apps/fc-firebot/dynos':
                dyno_calls['count'] += 1
                worker_state = 'starting' if dyno_calls['count'] < 3 else 'up'
                return [
                    {'name': 'web.1', 'type': 'web', 'state': 'up', 'release': {'id': 'rel-347', 'version': 347}},
                    {'name': 'worker.1', 'type': 'worker', 'state': worker_state, 'release': {'id': 'rel-347', 'version': 347}},
                ]
            raise AssertionError(f'Unexpected path: {path}')

        result = check_heroku_dynos.wait_for_dynos(
            app='fc-firebot',
            api_key='test-key',
            expected_commit='abcdef1234567890',
            timeout_seconds=30,
            interval_seconds=5,
            fetcher=fetcher,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )
        self.assertEqual(result['release_version'], 347)
        self.assertEqual(dyno_calls['count'], 3)
        self.assertEqual(clock.now, 10.0)

    def test_fails_immediately_on_crashed_dyno(self):
        clock = FakeClock()

        def fetcher(path, api_key, extra_headers=None):
            if path == '/apps/fc-firebot/formation':
                return [{'type': 'worker', 'quantity': 1}]
            if path == '/apps/fc-firebot/releases':
                return [{'id': 'rel-347', 'version': 347, 'status': 'succeeded'}]
            if path == '/apps/fc-firebot/dynos':
                return [
                    {'name': 'worker.1', 'type': 'worker', 'state': 'crashed', 'release': {'id': 'rel-347', 'version': 347}},
                ]
            raise AssertionError(f'Unexpected path: {path}')

        with self.assertRaises(RuntimeError) as ctx:
            check_heroku_dynos.wait_for_dynos(
                app='fc-firebot',
                api_key='test-key',
                timeout_seconds=30,
                interval_seconds=5,
                fetcher=fetcher,
                monotonic=clock.monotonic,
                sleep=clock.sleep,
            )
        self.assertIn('worker.1', str(ctx.exception))
        self.assertEqual(clock.now, 0.0)

    def test_fails_immediately_on_failed_release(self):
        clock = FakeClock()

        def fetcher(path, api_key, extra_headers=None):
            if path == '/apps/fc-firebot/formation':
                return [{'type': 'web', 'quantity': 1}]
            if path == '/apps/fc-firebot/releases':
                return [{'id': 'rel-347', 'version': 347, 'status': 'failed'}]
            raise AssertionError(f'Unexpected path: {path}')

        with self.assertRaises(RuntimeError) as ctx:
            check_heroku_dynos.wait_for_dynos(
                app='fc-firebot',
                api_key='test-key',
                timeout_seconds=30,
                interval_seconds=5,
                fetcher=fetcher,
                monotonic=clock.monotonic,
                sleep=clock.sleep,
            )
        self.assertIn('v347', str(ctx.exception))

    def test_times_out_if_dynos_never_come_up(self):
        clock = FakeClock()

        def fetcher(path, api_key, extra_headers=None):
            if path == '/apps/fc-firebot/formation':
                return [{'type': 'web', 'quantity': 1}]
            if path == '/apps/fc-firebot/releases':
                return [{'id': 'rel-347', 'version': 347, 'status': 'succeeded'}]
            if path == '/apps/fc-firebot/dynos':
                return [
                    {'name': 'web.1', 'type': 'web', 'state': 'starting', 'release': {'id': 'rel-347', 'version': 347}},
                ]
            raise AssertionError(f'Unexpected path: {path}')

        with self.assertRaises(TimeoutError):
            check_heroku_dynos.wait_for_dynos(
                app='fc-firebot',
                api_key='test-key',
                timeout_seconds=10,
                interval_seconds=5,
                fetcher=fetcher,
                monotonic=clock.monotonic,
                sleep=clock.sleep,
            )


class TestDeployConfig(unittest.TestCase):
    def test_procfile_bounds_worker_concurrency(self):
        procfile_path = os.path.join(REPO_ROOT, 'Procfile')
        with open(procfile_path, 'r') as f:
            lines = {
                line.split(':', 1)[0].strip(): line.split(':', 1)[1].strip()
                for line in f
                if ':' in line and not line.strip().startswith('#')
            }
        self.assertIn('worker', lines)
        self.assertIn('--concurrency=', lines['worker'])
        self.assertIn('--max-tasks-per-child=', lines['worker'])

    def test_circleci_removed(self):
        self.assertFalse(os.path.exists(os.path.join(REPO_ROOT, '.circleci')))
