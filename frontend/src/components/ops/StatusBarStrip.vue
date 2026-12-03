<script setup lang="ts">
import { computed, ref } from 'vue'
import type { OpsStatusBucket, OpsStatusBucketStatus } from '@/types/ops'

const props = withDefaults(
  defineProps<{
    buckets: OpsStatusBucket[]
    metricLabel?: string
    compact?: boolean
  }>(),
  {
    metricLabel: '可用性',
    compact: false,
  },
)

const hoveredIdx = ref<number | null>(null)

const hoveredBucket = computed<OpsStatusBucket | null>(() => {
  if (hoveredIdx.value === null) return null
  return props.buckets[hoveredIdx.value] ?? null
})

const tooltipLeftPct = computed(() => {
  if (hoveredIdx.value === null || !props.buckets.length) return 50
  const raw = ((hoveredIdx.value + 0.5) / props.buckets.length) * 100
  return Math.max(12, Math.min(88, raw))
})

const STATUS_TEXT: Record<OpsStatusBucketStatus, string> = {
  operational: '运行正常',
  minor: '轻微波动',
  degraded: '性能降级',
  outage: '服务故障',
  no_data: '暂无采样',
}

function formatClockRange(startIso: string, endIso: string): string {
  const s = new Date(startIso)
  const e = new Date(endIso)
  if (Number.isNaN(s.getTime()) || Number.isNaN(e.getTime())) return `${startIso} ~ ${endIso}`
  const pad = (n: number) => String(n).padStart(2, '0')
  const sameDay = s.getMonth() === e.getMonth() && s.getDate() === e.getDate()
  const sPart = `${pad(s.getMonth() + 1)}/${pad(s.getDate())} ${pad(s.getHours())}:${pad(s.getMinutes())}`
  const ePart = sameDay
    ? `${pad(e.getHours())}:${pad(e.getMinutes())}`
    : `${pad(e.getMonth() + 1)}/${pad(e.getDate())} ${pad(e.getHours())}:${pad(e.getMinutes())}`
  return `${sPart} - ${ePart}`
}
</script>

<template>
  <div
    class="status-strip-wrap"
    :class="{ compact }"
    @mouseleave="hoveredIdx = null"
  >
    <div class="status-strip" role="list" :aria-label="metricLabel">
      <div
        v-for="(bucket, idx) in buckets"
        :key="bucket.start || idx"
        role="listitem"
        class="status-bar"
        :class="[`is-${bucket.status}`, { 'is-active': hoveredIdx === idx }]"
        @mouseenter="hoveredIdx = idx"
      />
    </div>

    <div
      v-if="hoveredBucket"
      class="status-tooltip"
      :style="{ left: `${tooltipLeftPct}%` }"
    >
      <div class="tooltip-time num">
        {{ formatClockRange(hoveredBucket.start, hoveredBucket.end) }}
      </div>
      <div class="tooltip-status-row">
        <span class="tooltip-dot" :class="`is-${hoveredBucket.status}`" />
        <span class="tooltip-status-text">{{ STATUS_TEXT[hoveredBucket.status] }}</span>
        <span v-if="hoveredBucket.rate_pct !== null" class="tooltip-rate num">
          {{ metricLabel }} {{ hoveredBucket.rate_pct.toFixed(2) }}%
        </span>
      </div>
      <div v-if="hoveredBucket.total > 0" class="tooltip-metrics num">
        <span>样本 {{ hoveredBucket.total }}</span>
        <span>异常 {{ hoveredBucket.failed }}</span>
        <span v-if="hoveredBucket.p95_ms !== null">P95 {{ hoveredBucket.p95_ms }}ms</span>
        <span v-else-if="hoveredBucket.avg_ms !== null">平均 {{ hoveredBucket.avg_ms }}ms</span>
      </div>
      <div v-if="hoveredBucket.note" class="tooltip-note">
        {{ hoveredBucket.note }}
      </div>
    </div>
  </div>
</template>

<style scoped>
.status-strip-wrap {
  position: relative;
  padding: 2px 0;
}

.status-strip {
  display: flex;
  align-items: center;
  gap: 2px;
  width: 100%;
  height: 30px;
}

.status-strip-wrap.compact .status-strip {
  height: 22px;
}

.status-bar {
  flex: 1 1 0;
  min-width: 2px;
  height: 100%;
  border-radius: 3px;
  transition: transform 0.12s ease, opacity 0.12s ease;
  cursor: pointer;
}

.status-bar:hover,
.status-bar.is-active {
  transform: scaleY(1.16);
  opacity: 0.92;
  box-shadow: 0 0 0 1px rgba(15, 23, 42, 0.16);
}

.status-bar.is-operational {
  background-color: #22c55e;
}

.status-bar.is-minor {
  background-color: #eab308;
}

.status-bar.is-degraded {
  background-color: #f97316;
}

.status-bar.is-outage {
  background-color: #ef4444;
}

.status-bar.is-no_data {
  background-color: #e5e7eb;
}

.status-tooltip {
  position: absolute;
  bottom: calc(100% + 8px);
  transform: translateX(-50%);
  z-index: 30;
  min-width: 220px;
  max-width: 280px;
  padding: 10px 12px;
  border-radius: 8px;
  background: #0f172a;
  color: #f8fafc;
  font-size: 12px;
  line-height: 1.45;
  box-shadow: 0 10px 25px rgba(15, 23, 42, 0.25);
  pointer-events: none;
  white-space: normal;
}

.tooltip-time {
  color: #94a3b8;
  font-size: 11px;
  margin-bottom: 4px;
}

.tooltip-status-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
}

.tooltip-dot {
  width: 8px;
  height: 8px;
  border-radius: 999px;
  flex-shrink: 0;
}

.tooltip-dot.is-operational {
  background: #22c55e;
}
.tooltip-dot.is-minor {
  background: #eab308;
}
.tooltip-dot.is-degraded {
  background: #f97316;
}
.tooltip-dot.is-outage {
  background: #ef4444;
}
.tooltip-dot.is-no_data {
  background: #94a3b8;
}

.tooltip-rate {
  margin-left: auto;
  color: #e2e8f0;
  font-weight: 600;
}

.tooltip-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 5px;
  color: #cbd5e1;
  font-size: 11px;
}

.tooltip-note {
  margin-top: 4px;
  color: #94a3b8;
  font-size: 11px;
}
</style>
