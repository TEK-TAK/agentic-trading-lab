"""Verify isolated CPU training target: 1 job, 2 threads, 2 GiB cap, cancellation, budget failure, no book writes, clean CLI."""

from datetime import UTC, datetime
import importlib.util
import os
from pathlib import Path
from threading import Barrier, Event, Thread
from time import sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

from agentic_trading_lab.cpu_training import (
    TWO_GIB_BYTES,
    ResourceLimitExceeded,
    ResourceSample,
    TrainingBudget,
    run_bounded_cpu_job,
    sample_resources,
    verify_training_isolation,
)

HAS_TRAINING_EXTRAS = all(
    importlib.util.find_spec(pkg) is not None for pkg in ("torch", "gymnasium", "stable_baselines3")
)


class CpuTrainingIsolationUnitTests(unittest.TestCase):
    def test_forbids_gateway_and_operational_write_env_vars(self):
        for bad_var in ("DATABASE_URL", "RESEARCH_CHECKPOINT_URL", "OMNIROUTE_URL", "UPSTOX_ACCESS_TOKEN_FILE"):
            with self.assertRaisesRegex(PermissionError, bad_var):
                verify_training_isolation(environ={bad_var: "forbidden-value"})

    def test_resource_sampler_reads_guest_and_process_counters_without_mutation(self):
        snap = sample_resources()
        self.assertGreater(snap.process_rss_bytes, 0)
        self.assertIsNotNone(snap.guest_mem_total_bytes)
        self.assertIsNotNone(snap.guest_mem_available_bytes)


