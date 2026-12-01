<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useResults } from '@/composables/useResults'
import { useSelection } from '@/composables/useSelection'
import { useWatchTargets } from '@/composables/useWatchTargets'
import ResultsFilterBar from '@/components/results/ResultsFilterBar.vue'
import ResultsGrid from '@/components/results/ResultsGrid.vue'
import ResultsInsightsPanel from '@/components/results/ResultsInsightsPanel.vue'
import SelectionImportDialog from '@/components/results/SelectionImportDialog.vue'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { toast } from '@/components/ui/toast'
import { HttpError } from '@/lib/http'
import { formatDateTime } from '@/i18n'
import type { ResultItem } from '@/types/result.d.ts'
import type {
  SelectionBusinessState,
  SelectionPreviewPayload,
  SelectionTarget,
} from '@/types/selection.d.ts'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'

const { t } = useI18n()

const {
  files,
  selectedFile,
  results,
  insights,
  page,
  limit,
  filters,
  isLoading,
  error,
  refreshResults,
  exportSelectedResults,
  deleteSelectedFile,
  toggleItemBlock,
  blacklistKeywords,
  isSavingBlacklist,
  saveBlacklistRules,
  fileOptions,
  isFileOptionsReady,
} = useResults()

// 选择范围 = 结果文件 + 筛选 + 排序 + 分页；任一变化都会清空选择。
const selectionScopeKey = computed(() =>
  [
    selectedFile.value || '',
    filters.ai_recommended_only,
    filters.keyword_recommended_only,
    filters.exact_title_only,
    filters.include_hidden,
    filters.sort_by,
    filters.sort_order,
    page.value,
  ].join('|')
)

const selectionQuery = computed<SelectionPreviewPayload['query']>(() => ({
  // 兼容旧版持久化的 recommended_only，保证预览重查与页面展示一致。
  ai_recommended_only:
    filters.ai_recommended_only ||
    (filters.recommended_only && !filters.keyword_recommended_only),
  keyword_recommended_only: filters.keyword_recommended_only,
  exact_title_only: filters.exact_title_only,
  sort_by: filters.sort_by,
  sort_order: filters.sort_order,
  page: page.value,
  limit: limit.value,
}))

const {
  targetsEnabled,
  spaces,
  deepLinkOrigin,
  defaultTarget,
  selectedSet,
  selectedCount,
  maxSelection,
  preview,
  receipt,
  pendingAction,
  isPreviewing,
  isConfirming,
  isRecovering,
  flowError,
  businessState,
  selectItem,
  selectOnly,
  clearSelection,
  createPreview,
  confirmPreview,
  retryPending,
  dismissPending,
  resetFlow,
} = useSelection(results, {
  resultSet: selectedFile,
  query: selectionQuery,
  scopeKey: selectionScopeKey,
})

const isSelectionDialogOpen = ref(false)
const queuedTrackItem = ref<ResultItem | null>(null)

const {
  statusByItemId: watchTargets,
  pendingIds: watchPendingIds,
  errorsByItemId: watchErrors,
  add: addWatchTarget,
  setStatus: setWatchTargetStatus,
} = useWatchTargets(results, selectedFile)

const businessStates = computed<Record<string, SelectionBusinessState | undefined>>(() => {
  const map: Record<string, SelectionBusinessState | undefined> = {}
  for (const item of results.value) {
    const itemId = item.商品信息?.商品ID
    if (!itemId) continue
    const state = businessState(itemId)
    if (state) map[itemId] = state
  }
  return map
})

const dialogErrorMessage = computed(() => {
  const value = flowError.value
  if (!value) return null
  if (value === 'receipt_not_found' || value === 'recovery_failed') {
    return t(`selection.errors.${value}`)
  }
  return value
})

function errorText(cause: unknown): string {
  const translateCode = (code: string) => {
    const key = `selection.errors.${code}`
    const translated = t(key)
    return translated === key ? null : translated
  }
  if (cause instanceof HttpError) {
    return (cause.code && translateCode(cause.code)) || cause.message
  }
  if (cause instanceof Error) {
    return translateCode(cause.message) || cause.message
  }
  return String(cause)
}

