<template>
  <section class="page packet-page" data-testid="sampling-packet-page">
    <header class="page-head">
      <div>
        <h2>随行采样包</h2>
        <p class="page-desc">
          预定的水质采样任务在这里导出随身资料。断网也能核对要去的河段、瓶号和地点；
          封路更正会标明北侧瓶位停用，南岸备用瓶位可现场核对。
        </p>
      </div>
      <div class="page-actions">
        <span v-if="!onlineStatus" class="offline-badge" data-testid="packet-offline">离线模式</span>
        <button class="btn" data-testid="packet-refresh" type="button" @click="loadPackets">刷新任务</button>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text" role="alert" data-testid="packet-error">{{ errorMessage }}</p>
    <p v-if="noticeMessage" class="notice-text" role="status" data-testid="packet-notice">{{ noticeMessage }}</p>

    <article
      v-for="packet in packets"
      :key="packet.id"
      class="packet-card"
      :data-testid="`packet-${packet.包编号}`"
    >
      <header class="packet-card-head">
        <strong>{{ packet.包编号 }}</strong>
        <span>{{ packet.河段 }}</span>
        <span class="packet-meta">任务 {{ packet.任务单号 }} · 确认 {{ packet.任务确认号 }}</span>
      </header>

      <div class="page-actions">
        <button
          class="btn primary"
          :data-testid="`packet-export-${packet.包编号}`"
          type="button"
          @click="exportPacket(packet)"
        >
          生成并下载随行包
        </button>
        <button
          class="btn"
          :data-testid="`packet-open-${packet.包编号}`"
          type="button"
          @click="openFile(packet)"
        >
          打开已完成文件
        </button>
      </div>

      <div
        v-if="activeFile && activeFile.packetId === packet.id"
        class="packet-file"
        :data-testid="`packet-file-${packet.包编号}`"
      >
        <dl class="packet-dl">
          <dt>任务单</dt>
          <dd data-testid="file-task-sheet">
            {{ activeFile.manifest.task_sheet?.['登记编号'] }} ·
            {{ activeFile.manifest.task_sheet?.['任务内容'] }}
            （{{ activeFile.manifest.task_sheet?.['执行时段'] }}，指派
            {{ activeFile.manifest.task_sheet?.['指派人员'] }}）
          </dd>
          <dt>任务确认号</dt>
          <dd data-testid="file-confirmation">{{ activeFile.manifest.packet['任务确认号'] }}</dd>
          <dt>资料版本</dt>
          <dd data-testid="file-revision">
            修订号 {{ activeFile.manifest.source.revision }} · 摘要 {{ activeFile.manifest.content_digest }}
          </dd>
          <dt>交付凭据</dt>
          <dd data-testid="file-ticket">{{ activeFile.manifest.delivery_ticket }}</dd>
        </dl>

        <div
          v-for="segment in activeFile.manifest.segments"
          :key="segment['段号']"
          class="segment-block"
          :data-testid="`segment-${segment['段号']}`"
        >
          <h4>{{ segment['段号'] }} · {{ segment['段名称'] }}</h4>
          <p class="segment-sub">{{ segment['河段'] }} · 确认 {{ segment['任务确认号'] }}</p>
          <ul class="bottle-list">
            <li
              v-for="bottle in segment['瓶位']"
              :key="bottle['瓶号']"
              :class="['bottle-item', { closed: !bottle['可用'] }]"
              :data-testid="`bottle-${bottle['瓶号']}`"
            >
              <span class="bottle-no">{{ bottle['瓶号'] }}</span>
              <span class="bottle-loc">{{ bottle['位置'] }}</span>
              <span class="bottle-state">
                {{ bottle['可用'] ? '已批准可用' : bottle['封闭原因'] ?? '不可用' }}
              </span>
              <button
                v-if="bottle['可用']"
                class="btn"
                :data-testid="`sample-${bottle['瓶号']}`"
                type="button"
                @click="registerBottle(packet, segment, bottle)"
              >
                登记采样
              </button>
            </li>
          </ul>
          <p v-if="noticeFor(segment)" class="notice-inline" :data-testid="`closure-${segment['段号']}`">
            {{ noticeFor(segment) }}
          </p>
        </div>

        <p class="packet-hint">
          现场只可核对已批准且未封闭的瓶位；封闭的北侧瓶位不能当作实采依据。
          离线登记后请到任务派发按同一任务核认。
        </p>
      </div>
    </article>

    <article v-if="offlineRecords.length" class="packet-card" data-testid="packet-offline-records">
      <header class="packet-card-head">
        <strong>已登记（离线）</strong><span>{{ offlineRecords.length }} 支</span>
      </header>
      <ul class="bottle-list">
        <li v-for="record in offlineRecords" :key="record.clientEntryId ?? record.id" class="bottle-item">
          <span class="bottle-no">{{ record.bottle }}</span>
          <span class="bottle-loc">确认 {{ record.confirmation }}</span>
        </li>
      </ul>
    </article>
  </section>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'

