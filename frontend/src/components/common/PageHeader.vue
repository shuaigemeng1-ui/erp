<script setup lang="ts">
import { useRouter } from 'vue-router'
import { ArrowLeft } from '@element-plus/icons-vue'

const props = withDefaults(
  defineProps<{
    title: string
    subtitle?: string
    backTo?: string
  }>(),
  {
    subtitle: '',
    backTo: '',
  },
)

const router = useRouter()

function goBack(): void {
  if (!props.backTo) return
  void router.push(props.backTo)
}
</script>

<template>
  <div class="page-header">
    <div class="page-header-main">
      <el-button
        v-if="backTo"
        class="page-header-back"
        text
        :icon="ArrowLeft"
        @click="goBack"
      >
        返回
      </el-button>
      <div class="page-header-text">
        <div class="page-header-title-row">
          <h1 class="page-header-title">{{ title }}</h1>
          <slot name="badge" />
        </div>
        <p v-if="subtitle" class="page-header-subtitle">{{ subtitle }}</p>
      </div>
    </div>
    <div v-if="$slots.actions" class="page-header-actions">
      <slot name="actions" />
    </div>
  </div>
</template>

<style scoped>
.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}

.page-header-main {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  min-width: 0;
}

.page-header-back {
  margin-top: 2px;
  padding-left: 6px;
  padding-right: 8px;
  color: var(--app-text-secondary);
}

.page-header-text {
  min-width: 0;
}

.page-header-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.page-header-title {
  margin: 0;
  font-size: 20px;
  font-weight: 650;
  line-height: 1.35;
  color: var(--app-text);
}

.page-header-subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  line-height: 1.45;
  color: var(--app-muted);
}

.page-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  flex-shrink: 0;
}

@media (max-width: 768px) {
  .page-header {
    flex-direction: column;
  }
}
</style>
