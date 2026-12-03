<script setup lang="ts">
import { watch } from 'vue'
import { salesApi } from '@/api/sales'
import { useAsyncSection } from '@/composables/useAsyncSection'
import CollapsibleSection from '@/components/common/CollapsibleSection.vue'
import JsonBlock from '@/components/JsonBlock.vue'
import { formatDateTime, textOrDash } from '@/utils/format'
import type { EntityId, OrderRawPayload } from '@/types'

const props = defineProps<{
  tenantId: EntityId
  orderId: EntityId
}>()

const expanded = defineModel<boolean>('expanded', { default: false })

const {
  data: rawData,
  loading,
  error,
  loaded,
  reload,
  ensureLoaded,
  reset,
} = useAsyncSection<OrderRawPayload | null>(
  () => salesApi.orderRaw(props.tenantId, props.orderId),
  { initialData: null },
)

watch(
  () => [props.tenantId, props.orderId],
  () => {
    reset()
    if (expanded.value) {
      void ensureLoaded()
    }
  },
)

watch(expanded, (isOpen) => {
  if (isOpen && !loaded.value) {
    void ensureLoaded()
  }
})

defineExpose({ reload })
</script>

<template>
  <CollapsibleSection
    v-model="expanded"
    title="平台原始报文 (JSON)"
    subtitle="默认折叠，展开时按需独立拉取原始抓单报文"
    :loading="loading"
    :error="error"
    @refresh="reload()"
    @retry="reload()"
  >
    <template v-if="rawData">
      <div class="raw-meta text-muted">
        <span>渠道：{{ textOrDash(rawData.channel) }}</span>
        <span v-if="rawData.raw_id">报文 ID：<span class="mono">{{ rawData.raw_id }}</span></span>
        <span v-if="rawData.fetched_at" class="num">抓单时间：{{ formatDateTime(rawData.fetched_at) }}</span>
      </div>
      <JsonBlock :value="rawData.payload" empty-text="接口未返回原始报文" />
    </template>
    <el-empty v-else-if="!loading && loaded" description="暂无原始报文记录" :image-size="48" />
  </CollapsibleSection>
</template>

<style scoped>
.raw-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 16px;
  font-size: 12px;
  margin-bottom: 10px;
}
</style>
