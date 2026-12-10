"""Contract tests for the Redis rate-limit backend.

Runs only when COMPLIANCE_TEST_REDIS_URL points at a reachable Redis. The
scaling workflow starts one; the default suite skips these tests.
"""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor

from app.core.workflow_limits import RedisWorkflowLimiter


REDIS_URL = os.environ.get("COMPLIANCE_TEST_REDIS_URL", "")


def _redis_available() -> bool:
    if not REDIS_URL:
        return False
    try:
        import redis

        client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        client.ping()
        client.close()
    except Exception:
        return False
    return True


@unittest.skipUnless(_redis_available(), "set COMPLIANCE_TEST_REDIS_URL to a reachable Redis")
class RedisWorkflowLimiterTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.limiter = RedisWorkflowLimiter(REDIS_URL, clock=lambda: self.now[0])
        self.limiter.requests.clear()

    def tearDown(self):
        self.limiter.requests.clear()
        self.limiter.client.close()

    def test_reserve_and_release(self):
        retry, first = self.limiter.reserve([("alice", "upload", 2)])
        self.assertEqual(retry, 0)
        self.assertEqual(len(first), 1)
        retry, second = self.limiter.reserve([("alice", "upload", 2)])
        self.assertEqual(retry, 0)
        self.assertEqual(len(second), 1)

        retry, blocked = self.limiter.reserve([("alice", "upload", 2)])
        self.assertGreaterEqual(retry, 1)
        self.assertEqual(blocked, [])

        self.limiter.release(first)
        retry, third = self.limiter.reserve([("alice", "upload", 2)])
        self.assertEqual((retry, len(third)), (0, 1))
        self.limiter.release(second + third)

    def test_multi_bucket_reservation_is_all_or_nothing(self):
        retry, first = self.limiter.reserve([
            ("alice", "upload", 2),
            ("alice", "login", 1),
        ])
        self.assertEqual(retry, 0)
        self.assertEqual(len(first), 2)

        retry, blocked = self.limiter.reserve([
            ("alice", "upload", 2),
            ("alice", "login", 1),
        ])
        self.assertGreaterEqual(retry, 1)
        self.assertEqual(blocked, [])

        # The failed multi-bucket call must not consume the upload budget.
        retry, upload = self.limiter.reserve([("alice", "upload", 2)])
        self.assertEqual((retry, len(upload)), (0, 1))
        self.limiter.release(first + upload)

    def test_window_expiry_allows_new_reservations(self):
        retry, first = self.limiter.reserve([("alice", "search", 1)])
        self.assertEqual((retry, len(first)), (0, 1))
        self.assertGreaterEqual(
            self.limiter.reserve([("alice", "search", 1)])[0], 1
        )
        self.now[0] += 61
        retry, second = self.limiter.reserve([("alice", "search", 1)])
        self.assertEqual((retry, len(second)), (0, 1))
        self.limiter.release(second)

    def test_blocked_for_does_not_consume_budget(self):
        self.assertEqual(self.limiter.blocked_for("alice", "upload", 1), 0)
        self.assertEqual(self.limiter.blocked_for("alice", "upload", 1), 0)
        retry, reservation = self.limiter.reserve([("alice", "upload", 1)])
        self.assertEqual((retry, len(reservation)), (0, 1))
        self.assertGreaterEqual(self.limiter.blocked_for("alice", "upload", 1), 1)
        self.limiter.release(reservation)

    def test_clear_removes_a_bucket(self):
        retry, reservation = self.limiter.reserve([("alice", "upload", 1)])
        self.assertEqual((retry, len(reservation)), (0, 1))
        self.limiter.clear("alice", "upload")
        retry, replacement = self.limiter.reserve([("alice", "upload", 1)])
        self.assertEqual((retry, len(replacement)), (0, 1))
        self.limiter.release(replacement)

    def test_concurrent_reservations_respect_one_limit(self):
        def attempt(_: int):
            return self.limiter.reserve([("alice", "concurrent", 5)])

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(attempt, range(10)))
        accepted = [reservation for retry, reservation in results if retry == 0]
        rejected = [retry for retry, reservation in results if retry > 0]
        self.assertEqual(len(accepted), 5)
        self.assertEqual(len(rejected), 5)
        for reservation in accepted:
            self.limiter.release(reservation)

    def test_non_positive_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            self.limiter.reserve([("alice", "upload", 0)])


if __name__ == "__main__":
    unittest.main()
