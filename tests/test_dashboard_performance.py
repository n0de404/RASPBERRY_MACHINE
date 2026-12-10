from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import server as dashboard_server


class DashboardPerformanceSafetyTests(unittest.TestCase):
    def test_pack_card_counts_current_shift_and_uses_cavities(self):
        server = dashboard_server
        now = datetime(2026, 11, 28, 6, tzinfo=timezone.utc)
        session = server.MachineSession(
            client_id="RPI-TEST",
            machine_code="M00009",
            machine_name="IMM 309",
            job_code="123",
            job_started_at="2026-11-27T12:00:00+00:00",
            pack_total=3,
            cycle_time_current="32",
            job_payload={"data": {"job_details": {"no_of_cavity": "2"}, "job": {"custom_03": "25"}}},
            product_pack_history_logs=[
                {"scanned_at": "2026-11-27T22:00:00+00:00", "scanned_pack_qty": 25},
                {"scanned_at": "2026-11-28T02:00:00+00:00", "scanned_pack_qty": 25},
                {"scanned_at": "2026-11-28T05:00:00+00:00", "scanned_pack_qty": 25},
                {"scanned_at": "2026-11-28T05:20:00+00:00", "scanned_pack_qty": 25, "voided": True},
                {"scanned_at": "2026-11-28T05:30:00+00:00", "main_job_output_qty": 0},
            ],
        )
        shifts = [{"job_code": "123", "finished_at_utc": "2026-11-28T04:00:00+00:00", "review_status": "APPROVED"}]

        progress = server._dashboard_shift_pack_progress(session, shifts, now)
        self.assertEqual(progress["pack_count"], 1)
        self.assertEqual(progress["target_packs"], 108)
        self.assertEqual(progress["units_per_shift"], 2700)
        self.assertEqual(session.pack_total, 3)

        session.product_pack_history_logs.pop(0)
        self.assertIsNone(server._dashboard_shift_pack_progress(session, shifts, now)["pack_count"])

    def test_approved_handoff_is_saved_once_and_excluded_from_pdr_totals(self):
        handoff = {
            "record_type": "OPERATOR_HANDOFF",
            "handoff_id": "OH-1",
            "reason": "QR_SHIFT_HANDOFF",
            "machine_code": "M00010",
            "job_code": "123",
            "outgoing_operator_id": "OP-1",
            "handoff_at_utc": "2026-10-02T04:00:00+00:00",
            "approved_by": "Supervisor",
        }
        server = dashboard_server
        with patch.object(server, "FINISHED_JOBS", []), patch.object(server, "save_finished_job") as save:
            self.assertFalse(server._save_approved_shift_handoff(dict(handoff, approved_by="")))
            self.assertFalse(server._save_approved_shift_handoff(dict(handoff, reason="CHANGE_OPERATOR")))
            self.assertTrue(server._save_approved_shift_handoff(handoff))
            self.assertFalse(server._save_approved_shift_handoff(handoff))
            save.assert_called_once()
            row = server.api_finished_jobs()["items"][0]
            self.assertEqual(row["review_status"], "APPROVED")
            self.assertEqual(row["approved_at_utc"], handoff["handoff_at_utc"])
            self.assertEqual(server._pdr_month_summaries()["items"], [])

    def test_live_rotation_counts_start_at_the_latest_approved_shift(self):
        now = datetime(2026, 10, 2, 6, tzinfo=timezone.utc)
        before = "2026-10-02T02:00:00+00:00"
        after = "2026-10-02T05:00:00+00:00"
        handoff_at = "2026-10-02T04:00:00+00:00"
        session = dashboard_server.MachineSession(
            client_id="RPI-TEST",
            machine_code="M00010",
            machine_name="IMM 310",
            job_code="123",
            supervisor_rotation_count=2,
            supervisor_rotation_logs=[{"checked_at_utc": value} for value in (before, after)],
            supervisor_review_logs=[{"closed_at_utc": before}],
        )
        shifts = [{"job_code": "123", "finished_at_utc": handoff_at, "review_status": "APPROVED"}]
        summary = dashboard_server._dashboard_supervisor_shift_activity(session, shifts, now)
        self.assertEqual(summary["supervisor_shift_started_at_utc"], handoff_at)
        self.assertEqual(summary["supervisor_rotation_count"], 1)
        self.assertEqual(summary["supervisor_rotation_summary_logs"][0]["checked_at_utc"], after)
        self.assertEqual(summary["supervisor_review_summary_logs"], [])
        self.assertEqual(len(session.supervisor_rotation_logs), 2)

        server = dashboard_server
        finished_shift = dict(shifts[0], machine_code="M00010", record_type="SHIFT_PARTIAL")
        with (
            patch.object(server, "SESSIONS", {"M00010": session}),
            patch.object(server, "FINISHED_JOBS", [finished_shift]),
            patch.object(server, "refresh_active_sessions_from_file"),
            patch.object(server, "utc_now", return_value=now),
        ):
            detail = server.api_session_detail("M00010", dashboard=True)["item"]
            self.assertEqual({key: detail[key] for key in summary}, summary)
            raw = server.api_session_detail("M00010")["item"]
            self.assertEqual(raw["supervisor_rotation_count"], 2)
            self.assertEqual(len(raw["supervisor_rotation_logs"]), 2)

    def test_dashboard_summary_does_not_copy_heavy_logs(self):
        session = dashboard_server.MachineSession(
            client_id="RPI-TEST",
            machine_code="M00010",
            machine_name="IMM 310",
            product_pack_history_logs=[{"pack_key": "PACK-1", "qty_q": 25}],
            client_app_logs=[{"timestamp_utc": "2026-10-02T00:00:00+00:00", "message": "test"}],
            supervisor_rotation_logs=[{"checked_at_utc": "2026-10-02T00:00:00+00:00"}],
        )

        summary = session.to_dashboard_dict()

        # Mixing jobs retain only a compact per-job summary for the live cards;
        # every full audit ledger must stay out of the dashboard payload.
        for field in dashboard_server.DASHBOARD_HEAVY_SESSION_FIELDS - {"mixing_open_jobs"}:
            self.assertNotIn(field, summary)
        self.assertEqual(summary["mixing_open_jobs"], [])
        self.assertEqual(len(session.product_pack_history_logs), 1)
        self.assertEqual(len(session.client_app_logs), 1)
        self.assertTrue(summary["summary_only"])

    def test_dashboard_and_client_share_the_rolling_supervisor_review_deadline(self):
        server = dashboard_server
        now = datetime(2026, 12, 4, 4, tzinfo=timezone.utc)
        session = server.MachineSession(
            client_id="RPI-TEST",
            machine_code="M00012",
            machine_name="IMM 312",
            job_code="123",
            job_started_at="2026-12-04T02:00:00+00:00",
            supervisor_review_logs=[
                {"status": "CLOSED", "closed_at_utc": "2026-12-04T01:00:00+00:00"},
                {"status": "OPEN", "last_updated_at_utc": "2026-12-04T03:10:00+00:00"},
                {"status": "CLOSED", "closed_at_utc": "2026-12-04T03:30:00+00:00", "resolved": False},
                {"status": "CLOSED", "closed_at_utc": "2026-12-04T04:10:00+00:00"},
            ],
        )
        key = "supervisor_review_due_at_utc"
        self.assertEqual(server._supervisor_review_schedule(session, now)[key], "2026-12-04T05:00:00+00:00")

        session.supervisor_review_logs.append({"status": "CLOSED", "closed_at_utc": "2026-12-04T03:00:00+00:00"})
        with (
            patch.object(server, "SESSIONS", {"M00012": session}),
            patch.object(server, "refresh_active_sessions_from_file"),
            patch.object(server, "_update_client_status"),
            patch.object(server, "utc_now", return_value=now),
        ):
            poll = server.api_active_sessions("RPI-TEST", "M00012")["items"][0]
            dashboard = server._dashboard_supervisor_shift_activity(session, [], now)
        self.assertEqual(poll[key], "2026-12-04T06:00:00+00:00")
        self.assertEqual(dashboard[key], poll[key])

    def test_activity_ids_are_deterministic_and_merge_is_idempotent(self):
        session = dashboard_server.MachineSession(
            client_id="RPI-TEST",
            machine_code="M00010",
            machine_name="IMM 310",
        )
        row = {
            "timestamp_utc": "2026-10-02T00:00:00+00:00",
            "source": "STATUS",
            "actor": "Operator",
            "message": "Ready",
        }

        first_id = dashboard_server._machine_activity_id(row)
        second_id = dashboard_server._machine_activity_id(dict(row))
        self.assertEqual(first_id, second_id)
        self.assertEqual(dashboard_server._merge_client_app_logs(session, [row]), 1)
        self.assertEqual(dashboard_server._merge_client_app_logs(session, [row]), 0)
        self.assertEqual(len(session.client_app_logs), 1)
        self.assertEqual(session.client_app_logs[0]["activity_id"], first_id)

    def test_periodic_transport_noise_is_not_merged_into_activity(self):
        session = dashboard_server.MachineSession(
            client_id="RPI-TEST",
            machine_code="M00010",
            machine_name="IMM 310",
        )
        noisy_rows = [
            {
                "source": "SETTINGS",
                "message": "QR mapping version 2 loaded from server",
            },
            {
                "source": "STATUS",
                "message": "Server send failed: HTTPConnectionPool connection refused",
            },
        ]
        self.assertEqual(dashboard_server._normalize_client_activity_rows(noisy_rows), [])
        self.assertEqual(dashboard_server._merge_client_app_logs(session, noisy_rows), 0)
        self.assertFalse(session.client_app_logs)

    def test_machine_history_uses_durable_production_ledgers_without_app_logs(self):
        session = dashboard_server.MachineSession(
            client_id="RPI-TEST",
            machine_code="M00020",
            machine_name="IMM 320",
            operator_id="26-00001 - Operator One",
            product_pack_history_logs=[{
                "index": "12",
                "product_sku": "W-1714-COVER",
                "qty_q": 6,
                "scanned_at": "2026-11-26T04:00:00+00:00",
                "operator_name": "Operator One",
            }],
            raw_material_logs=[{
                "material_sku": "Z-RM-TEST",
                "qty": 25,
                "unit": "kg",
                "scanned_at": "2026-11-26T04:01:00+00:00",
                "operator_name": "Operator One",
            }],
            client_app_logs=[],
        )

        rows = dashboard_server._durable_machine_activity_rows(session)

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["source"], "SCAN")
        self.assertIn("PRODUCT PART scanned", rows[0]["message"])
        self.assertIn("PACK scanned", rows[1]["message"])
        self.assertNotIn("raw_scan", rows[0])

    def test_pdr_weight_reset_rejects_old_snapshot_and_keeps_a_new_weight(self):
        server = dashboard_server
        old_weight = {"external_average_weight_grams": 10, "external_average_weight_received_at": "2026-12-10T03:00:00+00:00"}
        reset = {"external_average_weight_reset_at": "2026-12-10T03:10:00+00:00"}
        fresh_weight = {"external_average_weight_grams": 12, "external_average_weight_received_at": "2026-12-10T03:11:00+00:00"}
        session = server.MachineSession(client_id="RPI-TEST", machine_code="M00017", machine_name="IMM 317")
        server._apply_snapshot_average_weight(session, old_weight)
        server._apply_snapshot_average_weight(session, reset)
        server._apply_snapshot_average_weight(session, old_weight)
        self.assertIsNone(session.external_average_weight_grams)
        self.assertIsNone(session.external_average_weight_received_at)
        server._apply_snapshot_average_weight(session, fresh_weight)
        server._apply_snapshot_average_weight(session, reset)
        self.assertEqual(session.external_average_weight_grams, 12)
        self.assertEqual(session.external_average_weight_reset_at, reset["external_average_weight_reset_at"])

    def test_dashboard_assets_are_separated_and_versioned(self):
        self.assertIn('/assets/dashboard.css?v=', dashboard_server.DASHBOARD_PAGE_HTML)
        self.assertIn('/assets/dashboard.js?v=', dashboard_server.DASHBOARD_PAGE_HTML)
        self.assertNotIn('function render(state)', dashboard_server.DASHBOARD_PAGE_HTML)
        self.assertIn('function render(state)', dashboard_server.DASHBOARD_JAVASCRIPT)
        self.assertGreater(len(dashboard_server.DASHBOARD_CSS), 1000)
        self.assertGreater(len(dashboard_server.DASHBOARD_JAVASCRIPT), 1000)

    def test_dashboard_supports_incremental_state_patches(self):
        script = dashboard_server.DASHBOARD_JAVASCRIPT
        self.assertIn('STATE_PATCH', script)
        self.assertIn('renderDashboardSectionIfChanged', script)

    def test_dashboard_defers_hidden_heavy_panels_until_after_machine_cards(self):
        script = dashboard_server.DASHBOARD_JAVASCRIPT
        self.assertIn('scheduleDeferredDashboardSections(state);', script)
        self.assertIn('window.requestIdleCallback(run, {timeout:250});', script)
        render_start = script.index('function render(state)')
        render_end = script.index('function setPlanningQueueOpen', render_start)
        render_source = script[render_start:render_end]
        self.assertLess(
            render_source.index('renderMachineTodo(state || {});'),
            render_source.index('scheduleDeferredDashboardSections(state);'),
        )

    def test_dashboard_reload_uses_product_cache_without_forced_refresh(self):
        script = dashboard_server.DASHBOARD_JAVASCRIPT
        self.assertIn('loadProducts(false).catch(() => {});', script)
        self.assertNotIn('loadProducts(true).catch(() => {});', script)

    def test_shift_history_always_includes_durable_scan_ledgers(self):
        script = dashboard_server.DASHBOARD_JAVASCRIPT
        self.assertNotIn('if(!clientRows.length){', script)
        self.assertIn('(item.product_pack_history_logs || [])', script)

    def test_single_shift_detail_hydrates_its_activity_time_window(self):
        detail = {
            "record_type": "SHIFT_PARTIAL",
            "machine_code": "M00005",
            "started_at_utc": "2026-11-03T10:44:45+00:00",
            "ended_at_utc": "2026-11-03T22:39:54+00:00",
            "client_app_logs": [
                {"timestamp_utc": "2026-11-03T10:45:00+00:00", "message": "embedded"}
            ],
        }
        stored = {
            "items": [
                {"timestamp_utc": "2026-11-03T12:00:00+00:00", "message": "stored"}
            ],
            "total": 1,
        }
        with patch.object(dashboard_server, "_load_history_detail_sql", return_value=detail):
            with patch.object(
                dashboard_server,
                "_same_job_partial_raw_material_totals",
                return_value={"rows": []},
            ):
                with patch.object(
                    dashboard_server,
                    "_load_machine_activity_logs_sql",
                    return_value=stored,
                ) as load_activity:
                    result = dashboard_server._finished_detail_with_prior_partials(
                        {}, include_activity=True
                    )
        self.assertEqual([row["message"] for row in result["client_app_logs"]], ["embedded", "stored"])
        self.assertEqual(result["client_app_logs_total"], 1)
        args = load_activity.call_args.args
        self.assertEqual(args[0], "M00005")
        self.assertEqual(args[2], "2026-11-03T10:44:45+00:00")
        self.assertEqual(args[3], "2026-11-03T22:40:54+00:00")

    def test_active_session_recovery_snapshot_uses_compact_lossless_json(self):
        source = (SERVER_DIR / "server.py").read_text(encoding="utf-8-sig")
        self.assertIn(
            'json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))',
            source,
        )

    def test_sql_history_does_not_load_large_json_fallback(self):
        compact = {
            "_history_summary_only": True,
            "finished_at_utc": "2026-10-02T00:00:00+00:00",
            "machine_code": "M00010",
            "job_code": "JOB-1",
            "operator_id": "OP-1",
            "pack_count": 2,
            "good_total": 50,
            "butal_total": 0,
            "reject_total": 0,
        }
        with patch.object(dashboard_server, "_load_finished_jobs_sql", return_value=[compact]):
            with patch.object(
                dashboard_server,
                "_load_json_list",
                side_effect=AssertionError("fallback JSON must stay cold while SQL is available"),
            ):
                rows = dashboard_server.load_finished_jobs()
        self.assertEqual(rows, [compact])

    def test_kpi_summary_uses_compact_history_log_counts(self):
        row = {
            "_history_summary_only": True,
            "_raw_material_log_count": 7,
            "_pack_history_log_count": 4,
            "_reject_review_log_count": 2,
            "machine_code": "M00010",
            "job_code": "JOB-1",
        }
        summary = dashboard_server._kpi_job_summary(row, [])
        self.assertEqual(summary["raw_material_scans"], 7)
        self.assertEqual(summary["pack_qr_scans"], 4)
        self.assertEqual(summary["reject_scans"], 2)


if __name__ == "__main__":
    unittest.main()