function handleSelect(item: ResultItem) {
  const outcome = selectItem(item)
  if (outcome === 'limit') {
    toast({
      title: t('selection.toast.limit', { max: maxSelection }),
      variant: 'destructive',
    })
  } else if (outcome === 'unavailable') {
    toast({ title: t('selection.toast.unavailable'), variant: 'destructive' })
  }
}

function handleQuickImport(item: ResultItem) {
  if (!selectOnly(item)) {
    toast({ title: t('selection.toast.unavailable'), variant: 'destructive' })
    return
  }
  isSelectionDialogOpen.value = true
}

function openSelectionDialog() {
  if (selectedCount.value === 0) return
  isSelectionDialogOpen.value = true
}

function handleFlowError(cause: unknown) {
  if (cause instanceof HttpError && cause.status === 409) {
    // 服务端判定选择已过期：清空旧指纹并刷新当前页。
    clearSelection()
    void refreshResults()
  }
  flowError.value = errorText(cause)
}

async function handlePreview(target: SelectionTarget) {
  try {
    await createPreview(target)
  } catch (cause) {
    handleFlowError(cause)
  }
}

async function handleConfirm() {
  const target = preview.value?.target
  if (!target) return
  try {
    const receiptValue = await confirmPreview(target)
    toast({ title: t('selection.toast.confirmed') })
    const queued = queuedTrackItem.value
    if (queued) {
      const itemId = queued.商品信息?.商品ID
      const imported = receiptValue.items.some((item) => item.source_item_id === itemId && item.product_id)
      if (imported) await finishAddWatchTarget(queued)
      queuedTrackItem.value = null
    }
  } catch (cause) {
    handleFlowError(cause)
  }
}

async function handleRetryPending() {
  try {
    await retryPending()
    toast({ title: t('selection.toast.confirmed') })
  } catch (cause) {
    handleFlowError(cause)
  }
}

watch(isSelectionDialogOpen, (open) => {
  if (!open) {
    resetFlow()
    queuedTrackItem.value = null
  }
})

// 刷新后按同键核对成功时，直接展示权威回执，避免用户误以为需要重投。
watch(receipt, (value) => {
  if (value) isSelectionDialogOpen.value = true
})

const isDeleteDialogOpen = ref(false)
const isBlacklistDialogOpen = ref(false)
const isPauseWatchDialogOpen = ref(false)
const watchItemToPause = ref<ResultItem | null>(null)
const blacklistDraft = ref('')

const selectedTaskLabel = computed(() => {
  if (!selectedFile.value || fileOptions.value.length === 0) return null
  const match = fileOptions.value.find((option) => option.value === selectedFile.value)
  if (!match) return null
  return match.taskName || null
})

const deleteConfirmText = computed(() => {
  return selectedTaskLabel.value
    ? t('results.filters.deleteDialogWithTask', { task: selectedTaskLabel.value })
    : t('results.filters.deleteDialogFallback')
})

function openDeleteDialog() {
  if (!selectedFile.value) {
    toast({
      title: t('results.filters.noResultToDelete'),
      variant: 'destructive',
    })
    return
  }
  isDeleteDialogOpen.value = true
}

function openBlacklistDialog() {
  if (!selectedFile.value) {
    toast({
      title: t('results.filters.noResultSelected'),
      variant: 'destructive',
    })
    return
  }
  blacklistDraft.value = blacklistKeywords.value.join('\n')
  isBlacklistDialogOpen.value = true
}

function handleExportResults() {
  if (!selectedFile.value) {
    toast({
      title: t('results.filters.noResultToExport'),
      variant: 'destructive',
    })
    return
  }
  exportSelectedResults()
}

async function handleDeleteResults() {
  if (!selectedFile.value) return
  try {
    await deleteSelectedFile(selectedFile.value)
    toast({ title: t('results.filters.resultDeleted') })
  } catch (e) {
    toast({
      title: t('results.filters.deleteFailed'),
      description: (e as Error).message,
      variant: 'destructive',
    })
  } finally {
    isDeleteDialogOpen.value = false
  }
}

function parseBlacklistKeywords(input: string) {
  return input
    .split(/[\n,，]+/)
    .map((item) => item.trim())
    .filter(Boolean)
}

