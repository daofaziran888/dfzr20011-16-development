/** 离线同步队列：localStorage 暂存未同步数据，在线时批量回传 */
import { request } from '@/api/client'

const OFFLINE_KEY = 'watershed_patrol_offline_queue'
const SYNC_STATUS_KEY = 'watershed_patrol_sync_status'

export interface OfflineEntry {
  id: string // uuid
  module: string
  routeId?: number
  values: Record<string, string>
  createdAt: string
  /** 随行采样包登记：包、交付凭据、任务确认、瓶号和客户端条目号。 */
  packetId?: number
  deliveryTicket?: string
  confirmation?: string
  bottle?: string
  clientEntryId?: string
}

export interface SyncStatus {
  lastSyncTime: string | null
  pendingCount: number
  totalSynced: number
  totalFailed: number
  lastError: string | null
  isOnline: boolean
}

/** 获取当前在线状态 */
export function isOnline(): boolean {
  return typeof navigator !== 'undefined' ? navigator.onLine : true
}

/** 获取离线队列 */
export function getOfflineQueue(): OfflineEntry[] {
  try {
    const raw = localStorage.getItem(OFFLINE_KEY)
    return raw ? (JSON.parse(raw) as OfflineEntry[]) : []
  } catch {
    return []
  }
}

/** 获取同步状态 */
export function getSyncStatus(): SyncStatus {
  try {
    const raw = localStorage.getItem(SYNC_STATUS_KEY)
    if (raw) {
      const saved = JSON.parse(raw) as Partial<SyncStatus>
      return {
        lastSyncTime: saved.lastSyncTime || null,
        pendingCount: saved.pendingCount || 0,
        totalSynced: saved.totalSynced || 0,
        totalFailed: saved.totalFailed || 0,
        lastError: saved.lastError || null,
        isOnline: isOnline(),
      }
    }
  } catch { /* ignore */ }
  return {
    lastSyncTime: null,
    pendingCount: 0,
    totalSynced: 0,
    totalFailed: 0,
    lastError: null,
    isOnline: isOnline(),
  }
}

/** 保存同步状态 */
function saveSyncStatus(status: Partial<SyncStatus>): void {
  const current = getSyncStatus()
  const merged = { ...current, ...status }
  localStorage.setItem(SYNC_STATUS_KEY, JSON.stringify(merged))
}

/** 添加到离线队列（断网时使用） */
export function enqueueOffline(entry: Omit<OfflineEntry, 'id' | 'createdAt'>): void {
  const queue = getOfflineQueue()
  const id = crypto.randomUUID ? crypto.randomUUID() : `offline_${Date.now()}_${Math.random().toString(36).slice(2)}`
  queue.push({
    ...entry,
    id,
    createdAt: new Date().toISOString(),
  })
  localStorage.setItem(OFFLINE_KEY, JSON.stringify(queue))
  saveSyncStatus({ pendingCount: queue.length })
}

/** 从队列移除已同步项 */
function removeFromQueue(ids: string[]): void {
  const queue = getOfflineQueue()
  const remaining = queue.filter((e) => !ids.includes(e.id))
  localStorage.setItem(OFFLINE_KEY, JSON.stringify(remaining))
  saveSyncStatus({ pendingCount: remaining.length })
}

/** 批量同步离线队列到后端 */
export async function syncOfflineQueue(): Promise<{
  synced: number
  failed: number
  duplicate?: number
  errors: string[]
}> {
  const queue = getOfflineQueue()
  if (queue.length === 0) {
    return { synced: 0, failed: 0, errors: [] }
  }

  // 构造批量数据
  const batch = queue.map((entry) => ({
    _module: entry.module,
    _route_id: entry.routeId,
    ...(entry.packetId ? {
      _packet_id: entry.packetId,
      _delivery_ticket: entry.deliveryTicket,
      _confirmation: entry.confirmation,
      _bottle: entry.bottle,
      _client_entry_id: entry.clientEntryId,
    } : {}),
    ...entry.values,
  }))

  try {
    const response = await request('/api/offline/sync', {
      method: 'POST',
      body: JSON.stringify({ batch }),
    })
    const result = await response.json()

    // 按服务端逐条结果移除：成功与幂等的条目移除，失败的保留重试。
    const resolutions: { index: number; status: string }[] = result.resolutions ?? []
    let synced = 0
    let duplicate = 0
    let failed = 0
    const resolvedIds: string[] = []
    if (resolutions.length) {
      for (const item of resolutions) {
        resolvedIds.push(queue[item.index].id)
        if (item.status === 'failed') failed += 1
        else if (item.status === 'created') synced += 1
        else if (item.status === 'rejected') failed += 1
        else duplicate += 1
      }
    } else {
      synced = result.synced || 0
      duplicate = result.duplicate || 0
      failed = result.failed || 0
      queue.slice(0, Math.min(synced + duplicate, queue.length)).forEach((e) => resolvedIds.push(e.id))
    }
    if (resolvedIds.length) removeFromQueue(resolvedIds)

    saveSyncStatus({
      lastSyncTime: new Date().toISOString(),
      totalSynced: getSyncStatus().totalSynced + synced,
      totalFailed: getSyncStatus().totalFailed + failed,
      lastError: result.errors?.length ? result.errors[0] : null,
    })

    return {
      synced,
      failed,
      duplicate,
      errors: result.errors || [],
    }
  } catch (error) {
    const msg = error instanceof Error ? error.message : '同步请求失败'
    saveSyncStatus({
      lastError: msg,
      totalFailed: getSyncStatus().totalFailed + queue.length,
    })
    return { synced: 0, failed: queue.length, errors: [msg] }
  }
}

/** 监听网络状态变化，自动触发同步 */
export function setupAutoSync(): void {
  if (typeof window === 'undefined') return

  const handleOnline = async () => {
    saveSyncStatus({ isOnline: true })
    const queue = getOfflineQueue()
    if (queue.length > 0) {
      console.log(`[离线同步] 恢复在线，尝试同步 ${queue.length} 条数据`)
      await syncOfflineQueue()
    }
  }

  const handleOffline = () => {
    saveSyncStatus({ isOnline: false })
    console.log('[离线同步] 网络已断开，数据将暂存本地')
  }

  window.addEventListener('online', handleOnline)
  window.addEventListener('offline', handleOffline)
}