import { computed, type Ref } from 'vue'
import type { OpsNodeAggregates, OpsNodeMetric, OpsNodeMetrics, OpsServerNode } from '@/types/ops'
import { formatDateTime } from '@/utils/format'

export type TrendRangeKey = '1h' | '24h' | '7d' | '30d'
export type TrendAxisAnchor = 'start' | 'middle' | 'end'

export interface TrendRangeOption {
  key: TrendRangeKey
  label: string
  resolution: '5m' | '1h'
  hours: number
}

export interface TrendPoint {
  timestamp: number
  iso: string
  cpu: number
  memory: number
  samples: number
}

export interface TrendYAxisTick {
  value: number
  y: number
}

export interface TrendXAxisTick {
  x: number
  y: number
  label: string
  anchor: TrendAxisAnchor
}

export interface TrendChartDot {
  timestamp: number
  x: number
  cpuY: number
  memoryY: number
}

export interface TrendChartGeometry {
  cpuPath: string
  memoryPath: string
  yTicks: TrendYAxisTick[]
  xTicks: TrendXAxisTick[]
  dots: TrendChartDot[]
}

export const TREND_RANGES: TrendRangeOption[] = [
  { key: '1h', label: '近 1 小时', resolution: '5m', hours: 1 },
  { key: '24h', label: '近 24 小时', resolution: '5m', hours: 24 },
  { key: '7d', label: '近 7 天', resolution: '1h', hours: 168 },
  { key: '30d', label: '近 30 天', resolution: '1h', hours: 720 },
]

export const CHART_WIDTH = 760
export const CHART_HEIGHT = 250
export const CHART_LEFT = 42
export const CHART_RIGHT = 16
export const CHART_TOP = 18
export const CHART_BOTTOM = 30
export const CHART_PLOT_WIDTH = CHART_WIDTH - CHART_LEFT - CHART_RIGHT
export const CHART_PLOT_HEIGHT = CHART_HEIGHT - CHART_TOP - CHART_BOTTOM
export const CHART_VIEW_BOX = `0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`
const CHART_Y_TICKS = [100, 75, 50, 25, 0]

export function percentText(value?: number | null, digits = 1): string {
  if (value === null || value === undefined) return '-'
  const parsed = Number(value)
  if (!Number.isFinite(parsed)) return '-'
  return `${parsed.toFixed(digits)}%`
}

export function numberText(value?: number | null, digits = 2): string {
  if (value === null || value === undefined) return '-'
  const parsed = Number(value)
  if (!Number.isFinite(parsed)) return '-'
  return parsed.toFixed(digits)
}

export function maxDiskPercent(metric?: OpsNodeMetric | null): number | null {
  const disks = metric?.disks ?? []
  let maximum: number | null = null
  for (const disk of disks) {
    const parsed = Number(disk.percent)
    if (!Number.isFinite(parsed)) continue
    if (maximum === null || parsed > maximum) maximum = parsed
  }
  return maximum
}

export function diskSummary(metric?: OpsNodeMetric | null): string {
  const disks = metric?.disks ?? []
  if (!disks.length) return '-'
  let top = disks[0]
  for (const disk of disks) {
    const value = Number(disk.percent)
    const topValue = Number(top.percent)
    if ((Number.isFinite(value) ? value : 0) > (Number.isFinite(topValue) ? topValue : 0)) {
      top = disk
    }
  }
  return `${top.mount || '/'} ${percentText(top.percent)}`
}

function formatTrendAxisTime(timestamp: number, rangeKey: TrendRangeKey): string {
  const formatted = formatDateTime(new Date(timestamp).toISOString())
  return rangeKey === '1h' || rangeKey === '24h' ? formatted.slice(5, 16) : formatted.slice(5, 10)
}

