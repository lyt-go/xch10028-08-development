"""遗物登记 -- 出土遗物的登记与管理。上游依赖地层记录，下游供文物修复和陶器类型学引用。

隔离未复验完成的遗物不能正常上架或开放展阅，向上流转与柜门动作一律拒绝。
"""
from __future__ import annotations
from typing import Any
from app.services.base import BaseModuleService
from app.store import store


class ArtifactRegisterService(BaseModuleService):
    MODULE = "artifact_register"
    ENTITY = "遗物档案"
    LIST_FIELDS = ["遗物编号", "出土地点", "出土层位", "遗物类型", "器物名称", "完整程度", "登记人", "备注说明"]
    REQUIRED_FIELDS = ["遗物编号", "出土地点", "出土层位"]
    STATUS_ORDER = ["待登记", "已登记", "已清洗", "已入库", "隔离中"]
    ACTION_RULES = {"确认遗物": "已登记", "清洗登记": "已清洗", "入库归档": "已入库"}
    NEGATIVE_ACTIONS = []
    LINK_FIELD = "出土层位"
    LINK_TARGET = "stratum_record"
    LINK_TARGET_FIELD = "层位编号"
    CROSS_CHECK = [
        {"actions": ["确认遗物"], "module": "stratum_record",
         "link_field": "出土层位", "target_field": "层位编号",
         "require_statuses": ["已记录", "已复核"], "require_exists": True},
    ]

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        receipt = self._active_receipt(entry)
        if receipt is not None:
            return None, (
                f"遗物 {entry.get('遗物编号')} 的隔离交接回执 {receipt.get('回执编号')}"
                f"（{receipt.get('status')}）尚未复验完成，不能办理正常上架或开放展阅"
            )
        return BaseModuleService._run_action(self, entry_id, action)

    def _active_receipt(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        """未复验完成的隔离交接回执：存在即封锁上架 / 展阅。"""
        blocking = ("已报病害", "隔离中", "待复验")
        code = str(entry.get("遗物编号", ""))
        return next(
            (r for r in store.rows("quarantine_receipt")
             if str(r.get("关联遗物", "")) == code and r.get("status") in blocking), None)

    def quarantine_state(self, artifact_id: int) -> dict[str, Any]:
        entry = store.find(self.MODULE, artifact_id)
        if entry is None:
            return {"ok": False, "message": f"遗物 {artifact_id} 不存在"}
        from app.services import service_for
        svc = service_for("quarantine_receipt")
        state = svc.artifact_status(entry.get("遗物编号", ""))
        blocked = state.get("active", False) or entry.get("status") == "隔离中"
        return {
            "ok": True,
            **{k: v for k, v in state.items() if k != "ok"},
            "artifact": entry,
            "can_shelve": not blocked,
            "can_exhibit": not blocked,
        }

    def artifact_lifecycle(self, artifact_id: int) -> dict[str, Any]:
        """遗物全生命周期：出土层位→修复状态→类型鉴定→环境监测。"""
        entry = store.find(self.MODULE, artifact_id)
        if entry is None:
            return {"ok": False, "message": f"遗物 {artifact_id} 不存在"}
        art_code = entry.get("遗物编号", "")
        restorations = [r for r in store.rows("restoration_record")
                        if str(r.get("修复对象", "")) == art_code]
        ceramics = [r for r in store.rows("ceramic_typology")
                    if str(r.get("器物编号", "")) == art_code]
        env_records = []
        for rest in restorations:
            env_records.extend([r for r in store.rows("conservation_env")
                                if str(r.get("保存空间", "")) == rest.get("修复对象", "")])
        photos = [r for r in store.rows("photography_log")
                  if str(r.get("拍摄对象", "")) == art_code]
        return {
            "ok": True, "artifact": entry,
            "restorations": [{"id": r["id"], "method": r.get("修复方法"), "status": r.get("status")} for r in restorations],
            "ceramic_analyses": [{"id": c["id"], "type": c.get("器型类型"), "period": c.get("分期断代")} for c in ceramics],
            "environment_records": len(env_records),
            "photos": len(photos),
        }