async function handleSaveBlacklistRules() {
  try {
    await saveBlacklistRules(parseBlacklistKeywords(blacklistDraft.value))
    toast({ title: t('results.filters.blacklistSaved') })
    isBlacklistDialogOpen.value = false
  } catch (e) {
    toast({
      title: t('results.filters.blacklistSaveFailed'),
      description: (e as Error).message,
      variant: 'destructive',
    })
  }
}

async function finishAddWatchTarget(item: ResultItem) {
  try {
    const response = await addWatchTarget(item)
    if (response) {
      toast({
        title: response.created
          ? t('watchTargets.toast.added')
          : t('watchTargets.toast.alreadyTracking'),
      })
    }
  } catch (cause) {
    toast({
      title: t('watchTargets.toast.addFailed'),
      description: errorText(cause),
      variant: 'destructive',
    })
  }
}

async function handleTrack(item: ResultItem) {
  const itemId = item.商品信息?.商品ID
  const businessState = itemId ? businessStates.value[itemId] : null
  if (!businessState || businessState === 'none' || businessState === 'unknown') {
    queuedTrackItem.value = item
    handleQuickImport(item)
    return
  }
  await finishAddWatchTarget(item)
}

function openPauseWatchDialog(item: ResultItem) {
  watchItemToPause.value = item
  isPauseWatchDialogOpen.value = true
}

async function confirmPauseWatchTarget() {
  const item = watchItemToPause.value
  if (!item) return
  try {
    await setWatchTargetStatus(item, 'paused')
    toast({ title: t('watchTargets.toast.paused') })
    isPauseWatchDialogOpen.value = false
    watchItemToPause.value = null
  } catch (cause) {
    toast({
      title: t('watchTargets.toast.updateFailed'),
      description: errorText(cause),
      variant: 'destructive',
    })
  }
}

async function resumeWatchTarget(item: ResultItem) {
  try {
    await setWatchTargetStatus(item, 'tracking')
    toast({ title: t('watchTargets.toast.resumed') })
  } catch (cause) {
    toast({
      title: t('watchTargets.toast.updateFailed'),
      description: errorText(cause),
      variant: 'destructive',
    })
  }
}
</script>

