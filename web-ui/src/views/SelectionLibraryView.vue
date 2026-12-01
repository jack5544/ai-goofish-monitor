<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  AlertTriangle,
  ChevronLeft,
  ChevronRight,
  CircleSlash,
  ExternalLink,
  FileText,
  ImageOff,
  Loader2,
  RefreshCw,
  Search,
} from 'lucide-vue-next'
import { useSelectionLibrary, type LibraryError } from '@/composables/useSelectionLibrary'
import { getConditionReport, mediaAssetUrl } from '@/api/selectionLibrary'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { formatDateTime } from '@/i18n'
import type {
  ConditionReport,
  LibraryItem,
} from '@/types/selectionLibrary.d.ts'

const { t } = useI18n()

const {
  configError,
  isConfigLoading,
  isDisabled,
  spaces,
  workspaceDeepLink,
  spaceId,
  disposition,
  searchText,
  sortBy,
  sortOrder,
  items,
  total,
  offset,
  isLoading,
  listError,
  pageIndex,
  pageCount,
  canGoPrev,
  canGoNext,
  initialize,
  loadPage,
  selectSpace,
  selectDisposition,
  applySearch,
  changeSort,
  goPrev,
  goNext,
} = useSelectionLibrary()

const DISPOSITIONS = ['', 'candidate', 'tracking', 'paused', 'ignored'] as const

const selectedItem = ref<LibraryItem | null>(null)
const isDetailOpen = ref(false)
const report = ref<ConditionReport | null>(null)
const isReportLoading = ref(false)
const reportError = ref<LibraryError | null>(null)

const hasSpaces = computed(() => spaces.value.length > 0)
const rangeFrom = computed(() => (items.value.length === 0 ? 0 : offset.value + 1))
const rangeTo = computed(() => offset.value + items.value.length)

function errorMessage(error: LibraryError | null): string {
  if (!error) return ''
  if (error.code) {
    const key = `library.errors.${error.code}`
    const translated = t(key)
    if (translated !== key) return translated
  }
  return error.message || t('library.error.unknown')
}

function statusTone(status: string): string {
  switch (status) {
    case 'cached':
      return 'bg-emerald-100 text-emerald-700'
    case 'partial':
      return 'bg-amber-100 text-amber-700'
    case 'failed':
      return 'bg-rose-100 text-rose-700'
    case 'missing':
      return 'bg-slate-100 text-slate-600'
    default:
      return 'bg-slate-100 text-slate-500'
  }
}

function dispositionTone(value: string): string {
  switch (value) {
    case 'tracking':
      return 'bg-primary/10 text-primary'
    case 'candidate':
      return 'bg-sky-100 text-sky-700'
    case 'paused':
      return 'bg-amber-100 text-amber-700'
    case 'ignored':
      return 'bg-slate-100 text-slate-500'
    default:
      return 'bg-slate-100 text-slate-500'
  }
}

function dispositionLabel(value: string): string {
  const key = `library.disposition.${value}`
  const translated = t(key)
  return translated === key ? t('library.disposition.unknown') : translated
}

function mediaStatusLabel(value: string): string {
  const key = `library.status.${value}`
  const translated = t(key)
  return translated === key ? t('library.status.unknown') : translated
}

function cachedMedia(item: LibraryItem) {
  return item.media.filter((entry) => entry.asset_id !== null && entry.status === 'cached')
}

function handleSearchSubmit() {
  void applySearch()
}

function handleSortChange(value: string) {
  if (value === 'price_asc') void changeSort('price_amount', 'asc')
  else if (value === 'price_desc') void changeSort('price_amount', 'desc')
  else if (value === 'seen_asc') void changeSort('last_seen_at', 'asc')
  else void changeSort('last_seen_at', 'desc')
}

const sortValue = computed(() => `${sortBy.value === 'price_amount' ? 'price' : 'seen'}_${sortOrder.value}`)

async function openDetail(item: LibraryItem) {
  selectedItem.value = item
  report.value = null
  reportError.value = null
  isDetailOpen.value = true
  isReportLoading.value = true
  try {
    report.value = await getConditionReport(spaceId.value, item.product_id)
  } catch (cause) {
    const error = cause as { status?: number; code?: string; message?: string }
    reportError.value = {
      status: typeof error.status === 'number' ? error.status : 0,
      code: error.code ?? null,
      message: error.message ?? String(cause),
    }
  } finally {
    isReportLoading.value = false
  }
}

