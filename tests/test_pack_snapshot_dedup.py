from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import server as dashboard_server


class PackSnapshotDedupTests(unittest.TestCase):
    @staticmethod
    def _linked_pack(series: int) -> dict:
        return {
            **PackSnapshotDedupTests._pack_row(series),
            "linkage_output_allocation": {
                "special": True, "mode": "PACKING_LINKAGE", "packing_job_code": "120489",
                "job_output_qty": {"120488": 4, "120489": 12, "120490": 0},
            },
        }

    def test_linked_snapshot_rebuilds_packing_total_from_unique_active_records(self) -> None:
        first = self._linked_pack(1)
        rows = [first, dict(first, pack_key="13075|1|120489"), self._linked_pack(2), dict(self._linked_pack(3), voided=True)]
        raw = {
            "machine_code": "M00013", "job_code": "120488", "production_session_id": "PS-IMM313",
            "pack_total": 2, "good_total": 8, "product_pack_history_logs": rows,
            "linkage_jobs": [
                {"job_code": "120489", "linkage_pack_count": 6, "linkage_good_total": 72},
                {"job_code": "120490", "linkage_pack_count": 0, "linkage_good_total": 0},
            ],
        }

        session = dashboard_server._session_from_active_snapshot(raw)
        packing, checking = session.linkage_jobs
        self.assertEqual((packing["linkage_pack_count"], packing["linkage_good_total"]), (2, 24))
        self.assertEqual((checking["linkage_pack_count"], checking["linkage_good_total"]), (0, 0))
        self.assertEqual((session.pack_total, session.good_total), (2, 8))

        self.assertTrue(dashboard_server._apply_embedded_session_snapshot(session, raw, "M00013"))
        self.assertEqual(session.linkage_jobs[0]["linkage_pack_count"], 2)
        self.assertEqual(session.linkage_jobs[0]["linkage_good_total"], 24)

    def test_voiding_final_linked_pack_clears_drifted_linked_counter(self) -> None:
        record = dict(self._linked_pack(1), pack_key="13075|1|120489")
        session = dashboard_server._session_from_active_snapshot({
            "machine_code": "M00013", "job_code": "120488", "production_session_id": "PS-IMM313",
            "pack_total": 1, "product_pack_history_logs": [record],
            "linkage_jobs": [{"job_code": "120489"}],
        })
        dashboard_server._apply_pack_void_event(session, {
            "void_record": record, "post_pack_total": 0, "post_good_total": 0,
            "post_linkage_jobs": [{"job_code": "120489", "linkage_pack_count": 4, "linkage_good_total": 48}],
        })
        self.assertEqual(session.product_pack_history_logs, [])
        packing = session.linkage_jobs[0]
        self.assertEqual((packing["linkage_pack_count"], packing["linkage_good_total"]), (0, 0))

        stale_linkage = {
            "machine_code": "M00013", "job_code": "120488", "production_session_id": "PS-IMM313",
            "product_pack_history_logs": [],
            "linkage_jobs": [{"job_code": "120489", "linkage_pack_count": 4, "linkage_good_total": 48}],
        }
        self.assertTrue(dashboard_server._apply_embedded_session_snapshot(session, stale_linkage, "M00013"))
        packing = session.linkage_jobs[0]
        self.assertEqual((packing["linkage_pack_count"], packing["linkage_good_total"]), (0, 0))

    def test_reconnect_uses_scan_allocations_instead_of_client_linked_totals(self) -> None:
        server = dashboard_server
        ts = server.utc_now().isoformat()
        snapshot = {
            "machine_code": "M00013", "job_code": "120488", "job_started_at": ts,
            "production_session_id": "PS-IMM313", "operator_id": "OP1",
            "pack_total": 2, "good_total": 8, "product_pack_history_logs": [self._linked_pack(1), self._linked_pack(2)],
            "linkage_enabled": True,
            "linkage_jobs": [{"job_code": "120489", "linkage_pack_count": 6, "linkage_good_total": 72}],
        }
        envelope = {
            "client_id": "RPI-CLIENT-105", "machine_code": "M00013", "job_code": "120488",
            "production_session_id": "PS-IMM313", "event_created_at_utc": ts,
        }
        request = SimpleNamespace(client=None, json=AsyncMock(return_value={
            **envelope, "event_id": "RECOVERY-313",
            "event": {"type": "SESSION_SYNC", "session_recovery": True, "session_snapshot": snapshot},
        }))
        compact = self._linked_pack(3)
        allocation = compact.pop("linkage_output_allocation")
        compact_request = SimpleNamespace(client=None, json=AsyncMock(return_value={
            **envelope, "event_id": "PACK-313-3",
            "event": {"type": "PACK", "pack_qty": 1, "qty": 4, "pack_record": compact,
                      "linkage_output_allocation": allocation},
        }))

        with (
            patch.object(server, "SESSIONS", {}),
            patch.object(server, "_active_client_identity_conflict", return_value=None),
            patch.object(server, "_mark_event_id_processed"),
            patch.object(server, "_persist_active_sessions_state", return_value=True),
            patch.object(server, "_reconcile_planning_queue_for_session"),
            patch.object(server, "broadcast_state", new_callable=AsyncMock),
        ):
            response = asyncio.run(server.api_event(request))
            self.assertTrue(response["snapshot_applied"])
            session = server.SESSIONS["M00013"]
            self.assertEqual(session.linkage_jobs[0]["linkage_pack_count"], 2)
            self.assertEqual(session.linkage_jobs[0]["linkage_good_total"], 24)
            asyncio.run(server.api_event(compact_request))
            self.assertEqual(session.linkage_jobs[0]["linkage_pack_count"], 3)
            self.assertEqual(session.linkage_jobs[0]["linkage_good_total"], 36)
            self.assertEqual(len(session.product_pack_history_logs), 3)

    def test_unattributed_legacy_packs_preserve_existing_linked_counts(self) -> None:
        session = dashboard_server._session_from_active_snapshot({
            "machine_code": "M00013", "job_code": "120488", "production_session_id": "PS-IMM313",
            "product_pack_history_logs": [self._linked_pack(1), self._pack_row(2)],
            "linkage_jobs": [{"job_code": "120489", "linkage_pack_count": 2, "linkage_good_total": 24}],
        })
        self.assertEqual(session.linkage_jobs[0]["linkage_pack_count"], 2)
        self.assertEqual(session.linkage_jobs[0]["linkage_good_total"], 24)

    @staticmethod
    def _pack_row(series: int) -> dict:
        return {
            "product_p": "00000013075",
            "index": str(series),
            "po_number": "00000120489",
            "good_qty": 36,
            "completed_pack_qty": 36,
            "voided": False,
            "production_session_id": "PS-IMM313",
        }

    def test_unkeyed_snapshot_row_matches_keyed_pack_event(self) -> None:
        row = self._pack_row(315)
        event = {
            "type": "PACK",
            "pack_key": "00000013075|315|120489",
            "pack_record": dict(row),
        }
        session = dashboard_server.MachineSession(
            client_id="RPI-CLIENT-105",
            machine_code="M00013",
            machine_name="IMM 313",
            production_session_id="PS-IMM313",
            product_pack_history_logs=[row],
        )

        event_key = dashboard_server._pack_counter_event_key(event)

        self.assertEqual(event_key, "13075|315|120489")
        self.assertTrue(dashboard_server._session_has_pack_counter_event(session, event_key))

    def test_duplicate_snapshot_rows_are_collapsed_and_stamped(self) -> None:
        rows = [self._pack_row(series) for series in range(314, 322)]
        rows.insert(2, self._pack_row(315))
        rows.insert(4, self._pack_row(316))

        clean, repair = dashboard_server._dedupe_pack_history_rows(rows, "PS-IMM313")

        self.assertEqual(len(clean), 8)
        self.assertEqual(repair["duplicate_active"], 2)
        self.assertEqual(repair["duplicate_good"], 72)
        self.assertEqual(repair["active_good_before"], 360)
        self.assertEqual(repair["active_good_after"], 288)
        self.assertTrue(all(row.get("pack_key") for row in clean))

    def test_active_snapshot_repairs_good_without_reducing_correct_pack_count(self) -> None:
        rows = [self._pack_row(series) for series in range(314, 322)]
        rows.extend([self._pack_row(315), self._pack_row(316)])
        raw = {
            "client_id": "RPI-CLIENT-105",
            "machine_code": "M00013",
            "machine_name": "IMM 313",
            "job_code": "120488",
            "job_name": "3-26-1530",
            "production_session_id": "PS-IMM313",
            "pack_total": 8,
            "good_total": 360,
            "product_pack_history_logs": rows,
        }

        session = dashboard_server._session_from_active_snapshot(raw)

        self.assertIsNotNone(session)
        self.assertEqual(session.pack_total, 8)
        self.assertEqual(session.good_total, 288)
        self.assertEqual(len(session.product_pack_history_logs), 8)


if __name__ == "__main__":
    unittest.main()