@unittest.skipUnless(HAS_TRAINING_EXTRAS, "Run inside agentic-trading-lab-training image.")
class CpuTrainingHarnessTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))

    def test_offline_startup_two_threads_and_single_job_gate(self):
        entered = Barrier(2)
        release_first = Event()
        errors: list[Exception] = []

        def first_workload(monitor, torch):
            self.assertEqual(torch.get_num_threads(), 2)
            self.assertFalse(torch.cuda.is_available())
            monitor.check_step()
            entered.wait(timeout=5.0)
            release_first.wait(timeout=5.0)
            x = torch.ones((8, 8), dtype=torch.float32)
            return {"norm": float((x @ x).sum().item())}

        holder: list = []

        def bg():
            holder.append(run_bounded_cpu_job(
                job_id="job-primary",
                seed=7,
                environ={},
                workload=first_workload,
            ))

        worker = Thread(target=bg)
        worker.start()
        entered.wait(timeout=5.0)

        # Second concurrent job must fail closed immediately
        try:
            run_bounded_cpu_job(
                job_id="job-concurrent",
                seed=8,
                environ={},
                workload=lambda m, t: {"ok": 1},
            )
        except ResourceLimitExceeded as exc:
            errors.append(exc)
        finally:
            release_first.set()
            worker.join(timeout=5.0)

        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].limit_kind, "concurrent_jobs")
        self.assertEqual(holder[0].status, "completed")
        self.assertEqual(holder[0].cpu_threads_configured, 2)
        self.assertEqual(holder[0].budget.memory_limit_bytes, TWO_GIB_BYTES)
        self.assertFalse(holder[0].active_policy_changed)
        self.assertEqual(holder[0].operational_book_writes, 0)
        self.assertFalse(holder[0].wsl_settings_changed)

    def test_cancellation_stops_cleanly_and_reports_incomplete_evidence(self):
        cancel = Event()

        def cancellable(monitor, torch):
            for step in range(20):
                if step == 3:
                    cancel.set()
                monitor.check_step()
                _ = torch.zeros((16, 16))
            return {"done": 1}

        receipt = run_bounded_cpu_job(
            job_id="job-cancel-01",
            seed=42,
            cancel_event=cancel,
            environ={},
            workload=cancellable,
        )
        self.assertEqual(receipt.status, "cancelled")
        self.assertEqual(receipt.judgement, "incomplete_evidence")
        self.assertEqual(receipt.steps_completed, 3)
        self.assertFalse(receipt.active_policy_changed)
        self.assertFalse(receipt.wsl_settings_changed)

    def test_memory_time_and_step_ceilings_stop_and_release_lock_for_next_job(self):
        # 1. Step ceiling
        step_rec = run_bounded_cpu_job(
            job_id="job-step-cap",
            seed=1,
            budget=TrainingBudget(max_steps=4),
            environ={},
            workload=lambda m, _: [m.check_step() for _ in range(10)] and {},
        )
        self.assertEqual((step_rec.status, step_rec.limit_kind, step_rec.judgement), ("budget_exceeded", "trial_count", "incomplete_evidence"))
        self.assertEqual(step_rec.steps_completed, 4)

        # 2. Wall-time ceiling
        def slow_work(m, _):
            m.check_step()
            sleep(0.06)
            m.check_step()
            return {}

        time_rec = run_bounded_cpu_job(
            job_id="job-time-cap",
            seed=2,
            budget=TrainingBudget(max_wall_seconds=0.03),
            environ={},
            workload=slow_work,
        )
        self.assertEqual((time_rec.status, time_rec.limit_kind, time_rec.judgement), ("budget_exceeded", "wall_time", "incomplete_evidence"))

        # 3. Memory ceiling (simulated 2 GiB breach via probe without OOM-killing host)
        calls = 0

        def fake_mem() -> ResourceSample:
            nonlocal calls
            calls += 1
            rss = TWO_GIB_BYTES + 1024 if calls >= 3 else 128 * 1024 * 1024
            return ResourceSample(
                sampled_at=datetime.now(UTC),
                process_rss_bytes=rss,
                cgroup_current_bytes=rss,
                cgroup_max_bytes=TWO_GIB_BYTES,
                guest_mem_total_bytes=16 * 1024**3,
                guest_mem_available_bytes=6 * 1024**3,
                guest_swap_used_bytes=0,
            )

        mem_rec = run_bounded_cpu_job(
            job_id="job-mem-cap",
            seed=3,
            budget=TrainingBudget(memory_limit_bytes=TWO_GIB_BYTES),
            environ={},
            memory_probe=fake_mem,
            workload=lambda m, _: (m.check_step(), m.check_step()) and {},
        )
        self.assertEqual((mem_rec.status, mem_rec.limit_kind, mem_rec.judgement), ("budget_exceeded", "memory", "incomplete_evidence"))

        # Verify lock was cleanly released after all 3 failures
        after_rec = run_bounded_cpu_job(
            job_id="job-after-failures",
            seed=4,
            environ={},
            workload=lambda m, _: m.check_step() and {"ok": 1},
        )
        self.assertEqual(after_rec.status, "completed")


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class CpuTrainingDatabaseRoleGuardTests(unittest.TestCase):
    def test_rejects_checkpoint_and_review_roles_while_allowing_trial_role(self):
        import psycopg
        from psycopg import sql
        from agentic_trading_lab.migration_runner import migrate_research_database

        socket = "host=/run/r2p-test connect_timeout=3"
        role_db = f"train_role_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(role_db)))
            for role in ("r2p_reader", "r2p_checkpoint", "r2p_tracking", "r2p_ingest", "r2p_trial", "r2p_review"):
                owner.execute(sql.SQL(
                    "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {}) "
                    "THEN CREATE ROLE {} LOGIN NOINHERIT; END IF; END $$"
                ).format(sql.Literal(role), sql.Identifier(role)))
        base_dsn = f"{socket} dbname={role_db}"
        migrate_research_database(base_dsn)
        access_sql = Path("scripts/supervised-access.sql").read_text().replace(
            "\\set ON_ERROR_STOP on\n", ""
        ).replace(
            "current_setting('cluster_name') <> 'r2p-supervised-test'",
            "current_setting('cluster_name') <> 'r2p-migration-test'",
        ).replace(
            "current_database() <> 'postgres'", f"current_database() <> '{role_db}'"
        ).replace(
            "current_user <> 'postgres'", "current_user <> 'www-data'"
        ).replace(
            "ON DATABASE postgres", f"ON DATABASE {role_db}"
        ).replace(
            "IN DATABASE postgres", f"IN DATABASE {role_db}"
        )
        with psycopg.connect(base_dsn, autocommit=True) as conn:
            conn.execute(access_sql)

        # Operational book-writer (r2p_checkpoint) and reviewer (r2p_review) MUST be rejected!
        for forbidden_role in ("r2p_checkpoint", "r2p_review", "r2p_ingest"):
            with self.assertRaisesRegex(PermissionError, "operational write access"):
                verify_training_isolation(
                    trial_dsn=f"{base_dsn} options='-c role={forbidden_role}'",
                    environ={},
                )

        # Isolated trial role (r2p_trial) and read-only role (r2p_reader) have zero operational book-write privileges
        verify_training_isolation(trial_dsn=f"{base_dsn} options='-c role=r2p_trial'", environ={})
        verify_training_isolation(trial_dsn=f"{base_dsn} options='-c role=r2p_reader'", environ={})


if __name__ == "__main__":
    unittest.main()
