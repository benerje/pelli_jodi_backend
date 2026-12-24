# Performance tests

The load scenario lives in [`loadtests/locustfile.py`](../../loadtests/locustfile.py) so it can be
run against a deployed environment without importing the test suite.

- Locust scenarios: password login, profile creation, discovery, recommendations, dashboard,
  notifications, conversations, own profile, subscription plans, health.
- Measured results, objectives and the reproducer: [`docs/performance.md`](../../docs/performance.md).
- k6 can run the same API mix if preferred; the objectives (cached read p95 < 150 ms,
  database-backed p95 < 300 ms, auth p95 < 300 ms) are the acceptance thresholds.