function closeDetail() {
  isDetailOpen.value = false
  selectedItem.value = null
  report.value = null
  reportError.value = null
}

const reportEntries = computed<[string, string][]>(() => {
  const value = report.value?.report
  if (!value) return []
  return Object.entries(value).map(([key, entry]) => [
    key,
    typeof entry === 'string' ? entry : JSON.stringify(entry),
  ])
})

onMounted(() => {
  void initialize()
})
</script>

<template>
  <div class="space-y-6">
    <header class="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
      <div>
        <h1 class="text-2xl font-bold text-gray-800">{{ t('library.title') }}</h1>
        <p class="mt-1 text-sm text-slate-500">{{ t('library.subtitle') }}</p>
      </div>
      <a
        v-if="workspaceDeepLink"
        :href="workspaceDeepLink"
        target="_blank"
        rel="noopener noreferrer"
        class="inline-flex items-center gap-1 text-sm font-semibold text-primary"
      >
        {{ t('library.openWorkspace') }} <ExternalLink class="h-3.5 w-3.5" />
      </a>
    </header>

    <!-- 未启用：如实说明入口关闭，不伪装成空库。 -->
    <div
      v-if="isDisabled"
      class="app-surface flex items-start gap-3 p-5"
      role="status"
    >
      <CircleSlash class="mt-0.5 h-5 w-5 shrink-0 text-slate-400" />
      <div>
        <p class="font-semibold text-slate-700">{{ t('library.disabled.title') }}</p>
        <p class="mt-1 text-sm leading-6 text-slate-500">{{ t('library.disabled.description') }}</p>
      </div>
    </div>

    <div v-else-if="configError" class="app-alert-error" role="alert">
      <strong class="font-bold">{{ t('library.loadFailed') }}</strong>
      <span class="block sm:inline">{{ errorMessage(configError) }}</span>
      <div class="mt-2">
        <Button size="sm" variant="outline" @click="initialize">
          {{ t('library.retry') }}
        </Button>
      </div>
    </div>

    <div v-else-if="isConfigLoading && !hasSpaces" class="app-surface p-8 text-center text-sm text-slate-500">
      <Loader2 class="mx-auto mb-2 h-5 w-5 animate-spin" />
      {{ t('common.loading') }}
    </div>

    <template v-else>
      <!-- 筛选栏 -->
      <section class="app-surface space-y-3 p-4">
        <div class="flex flex-col gap-3 lg:flex-row lg:items-end">
          <div v-if="spaces.length > 1" class="space-y-1.5 lg:w-48">
            <label class="text-xs font-semibold text-slate-500">{{ t('library.filters.space') }}</label>
            <Select
              :model-value="spaceId || undefined"
              @update:model-value="(value) => selectSpace(String(value))"
            >
              <SelectTrigger class="w-full">
                <SelectValue :placeholder="t('library.filters.space')" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem v-for="space in spaces" :key="space.space_id" :value="space.space_id">
                  {{ space.name || space.space_id }}
                </SelectItem>
              </SelectContent>
            </Select>
          </div>

          <form class="flex flex-1 items-end gap-2" @submit.prevent="handleSearchSubmit">
            <div class="flex-1 space-y-1.5">
              <label class="text-xs font-semibold text-slate-500" for="library-search">
                {{ t('library.filters.search') }}
              </label>
              <div class="relative">
                <Search class="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
                <input
                  id="library-search"
                  v-model="searchText"
                  type="search"
                  class="h-10 w-full rounded-md border border-slate-200 bg-white pl-9 pr-3 text-sm outline-none focus:border-primary"
                  :placeholder="t('library.filters.searchPlaceholder')"
                />
              </div>
            </div>
            <Button type="submit" variant="outline" class="h-10">{{ t('library.filters.search') }}</Button>
          </form>

          <div class="space-y-1.5 lg:w-44">
            <label class="text-xs font-semibold text-slate-500">{{ t('library.filters.sortBy') }}</label>
            <Select :model-value="sortValue" @update:model-value="(value) => handleSortChange(String(value))">
              <SelectTrigger class="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="seen_desc">{{ t('library.filters.sortLastSeen') }} · {{ t('library.filters.desc') }}</SelectItem>
                <SelectItem value="seen_asc">{{ t('library.filters.sortLastSeen') }} · {{ t('library.filters.asc') }}</SelectItem>
                <SelectItem value="price_asc">{{ t('library.filters.sortPrice') }} · {{ t('library.filters.asc') }}</SelectItem>
                <SelectItem value="price_desc">{{ t('library.filters.sortPrice') }} · {{ t('library.filters.desc') }}</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <Button
            variant="outline"
            class="h-10"
            :disabled="isLoading || !spaceId"
            @click="loadPage"
          >
            <RefreshCw class="mr-2 h-4 w-4" :class="isLoading ? 'animate-spin' : ''" />
            {{ t('library.filters.refresh') }}
          </Button>
        </div>

        <div class="flex flex-wrap gap-2">
          <button
            v-for="value in DISPOSITIONS"
            :key="value || 'all'"
            type="button"
            class="rounded-full px-3 py-1 text-xs font-semibold transition-colors"
            :class="
              disposition === value
                ? 'bg-primary text-white'
                : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
            "
            :disabled="isLoading"
            @click="selectDisposition(value)"
          >
            {{ value === '' ? t('library.filters.all') : dispositionLabel(value) }}
          </button>
        </div>
      </section>

      <div v-if="listError" class="app-alert-error" role="alert">
        <strong class="font-bold">{{ t('library.error.title') }}</strong>
        <span class="block sm:inline">{{ errorMessage(listError) }}</span>
      </div>

      <div v-else-if="!hasSpaces" class="app-surface p-8 text-center text-sm text-slate-500">
        {{ t('library.noSpaces') }}
      </div>

      <div v-else-if="isLoading && items.length === 0" class="app-surface p-10 text-center text-sm text-slate-500">
        <Loader2 class="mx-auto mb-2 h-5 w-5 animate-spin" />
        {{ t('common.loading') }}
      </div>

      <div
        v-else-if="items.length === 0"
        class="app-surface p-10 text-center"
      >
        <ImageOff class="mx-auto mb-3 h-8 w-8 text-slate-300" />
        <p class="font-semibold text-slate-700">{{ t('library.empty.title') }}</p>
        <p class="mt-1 text-sm text-slate-500">{{ t('library.empty.description') }}</p>
      </div>

      <div v-else class="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
        <button
          v-for="item in items"
          :key="item.product_id"
          type="button"
          class="app-surface group flex flex-col overflow-hidden text-left transition-shadow hover:shadow-md focus:outline-none focus:ring-2 focus:ring-primary/40"
          @click="openDetail(item)"
        >
          <div class="aspect-[4/3] w-full overflow-hidden bg-slate-100">
            <img
              v-if="item.cover_asset_id"
              :src="mediaAssetUrl(item.cover_asset_id)"
              :alt="item.title"
              class="h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.02]"
              loading="lazy"
            />
            <div v-else class="flex h-full w-full flex-col items-center justify-center gap-1 text-slate-400">
              <ImageOff class="h-6 w-6" />
              <span class="text-xs">{{ t('library.item.noCover') }}</span>
            </div>
          </div>
          <div class="flex flex-1 flex-col gap-2 p-4">
            <div class="flex items-start justify-between gap-2">
              <h2 class="line-clamp-2 text-sm font-semibold text-slate-800">
                {{ item.title || t('library.item.noTitle') }}
              </h2>
              <span
                class="shrink-0 rounded-full px-2 py-0.5 text-[11px] font-bold"
                :class="dispositionTone(item.disposition)"
              >
                {{ dispositionLabel(item.disposition) }}
              </span>
            </div>
            <div class="flex items-baseline gap-2">
              <span class="text-lg font-bold text-rose-600">
                {{ item.price_raw || (item.price_amount ? `¥${item.price_amount}` : t('common.unknown')) }}
              </span>
              <span class="text-[11px] text-slate-400">{{ item.currency }}</span>
            </div>
            <div class="mt-auto flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
              <span class="rounded-full px-2 py-0.5" :class="statusTone(item.media_status)">
                {{ mediaStatusLabel(item.media_status) }}
              </span>
              <span>{{ t('library.item.media', { cached: item.media_cached_count, total: item.media_total_count }) }}</span>
              <span>{{ t('library.item.observations', { count: item.observation_count }) }}</span>
            </div>
            <div class="text-[11px] text-slate-400">
              {{ item.last_seen_at ? t('library.item.lastSeen', { time: formatDateTime(item.last_seen_at) }) : '' }}
            </div>
          </div>
        </button>
      </div>

      <div v-if="items.length > 0" class="flex flex-col items-center justify-between gap-2 sm:flex-row">
        <span class="text-xs text-slate-500">
          {{ t('library.paging.summary', { total, from: rangeFrom, to: rangeTo, page: pageIndex, pages: pageCount }) }}
        </span>
        <div class="flex gap-2">
          <Button size="sm" variant="outline" :disabled="!canGoPrev" @click="goPrev">
            <ChevronLeft class="mr-1 h-4 w-4" /> {{ t('library.paging.prev') }}
          </Button>
          <Button size="sm" variant="outline" :disabled="!canGoNext" @click="goNext">
            {{ t('library.paging.next') }} <ChevronRight class="ml-1 h-4 w-4" />
          </Button>
        </div>
      </div>
    </template>

    <!-- 详情：媒体、成色报告与深链 -->
    <Dialog :open="isDetailOpen" @update:open="(value) => { if (!value) closeDetail() }">
      <DialogContent class="max-h-[86vh] overflow-y-auto sm:max-w-[720px]">
        <DialogHeader>
          <DialogTitle>{{ selectedItem?.title || t('library.item.noTitle') }}</DialogTitle>
          <DialogDescription>{{ t('library.detail.description') }}</DialogDescription>
        </DialogHeader>

        <template v-if="selectedItem">
          <div class="grid gap-4 sm:grid-cols-2">
            <div class="space-y-1 text-sm">
              <p class="text-xs font-semibold text-slate-400">{{ t('library.detail.price') }}</p>
              <p class="text-lg font-bold text-rose-600">
                {{ selectedItem.price_raw || (selectedItem.price_amount ? `¥${selectedItem.price_amount}` : t('common.unknown')) }}
              </p>
            </div>
            <div class="space-y-1 text-sm">
              <p class="text-xs font-semibold text-slate-400">{{ t('library.detail.disposition') }}</p>
              <span class="inline-flex rounded-full px-2 py-0.5 text-xs font-bold" :class="dispositionTone(selectedItem.disposition)">
                {{ dispositionLabel(selectedItem.disposition) }}
              </span>
            </div>
            <div class="space-y-1 text-sm">
              <p class="text-xs font-semibold text-slate-400">{{ t('library.detail.productId') }}</p>
              <p class="font-mono text-xs text-slate-700">{{ selectedItem.product_id }}</p>
            </div>
            <div class="space-y-1 text-sm">
              <p class="text-xs font-semibold text-slate-400">{{ t('library.detail.sourceId') }}</p>
              <p class="font-mono text-xs text-slate-700">{{ selectedItem.source_item_id || '—' }}</p>
            </div>
            <div class="space-y-1 text-sm">
              <p class="text-xs font-semibold text-slate-400">{{ t('library.detail.observationCount') }}</p>
              <p class="text-slate-700">{{ selectedItem.observation_count }}</p>
            </div>
            <div class="space-y-1 text-sm">
              <p class="text-xs font-semibold text-slate-400">{{ t('library.detail.lastSeen') }}</p>
              <p class="text-slate-700">{{ selectedItem.last_seen_at ? formatDateTime(selectedItem.last_seen_at) : '—' }}</p>
            </div>
          </div>

          <div class="flex flex-wrap gap-3">
            <a
              v-if="selectedItem.link"
              :href="selectedItem.link"
              target="_blank"
              rel="noopener noreferrer"
              class="inline-flex items-center gap-1 text-xs font-semibold text-primary"
            >
              {{ t('library.item.openSource') }} <ExternalLink class="h-3 w-3" />
            </a>
            <a
              v-if="selectedItem.deep_link"
              :href="selectedItem.deep_link"
              target="_blank"
              rel="noopener noreferrer"
              class="inline-flex items-center gap-1 text-xs font-semibold text-primary"
            >
              {{ t('library.detail.openSelfBuilt') }} <ExternalLink class="h-3 w-3" />
            </a>
          </div>

          <!-- 媒体 -->
          <section class="space-y-2">
            <h3 class="text-sm font-semibold text-slate-700">{{ t('library.detail.mediaTitle') }}</h3>
            <div v-if="cachedMedia(selectedItem).length > 0" class="grid grid-cols-3 gap-2 sm:grid-cols-4">
              <a
                v-for="entry in cachedMedia(selectedItem)"
                :key="entry.position"
                :href="mediaAssetUrl(entry.asset_id as number)"
                target="_blank"
                rel="noopener noreferrer"
                class="aspect-square overflow-hidden rounded-lg border border-slate-100 bg-slate-50"
              >
                <img
                  :src="mediaAssetUrl(entry.asset_id as number)"
                  :alt="`${selectedItem.title} #${entry.position + 1}`"
                  class="h-full w-full object-cover"
                  loading="lazy"
                />
              </a>
            </div>
            <p v-else class="text-xs text-slate-400">{{ t('library.detail.noMedia') }}</p>
          </section>

          <!-- 成色报告 -->
          <section class="space-y-2 rounded-xl border border-slate-100 bg-slate-50/60 p-4">
            <div class="flex items-center gap-2">
              <FileText class="h-4 w-4 text-slate-400" />
              <h3 class="text-sm font-semibold text-slate-700">{{ t('library.detail.reportTitle') }}</h3>
            </div>

            <div v-if="isReportLoading" class="flex items-center gap-2 text-xs text-slate-500">
              <Loader2 class="h-4 w-4 animate-spin" />
              {{ t('library.detail.reportLoading') }}
            </div>

            <div v-else-if="reportError" class="flex items-start gap-2 text-xs text-rose-600">
              <AlertTriangle class="mt-0.5 h-4 w-4 shrink-0" />
              <span>
                {{ t('library.detail.reportFailed') }}：{{ errorMessage(reportError) }}
              </span>
            </div>

            <template v-else-if="report">
              <div v-if="report.status === 'not_generated'" class="space-y-1">
                <p class="text-sm font-medium text-slate-600">{{ t('library.detail.reportNotGenerated') }}</p>
                <p class="text-xs leading-5 text-slate-500">{{ t('library.detail.reportNotGeneratedHint') }}</p>
              </div>
              <template v-else>
                <p v-if="report.generated_at" class="text-xs text-slate-500">
                  {{ t('library.detail.reportGeneratedAt', { time: formatDateTime(report.generated_at) }) }}
                </p>
                <dl v-if="reportEntries.length > 0" class="grid gap-1 text-xs text-slate-700">
                  <div v-for="[key, value] in reportEntries" :key="key" class="flex gap-2">
                    <dt class="shrink-0 font-semibold">{{ key }}</dt>
                    <dd class="min-w-0 break-words">{{ value }}</dd>
                  </div>
                </dl>
                <div v-if="report.evidence.length > 0" class="space-y-2">
                  <p class="text-xs font-semibold text-slate-500">{{ t('library.detail.evidenceTitle') }}</p>
                  <div class="grid grid-cols-3 gap-2 sm:grid-cols-4">
                    <a
                      v-for="entry in report.evidence"
                      :key="entry.position"
                      :href="mediaAssetUrl(entry.asset_id)"
                      target="_blank"
                      rel="noopener noreferrer"
                      class="aspect-square overflow-hidden rounded-lg border border-slate-100 bg-white"
                    >
                      <img
                        :src="mediaAssetUrl(entry.asset_id)"
                        :alt="`evidence ${entry.position + 1}`"
                        class="h-full w-full object-cover"
                        loading="lazy"
                      />
                    </a>
                  </div>
                </div>
                <p v-else class="text-xs text-slate-400">{{ t('library.detail.noEvidence') }}</p>
              </template>
            </template>
          </section>
        </template>
      </DialogContent>
    </Dialog>
  </div>
</template>