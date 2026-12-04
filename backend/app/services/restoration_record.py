"""文物修复 -- 出土文物的保护修复。上游依赖遗物登记，下游关联保存环境监测。

原修复单是完工事实与病害报告事实的载体：完工时间一经记录即冻结，
隔离复验或重做复投只能追加事实，不能重写原完工时间。
"""
from __future__ import annotations
from datetime import datetime
from typing import Any
from app.services.base import BaseModuleService
from app.store import store


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class RestorationRecordService(BaseModuleService):
    MODULE = "restoration_record"
    ENTITY = "修复档案"
    LIST_FIELDS = ["修复单号", "修复对象", "病害类型", "修复方法", "修复材料", "修复周期", "修复师", "修复状态", "备注说明"]
    REQUIRED_FIELDS = ["修复对象", "病害类型", "修复方法"]
    STATUS_ORDER = ["待修复", "修复中", "已修复", "需重做"]
    ACTION_RULES = {"开始修复": "修复中", "完成修复": "已修复", "申请重做": "需重做"}
    NEGATIVE_ACTIONS = []
    LINK_FIELD = "修复对象"
    LINK_TARGET = "artifact_register"
    LINK_TARGET_FIELD = "遗物编号"
    CROSS_CHECK = [
        {"actions": ["开始修复"], "module": "artifact_register",
         "link_field": "修复对象", "target_field": "遗物编号",
         "require_statuses": ["已登记", "已清洗", "已入库"], "require_exists": True},
    ]

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        rows = store.rows(self.MODULE)
        if action == "开始修复":
            missing = [
                field for field in self.REQUIRED_FIELDS
                if not str(entry.get(field) or "").strip()
            ]
            if missing:
                return None, f"缺少必填字段：{'、'.join(missing)}"
            # 开新修复单：补齐修复单号，不改动任何原单。
            if not entry.get("修复单号"):
                entry["修复单号"] = self._next_no(entry, rows)
        elif action == "完成修复":
            if entry.get("完工时间"):
                # 已有原完工事实，再次完工只能作为复投事实追加，不覆盖原完工时间。
                entry["复投完工时间"] = _now()
                entry["复投次数"] = int(entry.get("复投次数") or 0) + 1
            else:
                entry["完工时间"] = _now()
                entry["完工事实"] = (
                    f"{_now()} 首次完成修复，病害类型 {entry.get('病害类型', '')}")
        entry["status"] = self.ACTION_RULES[action]
        entry["pending"] = entry["status"] != "已修复"
        entry["abnormal"] = False
        return entry, f"{self.ENTITY}已{action}"

    @staticmethod
    def _next_no(entry: dict[str, Any], rows: list[dict[str, Any]]) -> str:
        used = {str(r.get("修复单号", "")) for r in rows if r.get("修复单号")}
        seq = int(entry.get("id", 0))
        while f"RST-{seq:04d}" in used:
            seq += 1
        return f"RST-{seq:04d}"

    def origin_facts(self, restoration_no: str) -> dict[str, Any]:
        """按原修复单查回完工与报告病害两次事实，原完工时间保持只读。"""
        value = str(restoration_no or "").strip()
        row = next(
            (r for r in store.rows(self.MODULE)
             if str(r.get("修复单号", "")) == value), None)
        if row is None:
            return {"ok": False, "message": f"原修复单 {value} 不存在"}
        completion = {
            "完工时间": row.get("完工时间"),
            "完工事实": row.get("完工事实"),
            "复投完工时间": row.get("复投完工时间"),
            "复投次数": int(row.get("复投次数") or 0),
        }
        report = {
            "病害类型": row.get("复报病害类型") or row.get("病害类型"),
            "报告时间": row.get("病害报告时间"),
            "复验状态": row.get("复验状态"),
            "关联隔离交接回执": row.get("关联隔离交接回执"),
        }
        return {
            "ok": True,
            "修复单号": value,
            "修复对象": row.get("修复对象"),
            "status": row.get("status"),
            "completion_fact": completion,
            "disease_report_fact": report,
            "original_completion_time": row.get("完工时间"),
            "original_completion_preserved": not bool(row.get("复投完工时间"))
            or row.get("完工时间") != row.get("复投完工时间"),
        }

    def restoration_progress(self) -> dict[str, Any]:
        """全局修复进度统计：按状态分组并计算完成率。"""
        rows = store.rows(self.MODULE)
        total = len(rows)
        completed = sum(1 for r in rows if r.get("status") == "已修复")
        in_progress = sum(1 for r in rows if r.get("status") == "修复中")
        pending = sum(1 for r in rows if r.get("status") == "待修复")
        redo = sum(1 for r in rows if r.get("status") == "需重做")
        env_issues = sum(1 for r in store.rows("conservation_env") if r.get("status") == "已超标")
        items = []
        for r in rows:
            art = next((a for a in store.rows("artifact_register")
                        if str(a.get("遗物编号", "")) == str(r.get("修复对象", ""))), None)
            items.append({
                "id": r["id"], "object": r.get("修复对象", ""),
                "method": r.get("修复方法", ""), "restorer": r.get("修复师", ""),
                "status": r.get("status", ""),
                "artifact_type": art.get("遗物类型", "") if art else "",
                "artifact_name": art.get("器物名称", "") if art else "",
            })
        return {
            "ok": True, "total": total, "completed": completed,
            "in_progress": in_progress, "pending": pending, "redo": redo,
            "completion_rate": round(completed / total * 100, 1) if total else 0,
            "env_issues": env_issues, "items": items,
        }