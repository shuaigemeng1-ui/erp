import { ref, type Ref } from 'vue'
import { describeApiError } from '@/api/http'

export interface UseAsyncSectionOptions<T> {
  initialData?: T
  immediate?: boolean
  onLoaded?: (value: T) => void
}

export interface AsyncSectionState<T> {
  data: Ref<T>
  loading: Ref<boolean>
  error: Ref<string>
  loaded: Ref<boolean>
  load: () => Promise<T | undefined>
  reload: () => Promise<T | undefined>
  ensureLoaded: () => Promise<T | undefined>
  reset: () => void
}

/**
 * 独立模块异步请求复用 Composable：
 * - 自带单调请求序号，防止快速切换 ID 时旧请求覆盖新状态；
 * - 支持立即加载（load）或折叠卡片展开时按需懒加载（ensureLoaded）。
 */
export function useAsyncSection<T>(
  fetcher: () => Promise<T>,
  options: UseAsyncSectionOptions<T> = {},
): AsyncSectionState<T> {
  const data = ref(options.initialData as T) as Ref<T>
  const loading = ref(false)
  const error = ref('')
  const loaded = ref(false)
  let seq = 0

  async function load(): Promise<T | undefined> {
    const token = ++seq
    loading.value = true
    error.value = ''
    try {
      const result = await fetcher()
      if (token !== seq) return undefined
      data.value = result
      loaded.value = true
      options.onLoaded?.(result)
      return result
    } catch (cause) {
      if (token !== seq) return undefined
      error.value = describeApiError(cause)
      return undefined
    } finally {
      if (token === seq) {
        loading.value = false
      }
    }
  }

  function reload(): Promise<T | undefined> {
    return load()
  }

  function ensureLoaded(): Promise<T | undefined> {
    if (loaded.value || loading.value) {
      return Promise.resolve(data.value)
    }
    return load()
  }

  function reset(): void {
    seq++
    data.value = options.initialData as T
    loading.value = false
    error.value = ''
    loaded.value = false
  }

  if (options.immediate) {
    void load()
  }

  return {
    data,
    loading,
    error,
    loaded,
    load,
    reload,
    ensureLoaded,
    reset,
  }
}