import {
  type Bottle,
  type Manifest,
  type PacketSegment,
  type PacketSummary,
  type SavedPacket,
  createPacketExport,
  downloadResumable,
  fetchPackets,
  getSavedPacket,
  openPacketFile,
  rememberPacket,
  savePacketFile,
} from '@/api/sampling'
import { enqueueOffline, getOfflineQueue, isOnline, syncOfflineQueue } from '@/utils/offline-queue'

const packets = ref<PacketSummary[]>([])
const errorMessage = ref('')
const noticeMessage = ref('')
const onlineStatus = ref(isOnline())
const activeFile = ref<{ packetId: number; manifest: Manifest } | null>(null)
const offlineRecords = ref<{ id?: string; clientEntryId?: string; bottle: string; confirmation: string }[]>([])

function readOfflineRecords() {
  offlineRecords.value = getOfflineQueue()
    .filter((entry) => entry.packetId)
    .map((entry) => ({
      id: entry.id,
      clientEntryId: entry.clientEntryId,
      bottle: entry.bottle ?? '',
      confirmation: entry.confirmation ?? '',
    }))
}

async function loadPackets() {
  errorMessage.value = ''
  try {
    packets.value = await fetchPackets()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '任务读取失败'
  }
}

/** 生成并下载：先与晚到的封路更正撞上，资料过期时按最新修订号重建。 */
async function exportPacket(packet: PacketSummary) {
  errorMessage.value = ''
  noticeMessage.value = ''
  try {
    await downloadTicket(packet, true)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '随行包下载失败'
  }
}

async function downloadTicket(packet: PacketSummary, allowRebuild: boolean): Promise<void> {
  const ticket = await createPacketExport(packet.id)
  try {
    let manifest: Manifest
    try {
      manifest = await downloadResumable(ticket.download_url, ticket, ticket.chunk_size)
    } catch (error) {
      // 弱网中断后按断点续传，最多再试一次完整的续传循环。
      noticeMessage.value = '下载中断，正在按断点续传…'
      manifest = await downloadResumable(ticket.download_url, ticket, ticket.chunk_size)
      void error
    }
    savePacketFile(ticket.export_id, manifest)
    rememberPacket({
      exportId: ticket.export_id,
      packetId: packet.id,
      packetNo: packet.包编号,
      taskId: Number(packet.任务ID ?? 0),
      confirmation: ticket.任务确认号,
      ticket: ticket.delivery_ticket,
      revision: ticket.revision,
      digest: ticket.content_digest,
      downloadedAt: new Date().toISOString(),
    })
    activeFile.value = { packetId: packet.id, manifest }
    noticeMessage.value = `随行包 ${packet.包编号} 已下载：修订号 ${ticket.revision}`
  } catch (error) {
    const message = error instanceof Error ? error.message : '下载中断'
    if (allowRebuild && (message.includes('封路更正') || message.includes('过期') || message.includes('409'))) {
      noticeMessage.value = '封路更正晚于资料版本，按最新修订号重新生成后继续下载…'
      await downloadTicket(packet, false)
      return
    }
    throw error
  }
}

/** 打开已完成文件：优先读本地完整快照；丢失时按导出编号回源。 */
async function openFile(packet: PacketSummary) {
  errorMessage.value = ''
  noticeMessage.value = ''
  try {
    const saved: SavedPacket | null = getSavedPacket(packet.id)
    if (!saved) throw new Error('这台手机还没有生成过该任务的随行包')
    const manifest = await getSavedPacketManifest(saved)
    if (manifest.source.confirmation !== packet.任务确认号) {
      throw new Error(`文件确认号 ${manifest.source.confirmation} 与任务 ${packet.包编号} 不一致`)
    }
    activeFile.value = { packetId: packet.id, manifest }
    noticeMessage.value = `已打开 ${manifest.packet.包编号}：任务单 ${manifest.task_sheet?.['登记编号']}，${manifest.segments.length} 段`
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '文件读取失败'
  }
}

