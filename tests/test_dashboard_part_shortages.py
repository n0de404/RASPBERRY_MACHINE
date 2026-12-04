import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import server


class DashboardPartShortageTests(unittest.TestCase):
    def setUp(self):
        server._DASHBOARD_PART_SHORTAGE_CACHE.clear()

    @staticmethod
    def session_row():
        return {
            "production_session_id": "TEST-CARRYOVER-SHORTAGE",
            "product_sku": "FINISHED-PRODUCT",
            "job_payload": {
                "data": {
                    "job": {"product_sku": "FINISHED-PRODUCT"},
                    "parts": [
                        {"part_product_id": 8335, "sku": "RESIN-25KG", "name": "Resin"},
                        {"part_product_id": 3270, "sku": "STICKER", "name": "Sticker"},
                    ],
                }
            },
            "raw_material_logs": [
                {"material_product_id": 8335, "material_sku": "RESIN-25KG", "qty": 25, "source": "FINISH_SHIFT_PART_CARRYOVER"},
                {"material_product_id": 8335, "material_sku": "RESIN-25KG", "qty": 25, "source": "RAW_MATERIAL"},
                {"material_product_id": 3270, "material_sku": "STICKER", "qty": 1088, "source": "FINISH_SHIFT_PART_CARRYOVER"},
                {"material_product_id": 3270, "material_sku": "STICKER", "qty": 1000, "source": "RAW_MATERIAL"},
            ],
            "product_pack_history_logs": [{
                "raw_part_consumption": [
                    {"material_product_id": 8335, "material_sku": "RESIN-25KG", "used_qty_kg": 38.73792},
                    {"material_product_id": 3270, "material_sku": "STICKER", "used_qty": 1248},
                ]
            }],
        }

    def test_current_shift_shortage_includes_available_carryover(self):
        result = server._dashboard_product_part_shortages(
            self.session_row(), include_prior_partials=False
        )
        self.assertEqual(result, {"count": 0, "names": [], "details": []})

    def test_dashboard_table_excludes_running_product_from_required_inputs(self):
        script = server.DASHBOARD_JAVASCRIPT
        self.assertIn("function dashboardPartIsRunningProductOrMold(part, item)", script)
        self.assertIn(
            ".filter(part => !dashboardPartIsRunningProductOrMold(part, item))",
            script,
        )

    def test_finished_shift_uses_reconciled_recipe_for_legacy_pack_usage(self):
        shift = self.session_row()
        shift.update(record_type="SHIFT_PARTIAL", job_code="123485", good_total=12, reject_total=5)
        shift["job_payload"]["data"]["parts"] = [
            {"part_product_id": 8335, "sku": "Z-RM-PP", "part_qty_per_unit": 0.4067},
            {"part_product_id": 1655, "sku": "Z-RM-ADD", "part_qty_per_unit": 0.0203},
        ]
        entries = [
            {
                "part_product_id": part["part_product_id"], "sku": part["sku"], "unit": "kg",
                "part_qty_per_unit_source": "app", "part_qty_per_unit_kg": 0.4241667,
                "part_qty_per_unit_grams": 424.1667, "produced_units": 12, "used_qty_kg": 5.0900004,
            }
            for part in shift["job_payload"]["data"]["parts"]
        ]
        shift["product_pack_history_logs"] = [{"raw_part_consumption": entries}]
        pp, additive = server._finished_shift_material_usage(shift)
        self.assertAlmostEqual(pp["used_qty"], 4.848016774, places=8)
        self.assertAlmostEqual(additive["used_qty"], 0.241983626, places=8)
        self.assertEqual(shift["reject_total"], 5)
        self.assertEqual(entries[1]["used_qty_kg"], 5.0900004)


if __name__ == "__main__":
    unittest.main()
