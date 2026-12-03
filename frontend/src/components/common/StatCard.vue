<script setup lang="ts">
withDefaults(
  defineProps<{
    label: string
    value: string | number
    hint?: string
    tone?: 'default' | 'primary' | 'success' | 'warning' | 'danger'
    clickable?: boolean
  }>(),
  {
    hint: '',
    tone: 'default',
    clickable: false,
  },
)

const emit = defineEmits<{
  click: []
}>()
</script>

<template>
  <div
    class="stat-card"
    :class="[`stat-card--${tone}`, { 'stat-card--clickable': clickable }]"
    @click="clickable && emit('click')"
  >
    <div class="stat-card-head">
      <span class="stat-card-label">{{ label }}</span>
      <slot name="badge" />
    </div>
    <div class="stat-card-value num">{{ value }}</div>
    <div v-if="hint" class="stat-card-hint">{{ hint }}</div>
  </div>
</template>

<style scoped>
.stat-card {
  position: relative;
  padding: 16px 18px;
  background-color: var(--app-surface);
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-md);
  box-shadow: var(--app-shadow-sm);
  transition: transform 0.15s ease, box-shadow 0.15s ease, border-color 0.15s ease;
}

.stat-card::before {
  content: '';
  position: absolute;
  left: 0;
  top: 14px;
  bottom: 14px;
  width: 3px;
  border-radius: 0 3px 3px 0;
  background-color: transparent;
}

.stat-card--primary::before {
  background-color: #2563eb;
}

.stat-card--success::before {
  background-color: #16a34a;
}

.stat-card--warning::before {
  background-color: #d97706;
}

.stat-card--danger::before {
  background-color: #dc2626;
}

.stat-card--clickable {
  cursor: pointer;
}

.stat-card--clickable:hover {
  transform: translateY(-1px);
  border-color: #cbd5e1;
  box-shadow: var(--app-shadow-md);
}

.stat-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}

.stat-card-label {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--app-muted);
}

.stat-card-value {
  font-size: 26px;
  font-weight: 700;
  line-height: 1.2;
  color: var(--app-text);
}

.stat-card--danger .stat-card-value {
  color: #dc2626;
}

.stat-card--success .stat-card-value {
  color: #15803d;
}

.stat-card--warning .stat-card-value {
  color: #b45309;
}

.stat-card-hint {
  margin-top: 6px;
  font-size: 12px;
  color: var(--app-muted);
}
</style>
