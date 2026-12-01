"""随行采样包接口：现场核对、批准、资料导出/断点续传、离线登记和任务核认。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from app.schemas import ActionResult
from app.services.sampling_packet import PacketError, SamplingPacketService

router = APIRouter(prefix="/api/sampling", tags=["随行采样包"])


def _fail(error: PacketError) -> None:
    raise HTTPException(status_code=409, detail=str(error))


@router.get("/packets")
def list_packets() -> dict[str, Any]:
    """列出可导出的随行采样包（移动端入口）。"""
    svc = SamplingPacketService()
    items = [
        {
            "id": row["id"],
            "包编号": row.get("包编号"),
            "任务单号": row.get("任务单号"),
            "任务ID": row.get("任务ID"),
            "任务确认号": row.get("任务确认号"),
            "河段": row.get("河段"),
            "生成时间": row.get("生成时间"),
            "状态": row.get("status"),
        }
        for row in svc.list_entries(page=1, size=200)[0]
    ]
    return {"items": items, "total": len(items)}


@router.get("/packets/{packet_id}/plan")
def packet_plan(packet_id: int, revision: int | None = Query(default=None, ge=0)) -> dict[str, Any]:
    """现场离线核对：任务单、两段瓶位地点、封闭与可用状态。"""
    svc = SamplingPacketService()
    try:
        plan = svc.field_plan(packet_id)
        if revision is not None:
            manifest = svc.build_manifest(packet_id, revision)
            plan["source_revision"] = manifest["source"]["revision"]
    except PacketError as error:
        _fail(error)
    return plan


@router.post("/packets/{packet_id}/approve", response_model=ActionResult)
def approve_packet(packet_id: int, payload: dict[str, Any]) -> ActionResult:
    """批准采样：两段必须同属一次任务确认，半包或混段一律拒绝。"""
    svc = SamplingPacketService()
    try:
        result = svc.approve_sampling(packet_id, payload.get("segments", []))
    except PacketError as error:
        return ActionResult(ok=False, message=str(error))
    return ActionResult(
        ok=True,
        message=f"随行包 {result['包编号']} 两段同属任务确认 {result['任务确认号']}，已批准采样",
        entry=result,
    )


@router.post("/packets/{packet_id}/exports", response_model=ActionResult)
def create_export(packet_id: int, payload: dict[str, Any] | None = None) -> ActionResult:
    """为预定采样任务生成随行资料包，发放交付凭据。"""
    svc = SamplingPacketService()
    revision = (payload or {}).get("revision")
    try:
        view = svc.create_export(packet_id, revision=revision)
    except PacketError as error:
        return ActionResult(ok=False, message=str(error))
    return ActionResult(ok=True, message=view["message"], entry=view)


@router.get("/exports/{export_id}/download")
def download_export(
    export_id: int,
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=0, ge=0),
    revision: int | None = Query(default=None, ge=0),
) -> Response:
    """断点续传下载资料：Range 或 offset/limit 均可，返回摘要供校验完整性。"""
    svc = SamplingPacketService()
    range_header = request.headers.get("range")
    if range_header and range_header.startswith("bytes="):
        raw_start, _, raw_end = range_header[6:].partition("-")
        try:
            offset = int(raw_start or 0)
            if raw_end:
                limit = max(int(raw_end) - offset + 1, 0)
        except ValueError:
            raise HTTPException(status_code=400, detail="Range 头格式不正确")
    try:
        export, payload, _manifest = svc.export_payload(export_id, revision)
    except PacketError as error:
        _fail(error)
    total = len(payload)
    if offset > total:
        raise HTTPException(status_code=416, detail=f"起点 {offset} 超出资料长度 {total}")
    chunk = payload[offset: offset + limit] if limit else payload[offset:]
    status = 206 if offset or limit else 200
    end = offset + len(chunk) - 1 if chunk else offset
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Range": f"bytes {offset}-{end}/{total}",
        "Content-Length": str(len(chunk)),
        "ETag": f'"{export["资料摘要"]}"',
        "X-Content-Digest": export["资料摘要"],
        "X-Total-Length": str(total),
        "X-Export-Revision": str(export["修订号"]),
        "X-Delivery-Ticket": export["交付凭据"],
        "Content-Disposition": f'attachment; filename="{export["采样包编号"]}.json"',
    }
    return Response(content=chunk, status_code=status, media_type="application/json", headers=headers)


@router.get("/exports/{export_id}/manifest")
def export_manifest(export_id: int) -> dict[str, Any]:
    """已下载文件若丢失，可凭导出编号重新取回完整资料（含任务单与瓶位地点）。"""
    svc = SamplingPacketService()
    try:
        _export, _payload, manifest = svc.export_payload(export_id)
    except PacketError as error:
        _fail(error)
    return manifest


@router.post("/exports/{export_id}/resume")
def resume_export(export_id: int, payload: dict[str, Any]) -> ActionResult:
    """弱网超时后按已收字节续传；摘要不符时从头开始。"""
    svc = SamplingPacketService()
    received = int(payload.get("received_bytes", 0) or 0)
    digest = payload.get("content_digest")
    try:
        export, manifest_payload, _manifest = svc.export_payload(export_id)
    except PacketError as error:
        return ActionResult(ok=False, message=str(error), entry={"retry": "re_export"})
    if digest and digest != export["资料摘要"] and received > 0:
        received = 0
        message = "摘要与本地已收内容不一致，已从 0 重新下载"
    else:
        message = "继续从断点下载"
    total = len(manifest_payload)
    resume_view = {
        "export_id": export_id,
        "offset": received,
        "total": total,
        "content_digest": export["资料摘要"],
        "download_url": f"/api/sampling/exports/{export_id}/download?offset={received}",
        "completed": received >= total,
        "delivery_ticket": export["交付凭据"],
    }
    return ActionResult(ok=True, message=message, entry=resume_view)


@router.post("/samples", response_model=ActionResult)
def register_packet_sample(payload: dict[str, Any]) -> ActionResult:
    """断网时用包登记一支样瓶。"""
    svc = SamplingPacketService()
    try:
        result = svc.register_sample(
            payload.get("values", {}),
            packet_id=int(payload["packet_id"]),
            ticket=str(payload["delivery_ticket"]),
            confirmation=str(payload["confirmation"]),
            bottle=str(payload["bottle"]),
            client_entry_id=str(payload.get("client_entry_id", "")),
        )
    except (KeyError, ValueError, PacketError) as error:
        return ActionResult(ok=False, message=str(error))
    return ActionResult(ok=True, message=result["message"], entry=result["entry"])


@router.post("/tasks/{task_id}/recognize", response_model=ActionResult)
def recognize_task(task_id: int, payload: dict[str, Any]) -> ActionResult:
    """复网后在任务派发核认本次采样并消费交付凭据。"""
    svc = SamplingPacketService()
    try:
        result = svc.recognize_dispatch(
            task_id,
            ticket=str(payload["delivery_ticket"]),
            confirmation=str(payload["confirmation"]),
            sample_ids=payload.get("sample_ids"),
        )
    except (KeyError, ValueError, PacketError) as error:
        return ActionResult(ok=False, message=str(error))
    return ActionResult(ok=True, message=result["message"], entry=result)


@router.post("/packets/{packet_id}/notices", response_model=ActionResult)
def publish_closure(packet_id: int, payload: dict[str, Any]) -> ActionResult:
    """晚到的封路更正：封闭北侧瓶位，保留已批准的南岸备用位。"""
    svc = SamplingPacketService()
    try:
        notice = svc.publish_notice(
            packet_id,
            bottle=str(payload["bottle"]),
            position=payload.get("position"),
            replacement=payload.get("replacement"),
            source=payload.get("source", "道班路况通报"),
        )
    except (KeyError, PacketError) as error:
        return ActionResult(ok=False, message=str(error))
    return ActionResult(
        ok=True,
        message=f"封路更正已发布：封闭瓶位 {notice['封闭瓶位']}，替代 {notice.get('替代瓶位') or '无'}",
        entry=notice,
    )
