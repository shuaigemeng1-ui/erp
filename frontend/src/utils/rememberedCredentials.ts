/**
 * 登录页「记住邮箱」本地保存。
 *
 * 出于安全要求，仅保存邮箱地址，绝不在浏览器本地存储密码；
 * 同时自动清理历史版本遗留的 `erp.remembered.tenant` / `erp.remembered.platform` 键。
 */

export type RememberScope = 'tenant' | 'platform'

const LEGACY_KEYS: readonly string[] = ['erp.remembered.tenant', 'erp.remembered.platform']
const EMAIL_KEY_PREFIX = 'erp.remembered.email.'

function emailStorageKey(scope: RememberScope): string {
  return `${EMAIL_KEY_PREFIX}${scope}`
}

/** 清理历史遗留的凭据存储键（含加密/编码密码）。 */
export function purgeLegacyCredentials(): void {
  try {
    for (const key of LEGACY_KEYS) {
      localStorage.removeItem(key)
    }
  } catch {
    // localStorage 不可用时忽略
  }
}

export function saveRememberedEmail(scope: RememberScope, email: string): void {
  purgeLegacyCredentials()
  const normalized = email.trim()
  if (!normalized) return
  try {
    localStorage.setItem(emailStorageKey(scope), normalized)
  } catch {
    // localStorage 不可用时忽略
  }
}

export function loadRememberedEmail(scope: RememberScope): string {
  purgeLegacyCredentials()
  try {
    return (localStorage.getItem(emailStorageKey(scope)) ?? '').trim()
  } catch {
    return ''
  }
}

export function clearRememberedEmail(scope: RememberScope): void {
  purgeLegacyCredentials()
  try {
    localStorage.removeItem(emailStorageKey(scope))
  } catch {
    // localStorage 不可用时忽略
  }
}
