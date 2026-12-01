import { computed, ref, watch, type Ref } from 'vue'
import type { ResultItem } from '@/types/result.d.ts'
import type { WatchTargetStatusItem } from '@/types/watchlist.d.ts'
import * as watchlistApi from '@/api/watchlist'

export function useWatchTargets(results: Ref<ResultItem[]>, resultSet: Ref<string | null>) {
  const statusByItemId = ref<Record<string, WatchTargetStatusItem>>({})
  const pendingIds = ref<Set<string>>(new Set())
  const errorsByItemId = ref<Record<string, string>>({})
  let statusGeneration = 0

  function itemIdOf(item: ResultItem): string {
    return String(item.商品信息?.商品ID || '').trim()
  }

  function setPending(itemId: string, pending: boolean) {
    const next = new Set(pendingIds.value)
    if (pending) next.add(itemId)
    else next.delete(itemId)
    pendingIds.value = next
  }

  async function refreshStatuses() {
    const ids = results.value.map(itemIdOf).filter(Boolean).slice(0, 100)
    const generation = ++statusGeneration
    if (ids.length === 0) {
      statusByItemId.value = {}
      return
    }
    try {
      const response = await watchlistApi.getWatchTargetStatuses(ids)
      if (generation !== statusGeneration) return
      statusByItemId.value = Object.fromEntries(response.items.map((item) => [item.item_id, item]))
    } catch {
      if (generation === statusGeneration) statusByItemId.value = {}
    }
  }

  async function add(item: ResultItem) {
    const itemId = itemIdOf(item)
    const currentResultSet = resultSet.value
    if (!itemId || !currentResultSet || pendingIds.value.has(itemId)) return
    setPending(itemId, true)
    const nextErrors = { ...errorsByItemId.value }
    delete nextErrors[itemId]
    errorsByItemId.value = nextErrors
    try {
      const response = await watchlistApi.addWatchTarget(currentResultSet, itemId)
      statusByItemId.value = {
        ...statusByItemId.value,
        [itemId]: {
          item_id: itemId,
          target_id: response.target.id,
          status: response.target.status,
          updated_at: response.target.updated_at,
        },
      }
      return response
    } catch (error) {
      errorsByItemId.value = {
        ...errorsByItemId.value,
        [itemId]: error instanceof Error ? error.message : String(error),
      }
      throw error
    } finally {
      setPending(itemId, false)
    }
  }

  async function setStatus(item: ResultItem, status: 'tracking' | 'paused') {
    const itemId = itemIdOf(item)
    const current = statusByItemId.value[itemId]
    if (!itemId || !current?.target_id || pendingIds.value.has(itemId)) return
    setPending(itemId, true)
    try {
      const response = await watchlistApi.updateWatchTarget(current.target_id, status)
      statusByItemId.value = {
        ...statusByItemId.value,
        [itemId]: {
          item_id: itemId,
          target_id: response.target.id,
          status: response.target.status,
          updated_at: response.target.updated_at,
        },
      }
      const nextErrors = { ...errorsByItemId.value }
      delete nextErrors[itemId]
      errorsByItemId.value = nextErrors
      return response
    } catch (error) {
      errorsByItemId.value = {
        ...errorsByItemId.value,
        [itemId]: error instanceof Error ? error.message : String(error),
      }
      throw error
    } finally {
      setPending(itemId, false)
    }
  }

  watch([results, resultSet], refreshStatuses, { immediate: true })

  return {
    statusByItemId: computed(() => statusByItemId.value),
    pendingIds: computed(() => pendingIds.value),
    errorsByItemId: computed(() => errorsByItemId.value),
    refreshStatuses,
    add,
    setStatus,
  }
}
