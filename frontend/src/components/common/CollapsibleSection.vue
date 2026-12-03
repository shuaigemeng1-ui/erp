<script setup lang="ts">
import { ArrowDown, Refresh } from '@element-plus/icons-vue'

const props = withDefaults(
  defineProps<{
    title: string
    subtitle?: string
    modelValue?: boolean
    loading?: boolean
    error?: string
    count?: number | string | null
    showRefresh?: boolean
  }>(),
  {
    subtitle: '',
    modelValue: true,
    loading: false,
    error: '',
    count: null,
    showRefresh: true,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  refresh: []
  retry: []
}>()

function toggle(): void {
  emit('update:modelValue', !props.modelValue)
}
</script>

<template>
  <el-card shadow="never" class="page-card collapsible-section">
    <div
      class="section-header"
      role="button"
      tabindex="0"
      :aria-expanded="modelValue"
      @click="toggle"
      @keyup.enter="toggle"
      @keyup.space.prevent="toggle"
    >
      <div class="section-header-left">
        <el-icon class="section-chevron" :class="{ expanded: modelValue }">
          <ArrowDown />
        </el-icon>
        <div class="section-titles">
          <div class="section-title-row">
            <span class="section-name">{{ title }}</span>
            <el-tag
              v-if="count !== null && count !== undefined"
              size="small"
              type="info"
              effect="plain"
              class="num"
              disable-transitions
            >
              {{ count }}
            </el-tag>
            <slot name="badge" />
          </div>
          <div v-if="subtitle" class="section-sub">{{ subtitle }}</div>
        </div>
      </div>

      <div class="section-header-actions" @click.stop>
        <slot name="actions" />
        <el-button
          v-if="showRefresh"
          text
          size="small"
          :icon="Refresh"
          :loading="loading"
          title="刷新本模块"
          @click="emit('refresh')"
        >
          刷新
        </el-button>
      </div>
    </div>

    <div v-show="modelValue" class="section-body">
      <el-alert
        v-if="error"
        type="error"
        :title="error"
        :closable="false"
        show-icon
        class="section-error"
      >
        <el-button text type="primary" size="small" :loading="loading" @click="emit('retry')">
          重试
        </el-button>
      </el-alert>

      <el-skeleton v-else-if="loading && !count" :rows="3" animated />

      <div v-else v-loading="loading">
        <slot />
      </div>
    </div>
  </el-card>
</template>

<style scoped>
.collapsible-section :deep(.el-card__body) {
  padding: 0;
}

.section-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 20px;
  cursor: pointer;
  user-select: none;
  transition: background-color 0.15s ease;
}

.section-header:hover {
  background-color: var(--erp-surface-subtle);
}

.section-header-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.section-chevron {
  font-size: 15px;
  color: var(--erp-text-muted);
  transition: transform 0.2s ease;
  transform: rotate(-90deg);
  flex-shrink: 0;
}

.section-chevron.expanded {
  transform: rotate(0deg);
}

.section-titles {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.section-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.section-name {
  font-size: 15px;
  font-weight: 600;
  color: var(--erp-text);
}

.section-sub {
  font-size: 12px;
  color: var(--erp-text-muted);
}

.section-header-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.section-body {
  padding: 16px 20px 20px;
  border-top: 1px solid var(--erp-border-subtle);
}

.section-error {
  margin-bottom: 4px;
}
</style>
