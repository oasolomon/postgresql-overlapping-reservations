"""Database-free tests for the workload runner. Run: python test_run_experiment.py"""

from datetime import datetime, timedelta, timezone
import unittest

from run_experiment import (
    CONCENTRATED_RESOURCES, HORIZON_START, SLOT, audit_run, build_plan, generate_requests,
    horizon_slots, partition_requests, percentile, run_is_clean, summarize_run,
)


T0 = datetime(2031, 1, 1, 10, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


def record(index, status, reservation_id=None, retries=0, latency_ms=1.0):
    return {"index": index, "status": status, "reservation_id": reservation_id,
            "retries": retries, "latency_ms": latency_ms}


class RequestGeneration(unittest.TestCase):
    def test_same_inputs_give_identical_requests(self):
        self.assertEqual(generate_requests("spread", 200, 7), generate_requests("spread", 200, 7))

    def test_different_repeat_seed_changes_requests(self):
        self.assertNotEqual(generate_requests("spread", 200, 1), generate_requests("spread", 200, 2))

    def test_concentrated_workload_uses_only_few_resources(self):
        used = {item[2] for item in generate_requests("concentrated", 500, 1)}
        self.assertEqual(used, set(range(CONCENTRATED_RESOURCES)))

    def test_spread_workload_uses_many_resources(self):
        used = {item[2] for item in generate_requests("spread", 2000, 1)}
        self.assertGreater(len(used), CONCENTRATED_RESOURCES * 10)

    def test_every_interval_is_valid(self):
        self.assertTrue(all(item[4] > item[3] for item in generate_requests("spread", 500, 1)))

    def test_booking_period_grows_with_request_count(self):
        self.assertEqual(horizon_slots(4000), 4 * horizon_slots(1000))

    def test_requests_use_the_scaled_booking_period(self):
        starts = [item[3] for item in generate_requests("concentrated", 4000, 1)]
        limit = HORIZON_START + SLOT * horizon_slots(4000)
        self.assertLess(max(starts), limit)
        self.assertGreater(max(starts), HORIZON_START + SLOT * horizon_slots(1000))

    def test_partition_assigns_each_request_exactly_once(self):
        requests = generate_requests("spread", 101, 1)
        parts = partition_requests(requests, 8)
        self.assertEqual(len(parts), 8)
        self.assertEqual(sorted(i[0] for part in parts for i in part), list(range(101)))
        self.assertLessEqual(max(map(len, parts)) - min(map(len, parts)), 1)


class Plan(unittest.TestCase):
    def test_plan_covers_every_condition(self):
        plan = build_plan(["a", "b", "c"], ["spread", "concentrated"], [1, 4, 8], 3)
        self.assertEqual(len(plan), 54)
        keys = {(r["repeat"], r["workload"], r["clients"], r["strategy"]) for r in plan}
        self.assertEqual(len(keys), 54)

    def test_each_strategy_takes_each_position_across_repeats(self):
        plan = build_plan(["a", "b", "c"], ["spread"], [1], 3)
        orders = [[r["strategy"] for r in plan if r["repeat"] == repeat] for repeat in range(3)]
        for position in range(3):
            self.assertEqual({order[position] for order in orders}, {"a", "b", "c"})


class Metrics(unittest.TestCase):
    def test_percentile_uses_nearest_rank(self):
        values = list(range(1, 101))
        self.assertEqual(percentile(values, 0.50), 50)
        self.assertEqual(percentile(values, 0.95), 95)

    def test_summary_separates_outcomes(self):
        records = [record(0, "accepted", 1, retries=2, latency_ms=10), record(1, "rejected_conflict", latency_ms=20),
                   record(2, "failed_retries_exhausted", latency_ms=30), record(3, "technical_error", latency_ms=40)]
        summary = summarize_run(records, elapsed_seconds=2.0)
        self.assertEqual((summary["accepted"], summary["rejected_conflict"],
                          summary["failed_retries_exhausted"], summary["technical_errors"]), (1, 1, 1, 1))
        self.assertEqual(summary["retries"], 2)
        self.assertEqual(summary["throughput_rps"], 2.0)
        self.assertEqual(summary["accepted_per_second"], 0.5)


class RunStatus(unittest.TestCase):
    def test_exhausted_retries_are_a_measured_outcome(self):
        self.assertTrue(run_is_clean({"audit": {"passed": True}, "technical_errors": 0,
                                      "failed_retries_exhausted": 3}))

    def test_technical_error_is_not_clean(self):
        self.assertFalse(run_is_clean({"audit": {"passed": True}, "technical_errors": 1,
                                       "failed_retries_exhausted": 0}))

    def test_failed_audit_is_not_clean(self):
        self.assertFalse(run_is_clean({"audit": {"passed": False}, "technical_errors": 0,
                                       "failed_retries_exhausted": 0}))


class Audit(unittest.TestCase):
    def test_adjacent_bookings_are_clean(self):
        requests = {0: (1, T0, T0 + HOUR), 1: (1, T0 + HOUR, T0 + 2 * HOUR)}
        records = [record(0, "accepted", 10), record(1, "accepted", 11)]
        committed = [(10, 1, T0, T0 + HOUR), (11, 1, T0 + HOUR, T0 + 2 * HOUR)]
        self.assertTrue(audit_run(requests, records, committed)["passed"])

    def test_detects_committed_overlap(self):
        requests = {0: (1, T0, T0 + HOUR), 1: (1, T0, T0 + HOUR)}
        records = [record(0, "accepted", 10), record(1, "accepted", 11)]
        committed = [(10, 1, T0, T0 + HOUR), (11, 1, T0, T0 + HOUR)]
        audit = audit_run(requests, records, committed)
        self.assertEqual(audit["overlap_pairs"], 1)
        self.assertFalse(audit["passed"])

    def test_same_time_on_different_resources_is_not_overlap(self):
        requests = {0: (1, T0, T0 + HOUR), 1: (2, T0, T0 + HOUR)}
        records = [record(0, "accepted", 10), record(1, "accepted", 11)]
        committed = [(10, 1, T0, T0 + HOUR), (11, 2, T0, T0 + HOUR)]
        self.assertEqual(audit_run(requests, records, committed)["overlap_pairs"], 0)

    def test_detects_rejection_without_a_real_conflict(self):
        requests = {0: (1, T0, T0 + HOUR), 1: (1, T0 + HOUR, T0 + 2 * HOUR)}
        records = [record(0, "accepted", 10), record(1, "rejected_conflict")]
        audit = audit_run(requests, records, [(10, 1, T0, T0 + HOUR)])
        self.assertEqual(audit["false_rejections"], 1)
        self.assertFalse(audit["passed"])

    def test_rejection_inside_a_longer_earlier_booking_is_valid(self):
        requests = {0: (1, T0, T0 + 10 * HOUR), 1: (1, T0 + HOUR, T0 + 2 * HOUR), 2: (1, T0 + 5 * HOUR, T0 + 6 * HOUR)}
        records = [record(0, "accepted", 10), record(1, "accepted", 11), record(2, "rejected_conflict")]
        committed = [(10, 1, T0, T0 + 10 * HOUR), (11, 1, T0 + HOUR, T0 + 2 * HOUR)]
        self.assertEqual(audit_run(requests, records, committed)["false_rejections"], 0)

    def test_detects_reported_booking_missing_from_database(self):
        requests = {0: (1, T0, T0 + HOUR)}
        audit = audit_run(requests, [record(0, "accepted", 10)], [])
        self.assertEqual(audit["lost_bookings"], 1)
        self.assertFalse(audit["passed"])

    def test_detects_database_row_not_reported_as_accepted(self):
        requests = {0: (1, T0, T0 + HOUR)}
        audit = audit_run(requests, [record(0, "rejected_conflict")], [(10, 1, T0, T0 + HOUR)])
        self.assertEqual(audit["unreported_bookings"], 1)
        self.assertFalse(audit["passed"])


if __name__ == "__main__":
    unittest.main()