<template>
  <div>
    <h1 class="text-2xl font-bold text-gray-800 mb-6">
      {{ t('results.title') }}
    </h1>

    <div v-if="error" class="app-alert-error mb-4" role="alert">
      <strong class="font-bold">{{ t('common.error') }}</strong>
      <span class="block sm:inline">{{ error.message }}</span>
    </div>

    <ResultsFilterBar
      :files="files"
      :file-options="fileOptions"
      :is-ready="isFileOptionsReady"
      v-model:selectedFile="selectedFile"
      v-model:aiRecommendedOnly="filters.ai_recommended_only"
      v-model:keywordRecommendedOnly="filters.keyword_recommended_only"
      v-model:exactTitleOnly="filters.exact_title_only"
      v-model:includeHidden="filters.include_hidden"
      v-model:sortBy="filters.sort_by"
      v-model:sortOrder="filters.sort_order"
      :is-loading="isLoading"
      @refresh="refreshResults"
      @manage-blacklist="openBlacklistDialog"
      @export="handleExportResults"
      @delete="openDeleteDialog"
    />

    <ResultsInsightsPanel :insights="insights" :selected-task-label="selectedTaskLabel" />

    <div
      v-if="pendingAction"
      class="mb-4 flex flex-col gap-2 rounded-xl border border-amber-200 bg-amber-50/70 p-3 text-sm text-amber-800 sm:flex-row sm:items-center sm:justify-between"
      role="status"
    >
      <span>{{ t('selection.toolbar.pending', { time: formatDateTime(pendingAction.createdAt) }) }}</span>
      <Button size="sm" variant="outline" @click="isSelectionDialogOpen = true">
        {{ t('selection.toolbar.checkPending') }}
      </Button>
    </div>

    <div
      v-if="targetsEnabled && results.length > 0"
      class="app-surface mb-4 flex flex-col gap-3 p-3 sm:flex-row sm:items-center sm:justify-between"
    >
      <div class="flex flex-wrap items-center gap-3 text-sm text-slate-600">
        <span class="font-medium">{{ t('selection.toolbar.selected', { count: selectedCount, max: maxSelection }) }}</span>
        <span v-if="selectedCount >= maxSelection" class="text-xs text-amber-600">
          {{ t('selection.toolbar.limitHint', { max: maxSelection }) }}
        </span>
      </div>
      <div class="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" :disabled="selectedCount === 0" @click="clearSelection">
          {{ t('selection.toolbar.clear') }}
        </Button>
        <Button size="sm" :disabled="selectedCount === 0 || !selectedFile" @click="openSelectionDialog">
          {{ t('selection.toolbar.import', { count: selectedCount }) }}
        </Button>
      </div>
    </div>

    <ResultsGrid
      :results="results"
      :is-loading="isLoading"
      :selectable="targetsEnabled"
      :selected-ids="selectedSet"
      :business-states="businessStates"
      :watch-targets="watchTargets"
      :watch-pending-ids="watchPendingIds"
      :watch-errors="watchErrors"
      :watch-enabled="targetsEnabled"
      @toggle-block="toggleItemBlock"
      @select="handleSelect"
      @quick-import="handleQuickImport"
      @track="handleTrack"
      @pause-track="openPauseWatchDialog"
      @resume-track="resumeWatchTarget"
    />

    <SelectionImportDialog
      v-model:open="isSelectionDialogOpen"
      :spaces="spaces"
      :selected-count="selectedCount"
      :preview="preview"
      :receipt="receipt"
      :pending-action="pendingAction"
      :is-previewing="isPreviewing"
      :is-confirming="isConfirming"
      :is-recovering="isRecovering"
      :error-message="dialogErrorMessage"
      :deep-link-origin="deepLinkOrigin"
      :default-target="defaultTarget"
      @preview="handlePreview"
      @confirm="handleConfirm"
      @retry="handleRetryPending"
      @dismiss-pending="dismissPending"
      @reset="resetFlow"
    />

    <Dialog v-model:open="isDeleteDialogOpen">
      <DialogContent class="sm:max-w-[420px]">
        <DialogHeader>
          <DialogTitle>{{ t('results.filters.deleteDialogTitle') }}</DialogTitle>
          <DialogDescription>
            {{ deleteConfirmText }}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" @click="isDeleteDialogOpen = false">{{ t('common.cancel') }}</Button>
          <Button variant="destructive" :disabled="isLoading" @click="handleDeleteResults">
            {{ t('results.filters.confirmDelete') }}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>

    <Dialog v-model:open="isPauseWatchDialogOpen">
      <DialogContent class="sm:max-w-[440px]">
        <DialogHeader>
          <DialogTitle>{{ t('watchTargets.pauseDialog.title') }}</DialogTitle>
          <DialogDescription>
            {{ t('watchTargets.pauseDialog.description', { title: watchItemToPause?.商品信息?.商品标题 || t('common.unknown') }) }}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" @click="isPauseWatchDialogOpen = false">
            {{ t('common.cancel') }}
          </Button>
          <Button
            variant="secondary"
            :disabled="Boolean(watchItemToPause && watchPendingIds.has(watchItemToPause.商品信息.商品ID))"
            @click="confirmPauseWatchTarget"
          >
            {{ t('watchTargets.pauseDialog.confirm') }}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>

    <Dialog v-model:open="isBlacklistDialogOpen">
      <DialogContent class="sm:max-w-[520px]">
        <DialogHeader>
          <DialogTitle>{{ t('results.filters.blacklistDialogTitle') }}</DialogTitle>
          <DialogDescription>
            {{ t('results.filters.blacklistDialogDescription') }}
          </DialogDescription>
        </DialogHeader>
        <div class="space-y-2">
          <label class="text-sm font-medium text-slate-700">
            {{ t('results.filters.blacklistRulesLabel') }}
          </label>
          <Textarea
            v-model="blacklistDraft"
            class="min-h-[180px]"
            :placeholder="t('results.filters.blacklistRulesPlaceholder')"
          />
          <p class="text-xs leading-5 text-slate-500">
            {{ t('results.filters.blacklistRulesHint') }}
          </p>
        </div>
        <DialogFooter>
          <Button variant="outline" @click="isBlacklistDialogOpen = false">{{ t('common.cancel') }}</Button>
          <Button :disabled="isSavingBlacklist" @click="handleSaveBlacklistRules">
            {{ t('results.filters.confirmBlacklistSave') }}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </div>
</template>