export function useNodeTrendSeries(options: {
  selectedNode: Ref<OpsServerNode | null>
  metricsData: Ref<OpsNodeMetrics | null>
  aggregatesData: Ref<OpsNodeAggregates | null>
  trendRangeKey: Ref<TrendRangeKey>
}) {
  const activeTrendRange = computed(
    () => TREND_RANGES.find((range) => range.key === options.trendRangeKey.value) ?? TREND_RANGES[0],
  )
  const latestMetric = computed<OpsNodeMetric | null>(
    () => options.metricsData.value?.latest ?? options.selectedNode.value?.latest_metric ?? null,
  )
  const metricRows = computed<OpsNodeMetric[]>(() => {
    const items = options.metricsData.value?.items ?? []
    return items.slice().reverse().slice(0, 30)
  })

  const trendPoints = computed<TrendPoint[]>(() => {
    const items = options.aggregatesData.value?.items ?? []
    return items
      .map((item): TrendPoint | null => {
        if (!item.bucket_start) return null
        const timestamp = Date.parse(item.bucket_start)
        if (!Number.isFinite(timestamp)) return null
        return {
          timestamp,
          iso: item.bucket_start,
          cpu: Number(item.cpu_avg) || 0,
          memory: Number(item.memory_avg) || 0,
          samples: Number(item.sample_count) || 0,
        }
      })
      .filter((point): point is TrendPoint => point !== null)
      .sort((left, right) => left.timestamp - right.timestamp)
  })

  const trendTotalSamples = computed(() =>
    trendPoints.value.reduce((total, point) => total + point.samples, 0),
  )
  const trendExpectedBuckets = computed(() => {
    const range = activeTrendRange.value
    const bucketMinutes = range.resolution === '5m' ? 5 : 60
    return Math.max(1, Math.ceil((range.hours * 60) / bucketMinutes))
  })
  const trendRangeText = computed(() => {
    const points = trendPoints.value
    if (!points.length) return ''
    return `${formatDateTime(points[0].iso)} — ${formatDateTime(points[points.length - 1].iso)}`
  })
  const trendNotice = computed(() => {
    const count = trendPoints.value.length
    if (!count) return ''
    if (count < 2) {
      return `样本不足：当前只有 ${count} 个聚合桶，趋势线可能不完整。`
    }
    const expected = trendExpectedBuckets.value
    if (count < expected * 0.5) {
      return `样本覆盖较少：当前 ${count} / ${expected} 个聚合桶，趋势仅供参考。`
    }
    return ''
  })
  const trendGranularityText = computed(() =>
    activeTrendRange.value.resolution === '5m' ? '5 分钟' : '1 小时',
  )

  const trendChart = computed<TrendChartGeometry>(() => {
    const points = trendPoints.value
    const yTicks = CHART_Y_TICKS.map((value) => ({
      value,
      y: CHART_TOP + (1 - value / 100) * CHART_PLOT_HEIGHT,
    }))
    if (!points.length) {
      return { cpuPath: '', memoryPath: '', yTicks, xTicks: [], dots: [] }
    }

    const first = points[0]
    const last = points[points.length - 1]
    const timeSpan = Math.max(1, last.timestamp - first.timestamp)
    const centerX = CHART_LEFT + CHART_PLOT_WIDTH / 2
    const toX = (timestamp: number): number =>
      points.length === 1
        ? centerX
        : CHART_LEFT + ((timestamp - first.timestamp) / timeSpan) * CHART_PLOT_WIDTH
    const toY = (value: number): number =>
      CHART_TOP + (1 - Math.min(100, Math.max(0, Number(value) || 0)) / 100) * CHART_PLOT_HEIGHT
    const pathFor = (field: 'cpu' | 'memory'): string =>
      points
        .map(
          (point, index) =>
            `${index === 0 ? 'M' : 'L'} ${toX(point.timestamp).toFixed(2)} ${toY(point[field]).toFixed(2)}`,
        )
        .join(' ')

    const labelY = CHART_TOP + CHART_PLOT_HEIGHT + 18
    const xTicks: TrendXAxisTick[] =
      points.length === 1
        ? [
            {
              x: centerX,
              y: labelY,
              label: formatTrendAxisTime(first.timestamp, activeTrendRange.value.key),
              anchor: 'middle',
            },
          ]
        : [0, 0.25, 0.5, 0.75, 1].map((ratio, index) => ({
            x: CHART_LEFT + CHART_PLOT_WIDTH * ratio,
            y: labelY,
            label: formatTrendAxisTime(
              first.timestamp + timeSpan * ratio,
              activeTrendRange.value.key,
            ),
            anchor: index === 0 ? 'start' : index === 4 ? 'end' : 'middle',
          }))

    const dotSource = points.length <= 48 ? points : [last]
    const dots = dotSource.map((point) => ({
      timestamp: point.timestamp,
      x: toX(point.timestamp),
      cpuY: toY(point.cpu),
      memoryY: toY(point.memory),
    }))

    return {
      cpuPath: pathFor('cpu'),
      memoryPath: pathFor('memory'),
      yTicks,
      xTicks,
      dots,
    }
  })

  return {
    activeTrendRange,
    latestMetric,
    metricRows,
    trendPoints,
    trendTotalSamples,
    trendExpectedBuckets,
    trendRangeText,
    trendNotice,
    trendGranularityText,
    trendChart,
  }
}
