"""隔离交接与入库签收的回归测试。

无需 pytest：python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import service_for  # noqa: E402


class QuarantineHandoverTest(unittest.TestCase):
    def setUp(self):
        import importlib
        import app.store as store_mod
        import glob

        self.tmp = tempfile.mkdtemp()
        os.environ["WORKBENCH_DB"] = os.path.join(self.tmp, "wb.sqlite3")
        fresh = store_mod.Store()
        store_mod.store = fresh
        self.store = fresh

        # 所有服务都在模块级别持有 store 引用，逐个改指到新库。
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)),
                                          ), "app", "services")
        sys.path.insert(0, os.path.dirname(root))
        for path in glob.glob(os.path.join(root, "*.py")):
            mod_name = "app.services." + os.path.basename(path)[:-3]
            try:
                module = importlib.import_module(mod_name)
            except Exception:
                continue
            if hasattr(module, "store"):
                module.store = fresh

        self.qa = service_for("quarantine_receipt")
        self.intake = service_for("intake_acceptance")
        self.art = service_for("artifact_register")
        self.rst = service_for("restoration_record")

    def _report(self, artifact="ARTI-2182", intake="INTA-2182", disease="壳层脱落",
                workstation="修复室二号工位", **extra):
        values = {
            "关联遗物": artifact, "关联入库受理": intake,
            "病害类型": disease, "报告人": "修复师R",
            "复验工位": workstation, "复验提交人": "修复师R",
        }
        values.update(extra)
        return self.qa.create_entry(values)

    def test_report_creates_receipt_and_syncs_intake_and_restoration(self):
        receipt, missing = self._report()
        self.assertFalse(missing)
        self.assertEqual(receipt["status"], "已报病害")
        self.assertEqual(receipt["实物保护责任方"], "保管员M")

        intake = self.store.find("intake_acceptance", 1)
        self.assertEqual(intake["status"], "已隔离")
        self.assertEqual(intake["关联隔离交接回执"], receipt["回执编号"])

        rst = next(r for r in self.store.rows("restoration_record")
                   if r.get("修复单号") == "RST-2182")
        self.assertEqual(rst["完工时间"], "2025-11-28 16:20")
        self.assertEqual(rst["复报病害类型"], "壳层脱落")
        self.assertEqual(rst["关联隔离交接回执"], receipt["回执编号"])

    def test_cabinet_signoff_requires_receipt_and_reinspection(self):
        allowed, reason = self.intake.can_receive(self.store.find("intake_acceptance", 1))
        self.assertFalse(allowed)
        self.assertIn("隔离交接回执", reason)

        receipt, _ = self._report()
        self.intake.run_action(1, "柜门签收")  # still blocked, ignored
        self.intake.run_action(1, "柜门签收")
        allowed, reason = self.intake.can_receive(self.store.find("intake_acceptance", 1))
        self.assertFalse(allowed)
        self.assertIn("复验完成前", reason)

        self.qa.run_action(receipt["id"], "隔离接收")
        self.qa.run_action(receipt["id"], "提交复验")
        self.qa.run_action(receipt["id"], "复验完成")
        allowed, _ = self.intake.can_receive(self.store.find("intake_acceptance", 1))
        self.assertTrue(allowed)
        entry, _ = self.intake.run_action(1, "柜门签收")
        self.assertEqual(entry["status"], "已签收")
        self.assertEqual(entry["关联隔离交接回执"], receipt["回执编号"])

    def test_quarantine_blocks_shelving_and_exhibit(self):
        receipt, _ = self._report()
        allowed, _ = self.art.run_action(19, "入库归档")[0], None
        self.assertIsNone(allowed)
        state = self.art.quarantine_state(19)
        self.assertFalse(state["can_shelve"])
        self.assertFalse(state["can_exhibit"])
        self.assertEqual(state["status"], "隔离中")

    def test_same_disease_artifact_does_not_inherit_quarantine(self):
        self._report()
        other = self.art.quarantine_state(20)  # ARTI-2183，同病害类型但未报
        self.assertTrue(other["can_shelve"])
        self.assertEqual(other["receipts"], [])

    def test_other_artifact_cannot_reuse_intake_receipt(self):
        _, missing = self._report(artifact="ARTI-2183")
        self.assertTrue(missing)
        self.assertIn("不是", missing[0])

    def test_duplicate_report_same_original_rejected(self):
        first, _ = self._report()
        second, missing = self._report()
        self.assertIsNone(second)
        self.assertIn(first["回执编号"], missing[0])

    def test_no_report_on_pending_intake(self):
        self.intake.create_entry({"受理编号": "INTA-9999", "遗物编号": "ARTI-2182",
                                  "保管员": "保管员N"})
        _, missing = self._report(intake="INTA-9999")
        self.assertTrue(missing)
        self.assertIn("尚未受理", missing[0])

    def test_original_completion_time_not_rewritten_by_redo(self):
        self._report()
        original = next(r for r in self.store.rows("restoration_record")
                        if r.get("修复单号") == "RST-2182")["完工时间"]
        self.rst.run_action(19, "申请重做")
        self.rst.run_action(19, "完成修复")
        facts = self.rst.origin_facts("RST-2182")
        self.assertEqual(facts["completion_fact"]["完工时间"], original)
        self.assertEqual(facts["completion_fact"]["复投次数"], 1)
        self.assertTrue(facts["original_completion_preserved"])
        self.assertEqual(facts["disease_report_fact"]["病害类型"], "壳层脱落")

    def test_by_original_reports_responsible_and_submitter(self):
        receipt, _ = self._report()
        result = self.qa.by_original("INTA-2182")
        self.assertTrue(result["ok"])
        self.assertEqual(result["responsible_party"], "保管员M")
        self.assertEqual(result["re_inspection_submitter"], "修复师R")
        self.assertEqual(result["workstation"], "修复室二号工位")
        self.assertTrue(result["blocked_for_shelving"])
        self.assertEqual(result["receipts"][0]["关联修复单"] if "关联修复单" in result["receipts"][0]
                         else result["receipts"][0]["原修复单"], "RST-2182")

    def test_workstation_must_accept_disease(self):
        receipt, _ = self._report(workstation="实验室复核工位")
        self.qa.run_action(receipt["id"], "隔离接收")
        entry, msg = self.qa.run_action(receipt["id"], "提交复验")
        self.assertIsNone(entry)
        self.assertIn("不承检", msg)

    def test_stopped_workstation_cannot_take(self):
        receipt, _ = self._report(workstation="恒温隔离工位")
        self.qa.run_action(receipt["id"], "隔离接收")
        entry, msg = self.qa.run_action(receipt["id"], "提交复验")
        self.assertIsNone(entry)
        self.assertIn("停用", msg)


if __name__ == "__main__":
    unittest.main()
