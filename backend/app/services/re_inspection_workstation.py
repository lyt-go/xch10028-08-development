"""复验工位 -- 隔离交接的复验承接方。

柜门能否接收实物、以及由哪个工位接着办复验，都从这里核验：
工位必须在岗、能承接该病害类型，并且当前没有占用。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class ReInspectionWorkstationService(BaseModuleService):
    MODULE = "re_inspection_workstation"
    ENTITY = "复验工位"
    LIST_FIELDS = ["工位编号", "工位名称", "承检病害类型", "负责人", "所在空间", "备注说明"]
    REQUIRED_FIELDS = ["工位编号", "工位名称", "承检病害类型"]
    STATUS_ORDER = ["空闲", "复验中", "停用"]
    ACTION_RULES = {"占用工位": "复验中", "释放工位": "空闲", "停用工位": "停用"}
    NEGATIVE_ACTIONS = []
    LINK_FIELD = ""
    LINK_TARGET = ""
    LINK_TARGET_FIELD = ""
    CROSS_CHECK = []

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于复验工位可执行范围"
        if action == "占用工位":
            chain = str(entry.get("占用回执", "")).strip()
            if chain:
                receipt = next(
                    (r for r in store.rows("quarantine_receipt")
                     if str(r.get("回执编号", "")) == chain), None)
                if receipt is not None and str(receipt.get("复验工位", "")) != str(
                        entry.get("工位名称", "")):
                    return None, (
                        f"工位 {entry.get('工位编号')} 已被回执 {chain} 的复验占用，不能承接新复验"
                    )
        if action == "释放工位":
            entry["占用回执"] = ""
            entry["释放时间"] = _now()
        entry["status"] = self.ACTION_RULES[action]
        entry["pending"] = entry["status"] != "空闲"
        entry["abnormal"] = False
        return entry, f"{self.ENTITY}已{action}"

    def can_take_re_inspection(
        self, workstation: str, disease: str, receipt_no: str = ""
    ) -> dict[str, Any]:
        """核对某个工位这次是否能接着办复验。"""
        name = str(workstation or "").strip()
        row = next(
            (r for r in store.rows(self.MODULE)
             if str(r.get("工位名称", "")) == name
             or str(r.get("工位编号", "")) == name), None)
        if row is None:
            return {"ok": False, "can_take": False, "message": f"工位 {name} 不存在"}
        if row.get("status") == "停用":
            return {"ok": False, "can_take": False, "message": f"工位 {name} 已停用"}
        accepted = [
            item.strip() for item in
            str(row.get("承检病害类型", "")).replace("、", ",").split(",")
            if item.strip()
        ]
        if str(disease or "").strip() not in accepted:
            return {
                "ok": False, "can_take": False,
                "message": f"工位 {name} 不承检「{disease}」病害",
                "accepted": accepted,
            }
        occupying = str(row.get("占用回执", "")).strip()
        if row.get("status") == "复验中" and occupying and occupying != str(receipt_no):
            return {
                "ok": False, "can_take": False,
                "message": f"工位 {name} 正被回执 {occupying} 占用",
            }
        return {"ok": True, "can_take": True, "workstation": row,
                "message": f"工位 {name} 可以承接「{disease}」复验"}

    def find_by_receipt(self, receipt_no: str) -> dict[str, Any] | None:
        receipt = next(
            (r for r in store.rows("quarantine_receipt")
             if str(r.get("回执编号", "")) == str(receipt_no or "")), None)
        if receipt is None:
            return None
        name = str(receipt.get("复验工位", ""))
        return self.can_take_re_inspection(name, receipt.get("病害类型", ""),
                                           str(receipt_no or ""))
