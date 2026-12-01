import { computed, onMounted, ref, watch, type Ref } from 'vue'
import type { ResultItem } from '@/types/result.d.ts'
import type {
  PendingSelectionAction,
  SelectionBusinessState,
  SelectionPreview,
  SelectionPreviewPayload,
  SelectionReceipt,
  SelectionSpace,
  SelectionStatusItem,
  SelectionTarget,
} from '@/types/selection.d.ts'
import * as selectionApi from '@/api/selection'
import { HttpError } from '@/lib/http'

const MAX_SELECTION = 100
const PENDING_STORAGE_KEY = 'selectionPendingAction'

export interface UseSelectionOptions {
  /** 当前结果集（结果文件名），作为预览的来源标识。 */
  resultSet: Ref<string | null>
  /** 当前分页/筛选/排序，必须与页面展示完全一致。 */
  query: Ref<SelectionPreviewPayload['query']>
  /** 结果文件 + 筛选 + 分页；变化时清空选择与状态。 */
  scopeKey: Ref<string>
}

type TargetsState = 'idle' | 'loading' | 'ready' | 'unavailable'

function newId(prefix: string): string {
  const random = Math.random().toString(36).slice(2, 12)
  return `${prefix}-${Date.now().toString(36)}-${random}`.replace(/[^A-Za-z0-9._~-]/g, '')
}

function isSha256(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-f]{64}$/.test(value)
}

function isSafeTarget(value: unknown): value is SelectionTarget {
  if (!value || typeof value !== 'object') return false
  const target = value as Record<string, unknown>
  return (
    typeof target.space_id === 'string' &&
    typeof target.profile_id === 'string' &&
    typeof target.keyword_id === 'string' &&
    typeof target.expected_profile_version === 'number' &&
    target.expected_profile_version >= 1
  )
}

