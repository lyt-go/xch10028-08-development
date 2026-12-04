"""入库受理 -- 保管员受理接收申请，柜门签收前必须结清隔离交接。

隔离交接回执编号在柜门签收时被强制关联；未复验完成的实物不得办理柜门签收。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class IntakeAcceptanceService(BaseModuleService):
    MODULE = "intake_acceptance"
    ENTITY = "入库受理"
    LIST_FIELDS = [
        "受理编号", "遗物编号", "接收申请人", "保管员", "接收申请时间",
        "柜门签收人", "柜门签收时间", "关联隔离交接回执", "病害登记", "备注说明",
    ]
    REQUIRED_FIELDS = ["受理编号", "遗物编号", "保管员"]
    STATUS_ORDER = ["待受理", "已受理", "已隔离", "已签收"]
    ACTION_RULES = {"受理接收申请": "已受理", "柜门签收": "已签收"}
    NEGATIVE_ACTIONS = []
    LINK_FIELD = "遗物编号"
    LINK_TARGET = "artifact_register"
    LINK_TARGET_FIELD = "遗物编号"
    CROSS_CHECK = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        with store.edit_many(self.MODULE, "quarantine_receipt"):
            return self._run_action(entry_id, action)

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"入库受理 {entry_id} 不存在"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于入库受理可执行范围"

        if action == "受理接收申请":
            if entry.get("status") != "待受理":
                return None, f"入库受理当前为「{entry.get('status')}」，不能重复受理"
            if not str(entry.get("保管员", "")).strip():
                return None, "缺少保管员，不能受理接收申请"
            entry["status"] = "已受理"
            entry["pending"] = True
            entry["abnormal"] = False
            return entry, "入库受理已受理接收申请"

        # 柜门签收
        if entry.get("status") not in ("已受理", "已隔离"):
            return None, f"入库受理当前为「{entry.get('status')}」，不能办理柜门签收"
        allowed, reason = self.can_receive(entry)
        if not allowed:
            return None, reason
        entry["柜门签收人"] = entry.get("保管员", "")
        entry["柜门签收时间"] = _now()
        entry["status"] = "已签收"
        entry["pending"] = False
        entry["abnormal"] = False
        return entry, "入库受理已柜门签收"

    # ---- 核验 ----

    def _receipt(self, receipt_no: Any) -> dict[str, Any] | None:
        return next(
            (r for r in store.rows("quarantine_receipt")
             if str(r.get("回执编号", "")) == str(receipt_no or "")), None)

    def can_receive(self, entry: dict[str, Any]) -> tuple[bool, str]:
        """核对柜门这次能否接收：隔离未复验完成的一律不能收。"""
        receipt_no = str(entry.get("关联隔离交接回执") or "").strip()
        if not receipt_no:
            return False, "柜门签收必须关联隔离交接回执，当前受理单尚未挂接回执"
        receipt = self._receipt(receipt_no)
        if receipt is None:
            return False, f"隔离交接回执 {receipt_no} 不存在，柜门不能接收"
        if str(receipt.get("关联遗物", "")) != str(entry.get("遗物编号", "")):
            return False, "隔离交接回执与本次受理的遗物不一致，柜门不能接收"
        if receipt.get("status") not in ("已复验", "已解除"):
            return False, (
                f"隔离交接回执当前为「{receipt.get('status')}」，"
                "复验完成前柜门不能接收实物"
            )
        if not receipt.get("实物保护责任方"):
            return False, "隔离交接回执缺少实物保护责任方，柜门不能接收"
        return True, "隔离交接已复验，柜门可以接收"

    def receive_check(self, entry_id: int) -> dict[str, Any]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": f"入库受理 {entry_id} 不存在"}
        allowed, reason = self.can_receive(entry)
        receipt = self._receipt(entry.get("关联隔离交接回执"))
        workstation = None
        if receipt:
            from app.services import service_for
            svc = service_for("re_inspection_workstation")
            if svc is not None:
                workstation = svc.can_take_re_inspection(
                    receipt.get("复验工位", ""), receipt.get("病害类型", ""),
                    str(receipt.get("回执编号", "")))
        return {
            "ok": True,
            "entry": entry,
            "can_receive": allowed,
            "reason": reason,
            "receipt": receipt,
            "responsible_party": (receipt or {}).get("实物保护责任方"),
            "re_inspection_submitter": (receipt or {}).get("复验提交人"),
            "workstation": (receipt or {}).get("复验工位"),
            "workstation_check": workstation,
            "workstation_can_continue": bool((workstation or {}).get("can_take")),
        }