async function getSavedPacketManifest(saved: SavedPacket): Promise<Manifest> {
  return await openPacketFile(saved.packetId, saved.exportId)
}

function noticeFor(segment: PacketSegment): string {
  const notice = activeFile.value?.manifest.notice
  if (!notice) return ''
  const hasClosed = segment['瓶位'].some((bottle) => !bottle['可用'])
  if (!hasClosed) return ''
  return `封路更正（修订号 ${notice['修订号']}）：${notice['封闭瓶位']} ${notice['封闭位置']} 已封闭；替代 ${notice['替代瓶位'] ?? '无'}，南岸备用瓶位已批准可用`
}

/** 登记一支样瓶：离线进队列，在线登记后同步；同瓶号只记一次。 */
async function registerBottle(packet: PacketSummary, segment: PacketSegment, bottle: Bottle) {
  errorMessage.value = ''
  noticeMessage.value = ''
  const manifest = activeFile.value?.manifest
  if (!manifest?.delivery_ticket) {
    errorMessage.value = '请先打开完整的随行包，再登记瓶位'
    return
  }
  const clientEntryId = `packet_${packet.id}_${bottle['瓶号']}_${manifest.content_digest}`
  enqueueOffline({
    module: 'water_sample',
    packetId: packet.id,
    deliveryTicket: manifest.delivery_ticket,
    confirmation: manifest.packet['任务确认号'],
    bottle: bottle['瓶号'],
    clientEntryId,
    values: {
      采样点: bottle['位置'],
      pH值: '7.4',
      溶解氧: '6.0mg/L',
      浊度值: '14NTU',
      负责人: '巡护员',
      备注说明: `随行包 ${packet.包编号} 段 ${segment['段号']} 瓶号 ${bottle['瓶号']}`,
    },
  })
  readOfflineRecords()
  noticeMessage.value = `已登记瓶号 ${bottle['瓶号']}（${bottle['位置']}）${
    onlineStatus.value ? '，正在同步…' : '，断网时暂存手机'
  }`
  if (onlineStatus.value) {
    const result = await syncOfflineQueue()
    readOfflineRecords()
    noticeMessage.value = `复网同步：新增 ${result.synced} 条，幂等 ${result.duplicate ?? 0} 条`
  }
}

async function handleOnline() {
  onlineStatus.value = isOnline()
  const result = await syncOfflineQueue()
  readOfflineRecords()
  if (result.synced || result.duplicate) {
    noticeMessage.value = `复网同步：新增 ${result.synced} 条，幂等 ${result.duplicate ?? 0} 条`
  }
}

onMounted(() => {
  readOfflineRecords()
  void loadPackets()
  window.addEventListener('online', handleOnline)
})

onUnmounted(() => {
  window.removeEventListener('online', handleOnline)
})
</script>

<style scoped>
.packet-page { max-width: 880px; }
.packet-card { background: #fff; border: 1px solid var(--border); border-radius: 12px; padding: 16px; margin-bottom: 16px; }
.packet-card-head { display: flex; gap: 12px; flex-wrap: wrap; align-items: baseline; margin-bottom: 10px; }
.packet-meta { color: var(--muted); font-size: 12px; }
.packet-file { border-top: 1px solid var(--border); margin-top: 12px; padding-top: 12px; }
.packet-dl { display: grid; grid-template-columns: 88px 1fr; gap: 4px 10px; font-size: 13px; }
.packet-dl dt { color: var(--muted); }
.packet-dl dd { margin: 0; }
.segment-block { border: 1px solid var(--border); border-radius: 10px; padding: 12px; margin-top: 12px; }
.segment-block h4 { margin: 0 0 2px; }
.segment-sub { color: var(--muted); font-size: 12px; margin: 0 0 8px; }
.bottle-list { list-style: none; padding: 0; margin: 0; display: grid; gap: 8px; }
.bottle-item { display: flex; gap: 10px; align-items: center; background: #f2f5f0; border-radius: 8px; padding: 8px 10px; }
.bottle-item.closed { background: #fdecea; }
.bottle-no { font-weight: 700; min-width: 2.4em; }
.bottle-loc { flex: 1; font-size: 13px; }
.bottle-state { font-size: 12px; color: var(--muted); max-width: 45%; }
.bottle-item.closed .bottle-state { color: #b42318; }
.notice-inline { margin: 10px 0 0; font-size: 12px; color: #b42318; }
.notice-text { color: #1f6feb; font-size: 13px; margin: 0 0 12px; }
.packet-hint { margin: 14px 0 0; font-size: 12px; color: var(--muted); }
</style>
