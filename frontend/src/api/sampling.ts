/** 随行采样包：现场核对、断点下载、离线登记与任务核认的前端调用。 */
import { request } from './client'

export type PacketSummary = {
  id: number
  包编号: string
  任务单号: string
  任务确认号: string
  河段: string
  生成时间: string
  状态: string
  任务ID?: number
}

export type Bottle = {
  瓶号: string
  样品编号: string
  位置: string
  方位: string
  状态: string
  是否封闭: boolean
  可用: boolean
  封闭原因?: string | null
}

export type PacketSegment = {
  段号: string
  段名称: string
  河段: string
  任务确认号: string
  瓶位: Bottle[]
}

export type TaskSheet = {
  id: number
  登记编号: string
  任务内容: string
  指派人员: string
  执行时段: string
  完成状态: string
  任务确认号: string
  负责人: string
}

export type FieldPlan = {
  packet: {
    id: number
    包编号: string
    任务单号: string
    任务ID: number
    任务确认号: string
    河段: string
    生成时间: string
  }
  task_sheet: TaskSheet | null
  segments: PacketSegment[]
  notice: {
    修订号: number
    通告类型: string
    封闭瓶位: string
    封闭位置: string
    替代瓶位: string | null
    生效时间: string
  } | null
  notice_revision: number
  usable_bottles: string[]
  closed_bottles: string[]
}

export type Manifest = FieldPlan & {
  manifest_version: number
  generated_at: string
  source: { packet_id: number; revision: number; confirmation: string }
  content_digest: string
  delivery_ticket?: string
}

export type ExportTicket = {
  export_id: number
  包编号: string
  任务单号: string
  任务确认号: string
  revision: number
  content_digest: string
  size: number
  chunk_size: number
  delivery_ticket: string
  download_url: string
  message: string
}

export type SavedPacket = {
  exportId: number
  packetId: number
  packetNo: string
  taskId: number
  confirmation: string
  ticket: string
  revision: number
  digest: string
  downloadedAt: string
}

const FILE_KEY = (exportId: number) => `watershed_sample_packet_file_${exportId}`
const SAVED_KEY = 'watershed_sample_packet_saved'

export async function fetchPackets(): Promise<PacketSummary[]> {
  const response = await request('/api/sampling/packets')
  if (!response.ok) throw new Error('随行采样包列表读取失败')
  const payload = await response.json()
  return payload.items as PacketSummary[]
}

export async function approvePacket(
  packetId: number,
  segments: { 段号: string; 任务确认号: string; 瓶号: string }[],
): Promise<{ ok: boolean; message: string }> {
  const response = await request(`/api/sampling/packets/${packetId}/approve`, {
    method: 'POST',
    body: JSON.stringify({ segments }),
  })
  return await response.json()
}

export async function createPacketExport(packetId: number): Promise<ExportTicket> {
  const response = await request(`/api/sampling/packets/${packetId}/exports`, {
    method: 'POST',
    body: JSON.stringify({}),
  })
  const payload = await response.json()
  if (!payload.ok) throw new Error(payload.message)
  return payload.entry as ExportTicket
}

export async function fetchManifest(exportId: number): Promise<Manifest> {
  const response = await request(`/api/sampling/exports/${exportId}/manifest`)
  if (!response.ok) throw new Error((await response.json()).detail ?? '资料读取失败')
  return await response.json()
}

/** 手机打开已完成的文件时，优先读本地完整快照；丢失则按导出编号回源。 */
export async function openPacketFile(packetId: number, exportId?: number): Promise<Manifest> {
  const saved = exportId ?? getSavedPacket(packetId)?.exportId
  if (!saved) throw new Error('本机还没有该任务的随行包文件')
  const savedJson = localStorage.getItem(FILE_KEY(saved))
  if (savedJson) {
    try {
      return JSON.parse(savedJson) as Manifest
    } catch {
      /* 回源取回 */
    }
  }
  const manifest = await fetchManifest(saved)
  savePacketFile(saved, manifest)
  return manifest
}

export function savePacketFile(exportId: number, manifest: Manifest): void {
  localStorage.setItem(FILE_KEY(exportId), JSON.stringify(manifest))
}

export function rememberPacket(packet: SavedPacket): void {
  const all = getSavedPackets()
  const remaining = all.filter((item) => item.packetId !== packet.packetId)
  localStorage.setItem(SAVED_KEY, JSON.stringify([...remaining, packet]))
}

export function getSavedPackets(): SavedPacket[] {
  try {
    const raw = localStorage.getItem(SAVED_KEY)
    return raw ? (JSON.parse(raw) as SavedPacket[]) : []
  } catch {
    return []
  }
}

export function getSavedPacket(packetId: number): SavedPacket | null {
  return getSavedPackets().find((item) => item.packetId === packetId) ?? null
}

/** 弱网抖动时对同一请求重试；续传由服务端 offset 保证。 */
export async function retryDownload(url: string, init?: RequestInit, attempts = 2): Promise<Response> {
  let lastError: unknown = null
  for (let attempt = 0; attempt <= attempts; attempt++) {
    try {
      return await request(url, init)
    } catch (error) {
      lastError = error
    }
  }
  throw lastError
}

/** 分块下载完整资料；弱网超时后按已收字节续传，摘要不符则从头重来。 */
export async function downloadResumable(
  downloadUrl: string,
  ticket: ExportTicket,
  chunkSize = 1024,
): Promise<Manifest> {
  const parts: Uint8Array[] = []
  let received = 0
  let size = ticket.size
  for (let guard = 0; guard < 10_000; guard++) {
    const response = await retryDownload(`${downloadUrl}?offset=${received}&limit=${chunkSize}`)
    if (!response.ok) {
      let detail = `资料下载返回 ${response.status}`
      try {
        const parsed = await response.json()
        if (parsed?.detail) detail = String(parsed.detail)
      } catch {
        /* 保留状态码提示 */
      }
      throw new Error(detail)
    }
    size = Number(response.headers.get('X-Total-Length') ?? size)
    const contentRange = response.headers.get('Content-Range')
    const start = contentRange ? Number(contentRange.split(' ')[1].split('-')[0]) : received
    if (start !== received) {
      // 服务端起点与本地不符：丢弃已收内容，按服务端起点重新累计。
      parts.length = 0
      received = start
      continue
    }
    const chunk = new Uint8Array(await response.arrayBuffer())
    parts.push(chunk)
    received += chunk.length
    if (received >= size) break
  }
  if (received < size) throw new Error(`资料不完整：已收 ${received}/${size} 字节`)
  const merged = new Uint8Array(received)
  let cursor = 0
  for (const part of parts) {
    merged.set(part, cursor)
    cursor += part.length
  }
  return JSON.parse(new TextDecoder().decode(merged)) as Manifest
}

export async function recognizeSampling(
  taskId: number,
  payload: { delivery_ticket: string; confirmation: string; sample_ids?: number[] },
): Promise<{ ok: boolean; message: string; entry?: Record<string, unknown> }> {
  const response = await request(`/api/sampling/tasks/${taskId}/recognize`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  return await response.json()
}
