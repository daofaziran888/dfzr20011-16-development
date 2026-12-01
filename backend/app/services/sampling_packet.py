"""随行采样包领域服务。

一次任务确认 = 一个包；包内两段（1号浅滩、2号码头）必须齐全且各自瓶位
都属于同一任务确认，才能批准采样。晚到的封路更正会封闭北侧瓶位，南岸
已批准备用瓶位仍可用。导出生成自包含资料（任务单 + 每支样瓶地点），
支持断点续传；交付凭据一次性发放给任务派发核认。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

PACKET_MODULE = "sampling_packet"
NOTICE_MODULE = "sampling_notice"
DELIVERY_MODULE = "sampling_delivery"
SAMPLE_MODULE = "water_sample"
DISPATCH_MODULE = "dispatch"

MANIFEST_VERSION = 1
CHUNK_SIZE = 1024


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


class PacketError(Exception):
    """业务拒绝：携带面向巡护员的中文原因。"""


class SamplingPacketService(BaseModuleService):
    MODULE = PACKET_MODULE
    ENTITY = "随行采样包"
    LIST_FIELDS = ["包编号", "任务单号", "任务确认号", "河段", "生成时间", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["包编号", "任务单号", "任务确认号"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"签发采样包": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ── 内部读取 ──

    def _packet(self, packet_id: int) -> dict[str, Any]:
        packet = store.find(PACKET_MODULE, packet_id)
        if packet is None:
            raise PacketError(f"随行采样包 {packet_id} 不存在")
        return packet

    def _latest_notice(self, packet_id: int, *, upto_revision: int | None = None) -> dict[str, Any] | None:
        notices = [
            notice for notice in store.rows(NOTICE_MODULE)
            if notice.get("采样包编号") == self._packet(packet_id)["包编号"]
        ]
        if upto_revision is not None:
            notices = [notice for notice in notices if int(notice.get("修订号", 0)) <= upto_revision]
        return max(notices, key=lambda notice: int(notice.get("修订号", 0)), default=None)

    def notice_revision(self, packet: dict[str, Any]) -> int:
        notices = [
            notice for notice in store.rows(NOTICE_MODULE)
            if notice.get("采样包编号") == packet["包编号"]
        ]
        return max((int(notice.get("修订号", 0)) for notice in notices), default=0)

    def _notice_revision_by_packet_no(self, packet_no: str) -> int:
        return max(
            (int(n.get("修订号", 0)) for n in store.rows(NOTICE_MODULE) if n.get("采样包编号") == packet_no),
            default=0,
        )

    def _closed_bottles(self, packet_no: str, revision: int | None = None) -> dict[str, str]:
        """返回 {瓶号: 封闭原因}；只统计该修订号及之前的封路更正。"""
        closed: dict[str, str] = {}
        for notice in store.rows(NOTICE_MODULE):
            if notice.get("采样包编号") != packet_no:
                continue
            if revision is not None and int(notice.get("修订号", 0)) > revision:
                continue
            bottle = str(notice.get("封闭瓶位") or "")
            if bottle:
                closed[bottle] = (
                    f"{notice.get('通告类型', '封路更正')}：{notice.get('封闭位置', '')}"
                    f"（修订号 {notice.get('修订号')}，生效 {notice.get('生效时间', '')}）"
                )
        return closed

    # ── 校验：包完整性 / 同任务确认 ──

    def validate_packet(self, packet: dict[str, Any]) -> list[str]:
        """校验包是否为一趟完整、单一任务确认的随行包。"""
        errors: list[str] = []
        confirmation = str(packet.get("任务确认号") or "")
        if not confirmation:
            errors.append("缺少任务确认号")
        segments = packet.get("采样段") or []
        expected = {str(seg.get("段号")) for seg in segments}
        if len(segments) < 2 or expected != {"S1", "S2"}:
            errors.append(f"随行包不完整：仅含 {len(segments)} 段 {sorted(expected)}，需 1号浅滩(S1) 与 2号码头(S2)")
        seen_conf: set[str] = set()
        bottle_owner: dict[str, str] = {}
        for seg in segments:
            seg_conf = str(seg.get("任务确认号") or "")
            if seg_conf != confirmation:
                errors.append(
                    f"第 {seg.get('段号')} 段{seg.get('段名称', '')}的任务确认号 {seg_conf or '（空）'} "
                    f"与包确认号 {confirmation} 不一致，疑似混入另一趟点位"
                )
            seen_conf.add(seg_conf)
            if str(seg.get("包编号") or "") != str(packet.get("包编号") or ""):
                errors.append(f"第 {seg.get('段号')} 段不属于包 {packet.get('包编号')}")
            for bottle in seg.get("瓶位") or []:
                bottle_no = str(bottle.get("瓶号") or "")
                if bottle_no in bottle_owner:
                    errors.append(f"瓶号 {bottle_no} 在包内重复出现在 {bottle_owner[bottle_no]} 与 {seg.get('段号')}")
                bottle_owner[bottle_no] = str(seg.get("段号"))
                if not bottle_no:
                    errors.append("存在缺少瓶号的瓶位")
        return errors

    def field_plan(self, packet_id: int) -> dict[str, Any]:
        """现场核对视图：两段瓶位、地点、可用状态和晚到封路更正。"""
        packet = self._packet(packet_id)
        errors = self.validate_packet(packet)
        if errors:
            raise PacketError("；".join(errors))
        revision = self.notice_revision(packet)
        notice = self._latest_notice(packet_id)
        closed = self._closed_bottles(packet["包编号"], revision)
        segments = []
        for seg in packet.get("采样段") or []:
            bottles = []
            for bottle in seg.get("瓶位") or []:
                bottle_no = str(bottle.get("瓶号"))
                is_closed = bottle_no in closed or bool(bottle.get("是否封闭"))
                bottles.append({
                    **bottle,
                    "可用": not is_closed and bottle.get("状态") == "已批准",
                    "封闭原因": closed.get(bottle_no, "现场标记封闭" if bottle.get("是否封闭") else None),
                })
            segments.append({
                "段号": seg.get("段号"), "段名称": seg.get("段名称"), "河段": seg.get("河段"),
                "任务确认号": seg.get("任务确认号"), "瓶位": bottles,
            })
        return {
            "packet": {
                "id": packet["id"], "包编号": packet.get("包编号"), "任务单号": packet.get("任务单号"),
                "任务ID": packet.get("任务ID"), "任务确认号": packet.get("任务确认号"),
                "河段": packet.get("河段"), "生成时间": packet.get("生成时间"),
            },
            "task_sheet": self._task_sheet(packet),
            "segments": segments,
            "notice": None if notice is None else {
                "修订号": notice.get("修订号"), "通告类型": notice.get("通告类型"),
                "封闭瓶位": notice.get("封闭瓶位"), "封闭位置": notice.get("封闭位置"),
                "替代瓶位": notice.get("替代瓶位"), "生效时间": notice.get("生效时间"),
            },
            "notice_revision": revision,
            "usable_bottles": [
                bottle["瓶号"] for seg in segments for bottle in seg["瓶位"] if bottle["可用"]
            ],
            "closed_bottles": [
                bottle["瓶号"] for seg in segments for bottle in seg["瓶位"]
                if not bottle["可用"]
            ],
        }

    def _task_sheet(self, packet: dict[str, Any]) -> dict[str, Any] | None:
        task = store.find(DISPATCH_MODULE, int(packet.get("任务ID") or 0))
        if task is None:
            return None
        keys = ["id", "登记编号", "任务内容", "指派人员", "执行时段", "完成状态", "任务确认号", "负责人"]
        return {key: task.get(key) for key in keys}

    def approve_sampling(self, packet_id: int, segments: list[dict[str, Any]]) -> dict[str, Any]:
        """批准采样：要求交付的两段属于同一任务确认，且瓶位在包内、未封闭。"""
        packet = self._packet(packet_id)
        errors = self.validate_packet(packet)
        if errors:
            raise PacketError("；".join(errors))
        if not segments:
            raise PacketError("未提交任何采样段，半个随行包不能批准采样")
        delivered = {str(seg.get("段号")) for seg in segments}
        required = {str(seg.get("段号")) for seg in packet.get("采样段") or []}
        if delivered != required:
            missing = required - delivered
            extra = delivered - required
            detail = []
            if missing:
                detail.append(f"缺少段 {sorted(missing)}")
            if extra:
                detail.append(f"多出段 {sorted(extra)}")
            raise PacketError("随行包不完整，半包不能批准采样：" + "，".join(detail))
        confirmation = str(packet.get("任务确认号"))
        allowed: dict[str, dict[str, Any]] = {}
        for seg in packet.get("采样段") or []:
            for bottle in seg.get("瓶位") or []:
                allowed[str(bottle.get("瓶号"))] = bottle
        revision = self.notice_revision(packet)
        closed = self._closed_bottles(packet["包编号"], revision)
        for seg in segments:
            seg_conf = str(seg.get("任务确认号") or confirmation)
            if seg_conf != confirmation:
                raise PacketError(
                    f"第 {seg.get('段号')} 段的任务确认号 {seg_conf} 与包确认号 {confirmation} 不一致，"
                    "混来的另一趟点位不能批准采样"
                )
            bottle_no = str(seg.get("瓶号") or "")
            if bottle_no not in allowed:
                raise PacketError(f"瓶号 {bottle_no or '（空）'} 不在随行包 {packet.get('包编号')} 内，不能批准")
            if bottle_no in closed:
                raise PacketError(f"瓶号 {bottle_no} 已封闭：{closed[bottle_no]}；请改用南岸已批准备用瓶位")
            if allowed[bottle_no].get("状态") != "已批准":
                raise PacketError(f"瓶号 {bottle_no} 状态为 {allowed[bottle_no].get('状态')}，未获批准")
        return {
            "packet_id": packet_id,
            "包编号": packet.get("包编号"),
            "任务确认号": confirmation,
            "任务单号": packet.get("任务单号"),
            "approved_bottles": [str(seg.get("瓶号")) for seg in segments],
            "notice_revision": revision,
        }

    # ── 导出：自包含资料 + 断点续传 ──

    def build_manifest(self, packet_id: int, revision: int | None = None) -> dict[str, Any]:
        """生成随身资料。资料内自带任务单和每支样瓶地点，离线打开即可核对。"""
        packet = self._packet(packet_id)
        errors = self.validate_packet(packet)
        if errors:
            raise PacketError("；".join(errors))
        if revision is not None and revision < self.notice_revision(packet):
            raise PacketError(
                f"封路更正已更新至修订号 {self.notice_revision(packet)}，"
                f"请求的资料版本（修订号 {revision}）已过期，需重新导出"
            )
        manifest = self.field_plan(packet_id)
        manifest["manifest_version"] = MANIFEST_VERSION
        manifest["generated_at"] = _now()
        manifest["source"] = {
            "packet_id": packet_id,
            "revision": manifest.pop("notice_revision"),
            "confirmation": packet.get("任务确认号"),
        }
        body = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
        manifest["content_digest"] = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
        return manifest

    def create_export(self, packet_id: int, *, revision: int | None = None) -> dict[str, Any]:
        """生成交付凭据与资料快照；同一包同一修订号复用未领取的导出。"""
        packet = self._packet(packet_id)
        latest = self.notice_revision(packet)
        if revision is not None and revision < latest:
            raise PacketError(
                f"封路更正已更新至修订号 {latest}，资料版本（修订号 {revision}）已过期，需重新导出"
            )
        revision = latest if revision is None else revision
        manifest = self.build_manifest(packet_id, revision)
        digest = manifest["content_digest"]
        with store.edit(DELIVERY_MODULE):
            rows = store.rows(DELIVERY_MODULE)
            existing = next(
                (row for row in rows
                 if row.get("采样包编号") == packet["包编号"] and int(row.get("修订号", 0)) == revision
                 and row.get("status") != "已撤回"),
                None,
            )
            if existing is not None:
                return self._export_view(existing)
            export_id = _next_id(rows)
            export = {
                "id": export_id,
                "status": "已生成",
                "pending": False,
                "abnormal": False,
                "采样包编号": packet["包编号"],
                "任务单号": packet.get("任务单号"),
                "任务确认号": packet.get("任务确认号"),
                "修订号": revision,
                "资料摘要": digest,
                "资料字节数": len(self._render_payload(manifest, f"DLV-{packet['包编号']}-{revision}-{export_id}")),
                "交付凭据": f"DLV-{packet['包编号']}-{revision}-{export_id}",
                "是否已消费": False,
                "消费任务ID": None,
                "生成时间": manifest["generated_at"],
                "登记编号": f"EXPT-{export_id:04d}",
                "负责人": packet.get("负责人", ""),
                "生效版本": "v1.0",
                "备注说明": f"随行资料包，含 {len(manifest['segments'])} 段与任务单",
            }
            rows.append(export)
            store.insert_ref(PACKET_MODULE, packet_id, DELIVERY_MODULE, export_id, "exported_packet")
        return self._export_view(export)

    def _render_payload(self, manifest: dict[str, Any], ticket: str) -> bytes:
        """正文摘要与 create_export / 下载时一致：带凭据的缩进 JSON。"""
        body = dict(manifest, delivery_ticket=ticket)
        return json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")

    def _export_view(self, export: dict[str, Any]) -> dict[str, Any]:
        manifest = self.build_manifest(
            next(p["id"] for p in store.rows(PACKET_MODULE) if p.get("包编号") == export["采样包编号"]),
            int(export["修订号"]),
        )
        size = len(self._render_payload(manifest, export["交付凭据"]))
        return {
            "ok": True,
            "export_id": export["id"],
            "包编号": export["采样包编号"],
            "任务单号": export["任务单号"],
            "任务确认号": export["任务确认号"],
            "revision": export["修订号"],
            "content_digest": export["资料摘要"],
            "size": size,
            "chunk_size": CHUNK_SIZE,
            "delivery_ticket": export["交付凭据"],
            "download_url": f"/api/sampling/exports/{export['id']}/download",
            "message": "随行采样包已生成，可断点续传下载",
        }

    def export_payload(self, export_id: int, revision: int | None = None) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
        """读取导出快照；若请求版本落后于最新封路更正，拒绝下发。"""
        export = store.find(DELIVERY_MODULE, export_id)
        if export is None:
            raise PacketError(f"导出资料 {export_id} 不存在")
        packet_no = export["采样包编号"]
        latest = self._notice_revision_by_packet_no(packet_no)
        requested = int(export["修订号"]) if revision is None else revision
        if requested < latest:
            notice = next(
                (n for n in store.rows(NOTICE_MODULE)
                 if n.get("采样包编号") == packet_no and int(n.get("修订号", 0)) == latest),
                None,
            )
            raise PacketError(
                f"封路更正（修订号 {latest}）晚于资料版本（修订号 {requested}），"
                f"封闭瓶位 {notice.get('封闭瓶位') if notice else '未知'}，需重新导出后继续下载"
            )
        return self._payload_for(export_id)

    def _payload_for(self, export_id: int) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
        export = store.find(DELIVERY_MODULE, export_id)
        if export is None:
            raise PacketError(f"导出资料 {export_id} 不存在")
        packet = next(
            (p for p in store.rows(PACKET_MODULE) if p.get("包编号") == export["采样包编号"]), None
        )
        if packet is None:
            raise PacketError(f"随行采样包 {export['采样包编号']} 不存在")
        manifest = self.build_manifest(packet["id"], int(export["修订号"]))
        payload = self._render_payload(manifest, export["交付凭据"])
        manifest["delivery_ticket"] = export["交付凭据"]
        return export, payload, manifest

    # ── 交付凭据 ──

    def _delivery_by_ticket(self, ticket: str) -> dict[str, Any]:
        row = next((r for r in store.rows(DELIVERY_MODULE) if r.get("交付凭据") == ticket), None)
        if row is None:
            raise PacketError(f"交付凭据 {ticket} 无效或不存在")
        return row

    def validate_delivery(self, ticket: str, *, task_id: int | None = None, confirmation: str | None = None) -> dict[str, Any]:
        """校验交付凭据：属于该任务、资料为完整单一任务确认。

        凭据一旦被某任务核认，就归该任务独占；同任务后续可继续核认
        另采的瓶位，其他任务不再可用。
        """
        delivery = self._delivery_by_ticket(ticket)
        if delivery.get("是否已消费") and task_id is not None \
                and int(delivery.get("消费任务ID") or 0) != task_id:
            raise PacketError(f"交付凭据 {ticket} 已于任务 {delivery.get('消费任务ID')} 核认消费，不可重复使用")
        packet = next(
            (p for p in store.rows(PACKET_MODULE) if p.get("包编号") == delivery["采样包编号"]), None
        )
        if packet is None:
            raise PacketError(f"交付凭据所指采样包 {delivery['采样包编号']} 不存在")
        errors = self.validate_packet(packet)
        if errors:
            raise PacketError("；".join(errors))
        if task_id is not None and int(packet.get("任务ID") or 0) != task_id:
            raise PacketError(
                f"交付凭据属于任务 {packet.get('任务单号')}，不能用于任务 {task_id}"
            )
        if confirmation is not None and str(packet.get("任务确认号")) != confirmation:
            raise PacketError(
                f"任务确认号 {confirmation} 与交付凭据的任务确认号 {packet.get('任务确认号')} 不一致"
            )
        return {"delivery": delivery, "packet": packet}

    def consume_delivery(self, ticket: str, task_id: int, confirmation: str) -> dict[str, Any]:
        """任务派发核认时消费交付凭据；同一任务重试不再另记一次。"""
        with store.edit_many([DELIVERY_MODULE, DISPATCH_MODULE]):
            checked = self.validate_delivery(ticket, task_id=task_id, confirmation=confirmation)
            # 取事务缓冲里的同一行，避免外层已持有旧副本时状态写入丢失。
            delivery = next(
                (row for row in store.rows(DELIVERY_MODULE) if row.get("交付凭据") == ticket),
                checked["delivery"],
            )
            packet = checked["packet"]
            first_consumption = not delivery.get("是否已消费")
            delivery["是否已消费"] = True
            delivery["消费任务ID"] = task_id
            delivery["status"] = "已核认"
            delivery["pending"] = False
            dispatch = store.find(DISPATCH_MODULE, task_id)
            if dispatch is None:
                raise PacketError(f"任务 {task_id} 不存在")
            dispatch["完成状态"] = "采样已核认"
            dispatch["核认凭据"] = ticket
            store.insert_ref(DELIVERY_MODULE, delivery["id"], DISPATCH_MODULE, task_id, "recognized_by")
            store.insert_ref(PACKET_MODULE, packet["id"], DISPATCH_MODULE, task_id, "delivered_to")
            return {
                "task_id": task_id,
                "任务单号": dispatch.get("登记编号"),
                "任务确认号": confirmation,
                "交付凭据": ticket,
                "包编号": packet.get("包编号"),
                "consumed": True,
                "first_consumption": first_consumption,
            }

    # ── 离线登记与幂等回传 ──

    def register_sample(self, values: dict[str, Any], *, packet_id: int, ticket: str,
                        confirmation: str, bottle: str, client_entry_id: str) -> dict[str, Any]:
        """现场用包登记一支样瓶；同一凭据+瓶号只落一条记录。"""
        values = dict(values)
        delivery = self._delivery_by_ticket(ticket)
        packet = next(
            (p for p in store.rows(PACKET_MODULE) if p.get("包编号") == delivery.get("采样包编号")), None
        )
        if packet is None:
            raise PacketError(f"交付凭据所指采样包 {delivery.get('采样包编号')} 不存在")
        if int(packet.get("id", 0)) != packet_id:
            raise PacketError(f"交付凭据属于采样包 {packet.get('包编号')}，不是 {packet_id}")
        if str(packet.get("任务确认号")) != confirmation:
            raise PacketError(
                f"任务确认号 {confirmation} 与交付凭据的任务确认号 {packet.get('任务确认号')} 不一致"
            )
        bottle_row = next(
            (b for seg in packet.get("采样段") or [] for b in seg.get("瓶位") or [] if b.get("瓶号") == bottle),
            None,
        )
        if bottle_row is None:
            raise PacketError(f"瓶号 {bottle} 不在随行包内，不能登记")
        closed = self._closed_bottles(packet["包编号"], self.notice_revision(packet))
        if bottle in closed:
            raise PacketError(f"瓶号 {bottle} 已封闭：{closed[bottle]}，不能作为实采凭据")
        with store.edit_many([SAMPLE_MODULE]):
            rows = store.rows(SAMPLE_MODULE)
            duplicate = next(
                (row for row in rows
                 if row.get("随行包编号") == packet["包编号"] and row.get("随行瓶号") == bottle
                 and row.get("任务确认号") == confirmation),
                None,
            )
            if duplicate is not None:
                return {"ok": True, "duplicate": True, "entry": duplicate,
                        "message": f"瓶号 {bottle} 已在本任务登记过，仅记一次"}
            sample_id = _next_id(rows)
            entry = {
                "id": sample_id,
                "status": "待确认",
                "pending": True,
                "abnormal": False,
                "采样点": values.get("采样点", bottle_row.get("位置")),
                "pH值": values.get("pH值", ""),
                "溶解氧": values.get("溶解氧", ""),
                "浊度值": values.get("浊度值", ""),
                "登记编号": values.get("登记编号", f"WSMP-{sample_id:04d}"),
                "负责人": values.get("负责人", ""),
                "生效版本": values.get("生效版本", "v1.0"),
                "备注说明": values.get("备注说明", f"随行包 {packet.get('包编号')} 瓶号 {bottle}"),
                "随行包编号": packet.get("包编号"),
                "随行瓶号": bottle,
                "随行瓶位地点": bottle_row.get("位置"),
                "任务确认号": confirmation,
                "任务单号": packet.get("任务单号"),
                "随行交付凭据": ticket,
                "客户端条目ID": client_entry_id,
            }
            rows.append(entry)
            store.insert_ref(SAMPLE_MODULE, sample_id, PACKET_MODULE, packet_id, "sampled_from_packet")
        return {"ok": True, "duplicate": False, "entry": entry, "message": f"瓶号 {bottle} 已按随行包登记"}

    # ── 任务派发核认 ──

    def recognize_dispatch(self, task_id: int, ticket: str, confirmation: str,
                           sample_ids: list[int] | None = None) -> dict[str, Any]:
        """核认本次采样：消费交付凭据、校验瓶位与幂等记录，封闭瓶位不得充当实采。"""
        checked = self.validate_delivery(ticket, task_id=task_id, confirmation=confirmation)
        packet = checked["packet"]
        packet_id = int(packet["id"])
        closed = self._closed_bottles(packet["包编号"], self.notice_revision(packet))
        samples = [
            row for row in store.rows(SAMPLE_MODULE)
            if row.get("随行包编号") == packet["包编号"] and row.get("任务确认号") == confirmation
        ]
        if sample_ids:
            wanted = {int(sample_id) for sample_id in sample_ids}
            samples = [row for row in samples if int(row.get("id", 0)) in wanted]
        if not samples:
            raise PacketError("没有找到该交付凭据下的采样记录，无法核认")
        bottles = [str(row.get("随行瓶号")) for row in samples]
        if len(bottles) != len(set(bottles)):
            raise PacketError(f"同一瓶号重复登记：{bottles}，A3 回传只允许记一次")
        bad = [bottle for bottle in bottles if bottle in closed]
        if bad:
            raise PacketError(
                f"瓶号 {','.join(bad)} 已被封路更正封闭（修订号 {self.notice_revision(packet)}），"
                "不能作为实采凭据核认"
            )
        unapproved = [
            bottle for bottle in bottles
            if not any(
                b.get("瓶号") == bottle and self._bottle_usable(packet["包编号"], b)
                for seg in packet.get("采样段") or [] for b in seg.get("瓶位") or []
            )
        ]
        if unapproved:
            raise PacketError(f"瓶号 {','.join(unapproved)} 不在本包已批准瓶位内，不能核认")
        already = [row for row in samples if row.get("status") == "已确认"]
        pending = [row for row in samples if row.get("status") != "已确认"]
        if not pending:
            return {
                "task_id": task_id,
                "任务确认号": confirmation,
                "交付凭据": ticket,
                "bottles": bottles,
                "samples": [row["id"] for row in samples],
                "consumed": True,
                "duplicate_recognition": True,
                "message": f"任务 {task_id} 的瓶号 {','.join(bottles)} 已核认过，未重复记账",
            }
        with store.edit_many([DELIVERY_MODULE, DISPATCH_MODULE, SAMPLE_MODULE]):
            # 进事务后重新取行，确保修改落在本事务的缓冲区上。
            live = {int(row["id"]): row for row in store.rows(SAMPLE_MODULE)}
            for row in pending:
                target = live.get(int(row["id"]), row)
                target["status"] = "已确认"
                target["pending"] = False
                store.insert_ref(SAMPLE_MODULE, target["id"], DISPATCH_MODULE, task_id, "sample_recognized")
            consumed = self.consume_delivery(ticket, task_id, confirmation)
            return {
                **consumed,
                "bottles": [live.get(int(row["id"]), row).get("随行瓶号") for row in pending],
                "already_recognized": [row.get("随行瓶号") for row in already],
                "samples": [row["id"] for row in samples],
                "notice_revision": self.notice_revision(packet),
                "message": f"任务 {task_id} 已核认 {len(pending)} 支样瓶，同一交付凭据仅消费一次",
            }

    def _bottle_usable(self, packet_no: str, bottle: dict[str, Any]) -> bool:
        if bottle.get("瓶号") in self._closed_bottles(packet_no):
            return False
        return bottle.get("状态") == "已批准"

    # ── 封路更正 ──

    def publish_notice(self, packet_id: int, *, bottle: str, position: str | None = None,
                       replacement: str | None = None, source: str = "道班路况通报") -> dict[str, Any]:
        """登记晚到的封路更正：封闭指定瓶位，保留南岸备用瓶位。"""
        packet = self._packet(packet_id)
        bottle_row = next(
            (b for seg in packet.get("采样段") or [] for b in seg.get("瓶位") or [] if b.get("瓶号") == bottle),
            None,
        )
        if bottle_row is None:
            raise PacketError(f"瓶号 {bottle} 不在随行包 {packet.get('包编号')} 内")
        if replacement and not any(
            b.get("瓶号") == replacement
            for seg in packet.get("采样段") or [] for b in seg.get("瓶位") or []
        ):
            raise PacketError(f"替代瓶位 {replacement} 不在随行包内")
        with store.edit_many([NOTICE_MODULE, PACKET_MODULE]):
            notices = store.rows(NOTICE_MODULE)
            revision = max(
                (int(n.get("修订号", 0)) for n in notices if n.get("采样包编号") == packet["包编号"]),
                default=0,
            ) + 1
            notice_id = _next_id(notices)
            notice = {
                "id": notice_id,
                "status": "已确认",
                "pending": False,
                "abnormal": True,
                "通告类型": "封路更正",
                "采样包编号": packet["包编号"],
                "任务单号": packet.get("任务单号"),
                "任务确认号": packet.get("任务确认号"),
                "封闭瓶位": bottle,
                "封闭位置": position or bottle_row.get("位置"),
                "替代瓶位": replacement,
                "修订号": revision,
                "生效时间": _now(),
                "来源": source,
                "登记编号": f"NOTI-{notice_id:04d}",
                "负责人": packet.get("负责人", ""),
                "生效版本": "v1.0",
                "备注说明": f"封闭 {bottle}，替代 {replacement or '无'}",
            }
            notices.append(notice)
            for seg in packet.get("采样段") or []:
                for b in seg.get("瓶位") or []:
                    if b.get("瓶号") == bottle:
                        b["是否封闭"] = True
                        b["封闭修订号"] = revision
            packet["生效版本"] = f"v{revision}"
            store.insert_ref(PACKET_MODULE, packet_id, NOTICE_MODULE, notice_id, "closure_notice")
        return notice


class SamplingNoticeService(BaseModuleService):
    MODULE = NOTICE_MODULE
    ENTITY = "采样通告"
    LIST_FIELDS = ["通告类型", "采样包编号", "任务单号", "封闭瓶位", "封闭位置", "修订号", "生效时间", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["通告类型", "采样包编号", "封闭瓶位"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"发布通告": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]


class SamplingDeliveryService(BaseModuleService):
    MODULE = DELIVERY_MODULE
    ENTITY = "交付凭据"
    LIST_FIELDS = ["采样包编号", "任务单号", "任务确认号", "修订号", "资料摘要", "资料字节数", "交付凭据", "生成时间", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["采样包编号", "交付凭据"]
    STATUS_ORDER = ["已生成", "已核认", "已撤回"]
    ACTION_RULES = {"提交确认": "已核认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
