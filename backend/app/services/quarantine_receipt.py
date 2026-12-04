"""隔离交接回执 -- 入库签收前补报病害时，保管员与修复师共同持有的一份隔离交接凭据。

一份回执只对一件遗物生效：同病害类型的其他遗物既不能复用它的隔离状态，
也不能继承它的实物保护责任方或复验工位。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class QuarantineReceiptService(BaseModuleService):
    MODULE = "quarantine_receipt"
    ENTITY = "隔离交接回执"
    LIST_FIELDS = [
        "关联遗物", "关联入库受理", "病害类型", "回执编号", "报告人", "报告时间",
        "实物保护责任方", "复验工位", "复验提交人", "原修复单", "原完工时间",
        "复验记录", "备注说明",
    ]
    REQUIRED_FIELDS = ["关联遗物", "关联入库受理", "病害类型"]
    STATUS_ORDER = ["已报病害", "隔离中", "待复验", "已复验", "已解除"]
    ACTION_RULES = {
        "隔离接收": "隔离中",
        "提交复验": "待复验",
        "复验完成": "已复验",
        "解除隔离": "已解除",
    }
    NEGATIVE_ACTIONS: list[str] = []
    LINK_FIELD = "关联遗物"
    LINK_TARGET = "artifact_register"
    LINK_TARGET_FIELD = "遗物编号"
    CROSS_CHECK = []

    # ---- 写入 ----

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        with store.edit_many(
            self.MODULE, "intake_acceptance", "restoration_record",
            "artifact_register", "re_inspection_workstation",
        ):
            return self._create_entry(values)

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        artifact = str(values.get("关联遗物", "")).strip()
        intake_ref = str(values.get("关联入库受理", "")).strip()
        disease = str(values.get("病害类型", "")).strip()

        art = next(
            (r for r in store.rows("artifact_register")
             if str(r.get("遗物编号", "")) == artifact), None)
        if art is None:
            return None, [f"关联遗物 {artifact} 不存在"]

        intake = next(
            (r for r in store.rows("intake_acceptance")
             if str(r.get("受理编号", "")) == intake_ref), None)
        if intake is None:
            return None, [f"关联入库受理 {intake_ref} 不存在"]
        if str(intake.get("遗物编号", "")) != artifact:
            return None, [f"入库受理 {intake_ref} 对应的遗物不是 {artifact}"]
        if intake.get("status") not in ("已受理", "已隔离"):
            return None, [f"入库受理 {intake_ref} 尚未受理，不能登记隔离交接"]

        restoration = self._find_original_restoration(values, artifact)
        if restoration is None:
            return None, [f"遗物 {artifact} 没有可关联的原修复单"]
        original_no = self._restoration_no(restoration)
        completion_time = str(restoration.get("完工时间", "")).strip()
        if not completion_time:
            return None, [f"原修复单 {original_no} 缺少完工时间，无法保留原完工事实"]

        rows = store.rows(self.MODULE)
        for row in rows:
            if (str(row.get("关联遗物", "")) == artifact
                    and row.get("status") != "已解除"
                    and str(row.get("原修复单", "")) == original_no):
                return None, [
                    f"遗物 {artifact} 的原修复单 {original_no} 已有未解除回执"
                    f" {row.get('回执编号', '')}，不能重复登记"
                ]

        reporter = str(values.get("报告人") or restoration.get("修复师") or "").strip()
        custodian = str(intake.get("保管员", "")).strip()
        if not custodian:
            return None, [f"入库受理 {intake_ref} 未登记保管员，无法指定实物保护责任方"]

        workstation = str(values.get("复验工位") or "").strip()
        if not workstation:
            return None, ["未指定复验工位，无法确定哪个工位接着办复验"]

        receipt_no = self._next_receipt_no(artifact, rows)
        entry = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "关联遗物": artifact,
            "关联入库受理": intake_ref,
            "病害类型": disease,
            "回执编号": receipt_no,
            "报告人": reporter,
            "报告时间": _now(),
            "实物保护责任方": custodian,
            "复验工位": workstation,
            "复验提交人": str(values.get("复验提交人") or reporter).strip(),
            "原修复单": original_no,
            "原完工时间": completion_time,
            # 报出病害前的状态，复验完成 / 解除隔离时据此还原。
            "隔离前状态": art.get("status"),
            "复验记录": "",
            "备注说明": values.get("备注说明"),
            "status": "已报病害",
            "pending": True,
            "abnormal": True,
        }
        if not entry["复验提交人"]:
            entry["复验提交人"] = reporter or custodian
        rows.append(entry)

        # 报出病害即进入隔离：从这一步到复验完成，实物由回执责任方保护。
        art["隔离前状态"] = art.get("status")
        art["status"] = "隔离中"
        art["关联隔离交接回执"] = receipt_no
        art["pending"] = True
        art["abnormal"] = True

        # 病害同步到入库受理：原接收单转入隔离，并把回执号挂上。
        intake["病害登记"] = f"{disease}（{entry['报告时间']} 报告）"
        intake["关联隔离交接回执"] = receipt_no
        intake["status"] = "已隔离"
        intake["pending"] = True
        intake["abnormal"] = True

        # 病害同步到原修复单：只追加报告事实，原完工时间原地保留。
        restoration["病害报告时间"] = entry["报告时间"]
        restoration["复报病害类型"] = disease
        restoration["复验状态"] = "待隔离接收"
        restoration["关联隔离交接回执"] = receipt_no
        restoration["pending"] = True
        restoration["abnormal"] = True
        return entry, []

    def _find_original_restoration(
        self, values: dict[str, Any], artifact: str
    ) -> dict[str, Any] | None:
        ref = str(values.get("原修复单") or "").strip()
        rows = [r for r in store.rows("restoration_record")
                if str(r.get("修复对象", "")) == artifact]
        if ref:
            for row in rows:
                if self._restoration_no(row) == ref:
                    return row
            return None
        if not rows:
            return None
        return max(rows, key=lambda r: int(r.get("id", 0)))

    @staticmethod
    def _restoration_no(row: dict[str, Any]) -> str:
        return str(row.get("修复单号") or f"RST-{row.get('id', '')}")

    @staticmethod
    def _next_receipt_no(artifact: str, rows: list[dict[str, Any]]) -> str:
        suffix = artifact.rsplit("-", 1)[-1] or "0000"
        seq = 1 + sum(1 for row in rows if str(row.get("关联遗物", "")) == artifact)
        return f"QRT-{suffix}-{seq:02d}"

    # ---- 动作 ----

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        with store.edit_many(
            self.MODULE, "intake_acceptance", "restoration_record",
            "artifact_register", "re_inspection_workstation",
        ):
            return self._run_action(entry_id, action)

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"隔离交接回执 {entry_id} 不存在"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于隔离交接回执可执行范围"
        if not entry.get("实物保护责任方"):
            return None, "回执缺少实物保护责任方，不能办理任何隔离流转"

        current = entry.get("status")
        if action == "隔离接收":
            if current != "已报病害":
                return None, f"回执当前为「{current}」，不能执行隔离接收"
            intake = self._intake(entry.get("关联入库受理"))
            if intake is None or intake.get("status") not in ("已受理", "已隔离"):
                return None, "原入库受理尚未结清，不能办理隔离接收"
            entry["隔离接收时间"] = _now()
            target = "隔离中"
        elif action == "提交复验":
            if current != "隔离中":
                return None, f"回执当前为「{current}」，不能提交复验"
            if not entry.get("复验工位"):
                return None, "未指定复验工位，不能提交复验"
            if not entry.get("复验提交人"):
                return None, "未指定复验提交人，不能提交复验"
            ok, reason = self._workstation_can_take(entry)
            if not ok:
                return None, f"复验工位不能承接：{reason}"
            self._occupy_workstation(entry)
            entry["提交复验时间"] = _now()
            target = "待复验"
        elif action == "复验完成":
            if current != "待复验":
                return None, f"回执当前为「{current}」，复验尚未提交"
            entry["复验完成时间"] = _now()
            entry["复验记录"] = (
                f"{_now()} 复验完成；原完工时间 {entry.get('原完工时间', '')} 保持不变"
            )
            target = "已复验"
            self._sync_restoration(entry, "已复验")
            self._restore_artifact(entry)
            self._release_workstation(entry)
        elif action == "解除隔离":
            if current != "已复验":
                return None, f"回执当前为「{current}」，复验完成后才能解除隔离"
            entry["解除隔离时间"] = _now()
            target = "已解除"
            self._sync_restoration(entry, "已解除")
        else:  # pragma: no cover - 防御性分支
            return None, f"未知动作「{action}」"

        entry["status"] = target
        entry["pending"] = target not in ("已解除",)
        entry["abnormal"] = target != "已解除"
        return entry, f"隔离交接回执已{action}"

    def _intake(self, receipt_no: Any) -> dict[str, Any] | None:
        return next(
            (r for r in store.rows("intake_acceptance")
             if str(r.get("受理编号", "")) == str(receipt_no or "")), None)

    def _sync_restoration(self, entry: dict[str, Any], state: str) -> None:
        original = str(entry.get("原修复单", ""))
        for row in store.rows("restoration_record"):
            if self._restoration_no(row) == original:
                row["复验状态"] = state
                if state == "已复验":
                    row["复验完成时间"] = entry.get("复验完成时间", _now())
                # 原完工时间只读，这里刻意不碰。
                break

    def _restore_artifact(self, entry: dict[str, Any]) -> None:
        """复验完成后把遗物还原到报病害前的状态，隔离责任随之解除。"""
        art = next(
            (r for r in store.rows("artifact_register")
             if str(r.get("遗物编号", "")) == str(entry.get("关联遗物", ""))), None)
        if art is None:
            return
        art["status"] = art.get("隔离前状态") or "已入库"
        art["pending"] = False
        art["abnormal"] = False

    # ---- 复验工位 ----

    def _workstation_can_take(self, entry: dict[str, Any]) -> tuple[bool, str]:
        from app.services import service_for
        svc = service_for("re_inspection_workstation")
        if svc is None:
            return False, "未登记复验工位服务"
        result = svc.can_take_re_inspection(
            entry.get("复验工位", ""), entry.get("病害类型", ""),
            str(entry.get("回执编号", "")))
        return bool(result.get("can_take")), result.get("message", "工位不可用")

    def _occupy_workstation(self, entry: dict[str, Any]) -> None:
        name = str(entry.get("复验工位", ""))
        for row in store.rows("re_inspection_workstation"):
            if name in (str(row.get("工位名称", "")), str(row.get("工位编号", ""))):
                row["status"] = "复验中"
                row["占用回执"] = entry.get("回执编号", "")
                row["pending"] = True
                break

    def _release_workstation(self, entry: dict[str, Any]) -> None:
        chain = str(entry.get("回执编号", ""))
        for row in store.rows("re_inspection_workstation"):
            if str(row.get("占用回执", "")) == chain:
                row["status"] = "空闲"
                row["占用回执"] = ""
                row["pending"] = False
                break

    # ---- 查询 ----

    def by_original(self, original: str) -> dict[str, Any]:
        """按原接收单号 / 原修复单号 / 回执号查回隔离事实与责任人。"""
        value = str(original or "").strip()
        if not value:
            return {"ok": False, "message": "缺少原单号"}
        rows = [
            r for r in store.rows(self.MODULE)
            if value in (
                str(r.get("原修复单", "")),
                str(r.get("关联入库受理", "")),
                str(r.get("回执编号", "")),
                str(r.get("关联遗物", "")),
            )
        ]
        if not rows:
            return {"ok": False, "message": f"原单号 {value} 没有隔离交接记录"}
        blocking = ("已报病害", "隔离中", "待复验")
        items = [
            {
                "回执编号": r.get("回执编号"),
                "关联遗物": r.get("关联遗物"),
                "关联入库受理": r.get("关联入库受理"),
                "原修复单": r.get("原修复单"),
                "病害类型": r.get("病害类型"),
                "status": r.get("status"),
                "实物保护责任方": r.get("实物保护责任方"),
                "复验提交人": r.get("复验提交人"),
                "复验工位": r.get("复验工位"),
                "原完工时间": r.get("原完工时间"),
                "隔离接收时间": r.get("隔离接收时间"),
                "复验完成时间": r.get("复验完成时间"),
                "解除隔离时间": r.get("解除隔离时间"),
            }
            for r in rows
        ]
        active = [i for i in items if i["status"] in blocking]
        return {
            "ok": True,
            "original": value,
            "receipts": items,
            "active": active,
            # 未复验完成时，这两个人必须能从原号查出来。
            "responsible_party": (active or items)[-1]["实物保护责任方"],
            "re_inspection_submitter": (active or items)[-1]["复验提交人"],
            "workstation": (active or items)[-1]["复验工位"],
            "blocked_for_shelving": bool(active),
        }

    def artifact_status(self, artifact: str) -> dict[str, Any]:
        """某件遗物当前是否被隔离，以及能否上架 / 展阅 / 柜门签收。

        从报出病害到复验完成属于隔离期；复验完成后实物责任方已交回，可正常流转。
        """
        code = str(artifact or "").strip()
        blocking = ("已报病害", "隔离中", "待复验")
        rows = [
            r for r in store.rows(self.MODULE)
            if str(r.get("关联遗物", "")) == code
        ]
        active = [r for r in rows if r.get("status") in blocking]
        receipts = [
            {
                "回执编号": r.get("回执编号"),
                "病害类型": r.get("病害类型"),
                "status": r.get("status"),
                "实物保护责任方": r.get("实物保护责任方"),
                "复验提交人": r.get("复验提交人"),
                "复验工位": r.get("复验工位"),
                "原修复单": r.get("原修复单"),
            }
            for r in rows
        ]
        return {
            "ok": True,
            "artifact": code,
            "active": bool(active),
            # 从报出病害到复验完成，实物对外统一呈现为「隔离中」；
            # 回执自身的细分状态见 receipts。
            "status": "隔离中" if active else (
                rows[-1].get("status") if rows else None),
            "receipt": receipts[-1] if receipts else None,
            "receipts": receipts,
            "responsible_party": (active[0] if active else (rows[-1] if rows else {})).get(
                "实物保护责任方"),
            "re_inspection_submitter": (active[0] if active else (rows[-1] if rows else {})).get(
                "复验提交人"),
            "workstation": (active[0] if active else (rows[-1] if rows else {})).get("复验工位"),
            "can_shelve": not active,
            "can_exhibit": not active,
            "can_sign_off": not active,
        }
