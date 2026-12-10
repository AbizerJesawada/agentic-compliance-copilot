"""Cutover readiness gates."""

import unittest
from types import SimpleNamespace

from app.services.cutover_readiness import assert_ready, readiness_report


def config(**overrides):
    values = dict(
        storage_backend="sqlite", postgres_url="", identity_backend="sqlite",
        rate_limit_backend="sqlite", redis_url="", s3_endpoint="",
        s3_access_key="", s3_secret_key="", s3_bucket="",
    )
    values.update(overrides)
    return SimpleNamespace(**values)


class ReadinessTests(unittest.TestCase):
    def test_sqlite_is_ready(self):
        self.assertTrue(readiness_report(config())["ready"])

    def test_postgres_requires_all_dependencies(self):
        report = readiness_report(config(storage_backend="postgres"))
        self.assertFalse(report["ready"])
        self.assertFalse(report["checks"]["postgres_url"])
        self.assertFalse(report["checks"]["identity_postgres"])
        self.assertFalse(report["checks"]["rate_limit_redis"])
        self.assertFalse(report["checks"]["object_storage"])
        with self.assertRaises(RuntimeError):
            assert_ready(config(storage_backend="postgres"))

    def test_complete_postgres_configuration_is_ready(self):
        report = readiness_report(config(
            storage_backend="postgres", postgres_url="postgresql://db",
            identity_backend="postgres", rate_limit_backend="redis",
            redis_url="redis://cache", s3_endpoint="http://s3",
            s3_access_key="key", s3_secret_key="secret", s3_bucket="bucket",
        ))
        self.assertTrue(report["ready"])


if __name__ == "__main__":
    unittest.main()