function loadPendingAction(): PendingSelectionAction | null {
  try {
    const raw = localStorage.getItem(PENDING_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<PendingSelectionAction>
    if (
      typeof parsed.actionId === 'string' &&
      typeof parsed.previewId === 'string' &&
      isSha256(parsed.previewHash) &&
      isSafeTarget(parsed.target) &&
      Array.isArray(parsed.rowKeys) &&
      parsed.rowKeys.length > 0 &&
      parsed.rowKeys.length <= MAX_SELECTION &&
      parsed.rowKeys.every(isSha256) &&
      typeof parsed.createdAt === 'string'
    ) {
      return parsed as PendingSelectionAction
    }
  } catch {
    /* ignore corrupt local state */
  }
  localStorage.removeItem(PENDING_STORAGE_KEY)
  return null
}

function savePendingAction(action: PendingSelectionAction) {
  // 只保存非秘密标识：用于重启/断网后按同一 action_id 核对回执。
  localStorage.setItem(PENDING_STORAGE_KEY, JSON.stringify(action))
}

function clearPendingAction() {
  localStorage.removeItem(PENDING_STORAGE_KEY)
}

export function useSelection(results: Ref<ResultItem[]>, options: UseSelectionOptions) {
  const targetsState = ref<TargetsState>('idle')
  const targetsErrorCode = ref<string | null>(null)
  const spaces = ref<SelectionSpace[]>([])
  const deepLinkOrigin = ref<string | null>(null)
  const activeSpaceId = ref<string | null>(null)

  /** 选择顺序保留，便于回执按顺序展示。 */
  const selectedIds = ref<string[]>([])
  const fingerprintById = ref<Record<string, string>>({})
  const selectedSet = computed(() => new Set(selectedIds.value))
  const selectedCount = computed(() => selectedIds.value.length)
  const isSelectionFull = computed(() => selectedCount.value >= MAX_SELECTION)

  const statusByItemId = ref<Record<string, SelectionStatusItem>>({})
  const statusCheckedAt = ref<string | null>(null)

  const preview = ref<SelectionPreview | null>(null)
  const receipt = ref<SelectionReceipt | null>(null)
  const pendingAction = ref<PendingSelectionAction | null>(null)
  const isPreviewing = ref(false)
  const isConfirming = ref(false)
  const isRecovering = ref(false)
  const flowError = ref<string | null>(null)

  const targetsEnabled = computed(() => targetsState.value === 'ready')
  const targetsUnavailable = computed(
    () => targetsState.value === 'unavailable' || targetsState.value === 'idle'
  )

  /** 当前活动空间（状态读回与深链都以它为准）。 */
  const activeSpace = computed(
    () => spaces.value.find((space) => space.space_id === activeSpaceId.value) || null
  )

  const defaultTarget = computed<SelectionTarget | null>(() => {
    const space = activeSpace.value || spaces.value[0]
    if (!space) return null
    const profile = space.profiles?.[0]
    if (!profile) return null
    const keyword = profile.keywords?.[0]
    if (!keyword) return null
    return {
      space_id: space.space_id,
      profile_id: profile.profile_id,
      keyword_id: keyword.keyword_id,
      expected_profile_version: profile.version,
    }
  })

  function itemIdOf(item: ResultItem): string {
    return String(item.商品信息?.商品ID || '').trim()
  }

  function canSelect(item: ResultItem): boolean {
    return targetsEnabled.value && Boolean(itemIdOf(item)) && Boolean(item._display_fingerprint)
  }

  function isSelected(itemId: string): boolean {
    return selectedSet.value.has(itemId)
  }

  function selectItem(item: ResultItem): 'added' | 'removed' | 'limit' | 'unavailable' {
    if (!canSelect(item)) return 'unavailable'
    const itemId = itemIdOf(item)
    if (selectedSet.value.has(itemId)) {
      removeItem(itemId)
      return 'removed'
    }
    if (isSelectionFull.value) return 'limit'
    selectedIds.value = [...selectedIds.value, itemId]
    fingerprintById.value = {
      ...fingerprintById.value,
      [itemId]: String(item._display_fingerprint),
    }
    return 'added'
  }

  /** 单品快捷流程：清空后只选中该商品。 */
  function selectOnly(item: ResultItem): boolean {
    if (!canSelect(item)) return false
    const itemId = itemIdOf(item)
    selectedIds.value = [itemId]
    fingerprintById.value = { [itemId]: String(item._display_fingerprint) }
    return true
  }

  function removeItem(itemId: string) {
    if (!selectedSet.value.has(itemId)) return
    selectedIds.value = selectedIds.value.filter((id) => id !== itemId)
    const next = { ...fingerprintById.value }
    delete next[itemId]
    fingerprintById.value = next
  }

  function clearSelection() {
    selectedIds.value = []
    fingerprintById.value = {}
  }

  /** 只保留当前页仍可见的选择，避免服务端重验时出现“不可见”冲突。 */
  function pruneSelection() {
    // 隐藏/过期商品不会进入服务端重验范围，提前移出选择。
    const visible = new Set(
      results.value
        .filter((item) => item._effective_hidden !== true && item._status !== 'hidden')
        .map(itemIdOf)
        .filter(Boolean)
    )
    const kept = selectedIds.value.filter((id) => visible.has(id))
    if (kept.length === selectedIds.value.length) return
    selectedIds.value = kept
    const next: Record<string, string> = {}
    for (const id of kept) {
      if (fingerprintById.value[id]) next[id] = fingerprintById.value[id]
    }
    fingerprintById.value = next
  }

  function selectedPayload(): Array<{ item_id: string; display_fingerprint: string }> {
    return selectedIds.value
      .map((itemId) => ({
        item_id: itemId,
        display_fingerprint: fingerprintById.value[itemId],
      }))
      .filter(
        (entry): entry is { item_id: string; display_fingerprint: string } =>
          typeof entry.display_fingerprint === 'string' && isSha256(entry.display_fingerprint)
      )
  }

  function setActiveSpace(spaceId: string | null) {
    if (spaceId === activeSpaceId.value) return
    activeSpaceId.value = spaceId
    statusByItemId.value = {}
    statusCheckedAt.value = null
    refreshStatuses()
  }

  async function loadTargets(force = false) {
    if (targetsState.value === 'loading' && !force) return
    targetsState.value = 'loading'
    targetsErrorCode.value = null
    try {
      const response = await selectionApi.getSelectionTargets()
      spaces.value = Array.isArray(response.spaces) ? response.spaces : []
      deepLinkOrigin.value = response.deep_link_origin || null
      targetsState.value = 'ready'
      const stored = localStorage.getItem('selectionActiveSpace')
      const allowed = new Set(spaces.value.map((space) => space.space_id))
      if (stored && allowed.has(stored)) {
        activeSpaceId.value = stored
      } else if (!activeSpaceId.value || !allowed.has(activeSpaceId.value)) {
        activeSpaceId.value = spaces.value[0]?.space_id || null
      }
      refreshStatuses()
    } catch (error) {
      targetsState.value = 'unavailable'
      targetsErrorCode.value = error instanceof HttpError ? error.code || 'unavailable' : 'unavailable'
      spaces.value = []
      deepLinkOrigin.value = null
      statusByItemId.value = {}
    }
  }

  let statusGeneration = 0
  let scopeGeneration = 0

  async function refreshStatuses(itemIds?: string[]) {
    const spaceId = activeSpaceId.value
    if (targetsState.value !== 'ready' || !spaceId) return
    const ids = (itemIds || results.value.map(itemIdOf)).filter(Boolean).slice(0, MAX_SELECTION)
    if (ids.length === 0) {
      statusByItemId.value = {}
      return
    }
    const generation = ++statusGeneration
    try {
      const response = await selectionApi.querySelectionStatus(spaceId, ids)
      if (generation !== statusGeneration) return
      const next: Record<string, SelectionStatusItem> = {}
      for (const item of response.items) next[item.item_id] = item
      for (const id of ids) {
        if (!next[id]) {
          next[id] = { item_id: id, state: 'unknown', product_id: null, relation_version: null }
        }
      }
      statusByItemId.value = next
      statusCheckedAt.value = response.checked_at
    } catch {
      if (generation !== statusGeneration) return
      // 断网或后端不可用时显式标记未知，绝不沿用旧状态冒充成功。
      const next: Record<string, SelectionStatusItem> = {}
      for (const id of ids) {
        next[id] = { item_id: id, state: 'unknown', product_id: null, relation_version: null }
      }
      statusByItemId.value = next
      statusCheckedAt.value = null
    }
  }

  function businessState(itemId: string): SelectionBusinessState | null {
    if (!targetsEnabled.value || !activeSpaceId.value) return null
    return statusByItemId.value[itemId]?.state || 'unknown'
  }

  function deepLink(itemId: string): string | null {
    const origin = deepLinkOrigin.value
    const spaceId = activeSpaceId.value
    const productId = statusByItemId.value[itemId]?.product_id
    if (!origin || !spaceId || typeof productId !== 'string' || !productId) return null
    return `${origin.replace(/\/+$/, '')}/spaces/${encodeURIComponent(spaceId)}/products/${encodeURIComponent(productId)}`
  }

  async function createPreview(target: SelectionTarget): Promise<SelectionPreview> {
    const resultSet = options.resultSet.value
    if (!resultSet) throw new Error('no_result_set')
    const selected = selectedPayload()
    if (selected.length === 0) throw new Error('empty_selection')
    if (selected.length > MAX_SELECTION) throw new Error('too_many_rows')
    const generation = scopeGeneration
    isPreviewing.value = true
    flowError.value = null
    receipt.value = null
    try {
      const reply = await selectionApi.createSelectionPreview({
        result_set: resultSet,
        query: options.query.value,
        selected,
        target,
        request_id: newId('req'),
      })
      // 预览返回前若已切换文件/筛选/分页，丢弃旧的预览响应。
      if (generation !== scopeGeneration) return reply
      preview.value = reply
      setActiveSpace(target.space_id)
      return reply
    } finally {
      isPreviewing.value = false
    }
  }

  async function confirmPreview(target: SelectionTarget): Promise<SelectionReceipt> {
    const current = preview.value
    if (!current) throw new Error('preview_missing')
    const rowKeys = current.rows.filter((row) => row.valid).map((row) => row.row_key)
    if (rowKeys.length === 0) throw new Error('no_valid_rows')
    // 同一预览的重试必须复用原动作标识，超时不能悄悄生成新动作。
    const previous = pendingAction.value
    const reusable =
      previous !== null &&
      previous.previewId === current.preview_id &&
      previous.previewHash === current.preview_hash &&
      previous.target.space_id === target.space_id &&
      previous.target.profile_id === target.profile_id &&
      previous.target.keyword_id === target.keyword_id &&
      previous.target.expected_profile_version === target.expected_profile_version &&
      previous.rowKeys.length === rowKeys.length &&
      previous.rowKeys.every((key, index) => key === rowKeys[index])
    const action: PendingSelectionAction = reusable
      ? previous
      : {
          actionId: newId('act'),
          previewId: current.preview_id,
          previewHash: current.preview_hash,
          target,
          rowKeys,
          createdAt: new Date().toISOString(),
        }
    // 先落本地再提交：网络中断后可按同一 action_id 幂等核对。
    savePendingAction(action)
    pendingAction.value = action
    isConfirming.value = true
    flowError.value = null
    try {
      const reply = await selectionApi.confirmSelectionPreview(current.preview_id, {
        client_action_id: action.actionId,
        preview_hash: current.preview_hash,
        row_keys: rowKeys,
        target,
      })
      receipt.value = reply
      preview.value = null
      clearPendingAction()
      pendingAction.value = null
      clearSelection()
      setActiveSpace(target.space_id)
      refreshStatuses()
      return reply
    } catch (error) {
      const status = error instanceof HttpError ? error.status : 0
      // 4xx（除超时/网络外的明确拒绝）不会因重试而成功，丢弃本地待核对记录。
      if (status >= 400 && status < 500) {
        clearPendingAction()
        pendingAction.value = null
      }
      throw error
    } finally {
      isConfirming.value = false
    }
  }

  async function retryPending(): Promise<SelectionReceipt> {
    const action = pendingAction.value
    if (!action) throw new Error('pending_missing')
    isConfirming.value = true
    flowError.value = null
    try {
      const reply = await selectionApi.confirmSelectionPreview(action.previewId, {
        client_action_id: action.actionId,
        preview_hash: action.previewHash,
        row_keys: action.rowKeys,
        target: action.target,
      })
      receipt.value = reply
      preview.value = null
      clearPendingAction()
      pendingAction.value = null
      clearSelection()
      setActiveSpace(action.target.space_id)
      refreshStatuses()
      return reply
    } catch (error) {
      // 预览已过期/不存在时重试不会再成功，交给用户重新发起。
      if (error instanceof HttpError && (error.status === 404 || error.status === 409)) {
        clearPendingAction()
        pendingAction.value = null
      }
      throw error
    } finally {
      isConfirming.value = false
    }
  }

  async function recoverPending() {
    const action = loadPendingAction()
    if (!action) return
    pendingAction.value = action
    isRecovering.value = true
    flowError.value = null
    try {
      const reply = await selectionApi.getSelectionReceipt(action.actionId)
      receipt.value = reply
      pendingAction.value = null
      clearPendingAction()
      setActiveSpace(action.target.space_id)
      refreshStatuses()
    } catch (error) {
      // 回执不存在时保留待核对记录，允许用同键幂等重试；其他错误同样保留等待人工处理。
      if (error instanceof HttpError && error.status === 404) {
        flowError.value = 'receipt_not_found'
      } else {
        flowError.value = 'recovery_failed'
      }
    } finally {
      isRecovering.value = false
    }
  }

  function dismissPending() {
    clearPendingAction()
    pendingAction.value = null
    flowError.value = null
  }

  function resetFlow() {
    preview.value = null
    receipt.value = null
    flowError.value = null
  }

  watch(options.scopeKey, () => {
    scopeGeneration += 1
    clearSelection()
    preview.value = null
    receipt.value = null
    flowError.value = null
    statusByItemId.value = {}
    statusCheckedAt.value = null
    statusGeneration += 1
    refreshStatuses()
  })

  watch(results, () => {
    pruneSelection()
    refreshStatuses()
  })

  watch(activeSpaceId, (value) => {
    if (value) localStorage.setItem('selectionActiveSpace', value)
  })

  onMounted(() => {
    loadTargets()
    recoverPending()
  })

  return {
    // 目标
    targetsState,
    targetsErrorCode,
    targetsEnabled,
    targetsUnavailable,
    spaces,
    deepLinkOrigin,
    activeSpaceId,
    activeSpace,
    defaultTarget,
    loadTargets,
    setActiveSpace,
    // 选择
    selectedIds,
    selectedSet,
    selectedCount,
    isSelectionFull,
    maxSelection: MAX_SELECTION,
    canSelect,
    isSelected,
    selectItem,
    selectOnly,
    removeItem,
    clearSelection,
    pruneSelection,
    // 业务状态
    statusByItemId,
    statusCheckedAt,
    refreshStatuses,
    businessState,
    deepLink,
    // 预览 / 确认
    preview,
    receipt,
    pendingAction,
    isPreviewing,
    isConfirming,
    isRecovering,
    flowError,
    createPreview,
    confirmPreview,
    retryPending,
    recoverPending,
    dismissPending,
    resetFlow,
  }
}

export type SelectionController = ReturnType<typeof useSelection>