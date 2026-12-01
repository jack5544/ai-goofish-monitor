import { computed, ref } from 'vue'
import type {
  LibraryConfig,
  LibraryItem,
  LibraryQuery,
} from '@/types/selectionLibrary.d.ts'
import * as libraryApi from '@/api/selectionLibrary'
import { HttpError } from '@/lib/http'

export interface LibraryError {
  status: number
  code: string | null
  message: string
}

export type DispositionFilter = '' | 'candidate' | 'tracking' | 'paused' | 'ignored'
export type LibrarySortBy = 'last_seen_at' | 'price_amount'
export type LibrarySortOrder = 'asc' | 'desc'

const PAGE_SIZE = 20

export function toLibraryError(cause: unknown): LibraryError {
  if (cause instanceof HttpError) {
    return { status: cause.status, code: cause.code ?? null, message: cause.message }
  }
  if (cause instanceof Error) {
    return { status: 0, code: null, message: cause.message }
  }
  return { status: 0, code: null, message: String(cause) }
}

/** 选品库只读状态：配置、分页列表与筛选。任何请求都不会触发采集。 */
export function useSelectionLibrary() {
  const config = ref<LibraryConfig | null>(null)
  const configError = ref<LibraryError | null>(null)
  const isConfigLoading = ref(false)

  const spaceId = ref('')
  const disposition = ref<DispositionFilter>('')
  const searchText = ref('')
  const appliedSearch = ref('')
  const sortBy = ref<LibrarySortBy>('last_seen_at')
  const sortOrder = ref<LibrarySortOrder>('desc')
  const limit = ref(PAGE_SIZE)
  const offset = ref(0)

  const items = ref<LibraryItem[]>([])
  const total = ref(0)
  const isLoading = ref(false)
  const listError = ref<LibraryError | null>(null)

  const spaces = computed(() => config.value?.spaces ?? [])
  const workspaceDeepLink = computed(() => config.value?.workspace_deep_link ?? null)
  const isDisabled = computed(() => configError.value?.code === 'library_disabled')
  const pageIndex = computed(() => Math.floor(offset.value / limit.value) + 1)
  const pageCount = computed(() => Math.max(1, Math.ceil(total.value / limit.value)))
  const canGoPrev = computed(() => offset.value > 0 && !isLoading.value)
  const canGoNext = computed(
    () => offset.value + limit.value < total.value && !isLoading.value
  )

  async function loadConfig(): Promise<boolean> {
    isConfigLoading.value = true
    configError.value = null
    try {
      const loaded = await libraryApi.getLibraryConfig()
      config.value = loaded
      const first = loaded.spaces[0]
      if (!spaceId.value && first) {
        spaceId.value = first.space_id
      }
      return true
    } catch (cause) {
      config.value = null
      configError.value = toLibraryError(cause)
      return false
    } finally {
      isConfigLoading.value = false
    }
  }

  function currentQuery(): LibraryQuery | null {
    if (!spaceId.value) return null
    return {
      space_id: spaceId.value,
      disposition: disposition.value || undefined,
      q: appliedSearch.value || undefined,
      sort_by: sortBy.value,
      sort_order: sortOrder.value,
      limit: limit.value,
      offset: offset.value,
    }
  }

  async function loadPage(): Promise<void> {
    const query = currentQuery()
    if (!query) {
      items.value = []
      total.value = 0
      return
    }
    isLoading.value = true
    listError.value = null
    try {
      const page = await libraryApi.getLibraryPage(query)
      items.value = page.items
      total.value = page.total
      limit.value = page.limit
      offset.value = page.offset
    } catch (cause) {
      items.value = []
      total.value = 0
      listError.value = toLibraryError(cause)
    } finally {
      isLoading.value = false
    }
  }

  async function initialize(): Promise<void> {
    const ready = await loadConfig()
    if (ready && spaces.value.length > 0) await loadPage()
  }

  async function selectSpace(value: string): Promise<void> {
    spaceId.value = value
    offset.value = 0
    await loadPage()
  }

  async function selectDisposition(value: DispositionFilter): Promise<void> {
    disposition.value = value
    offset.value = 0
    await loadPage()
  }

  async function applySearch(): Promise<void> {
    appliedSearch.value = searchText.value.trim()
    offset.value = 0
    await loadPage()
  }

  async function changeSort(nextBy: LibrarySortBy, nextOrder: LibrarySortOrder): Promise<void> {
    sortBy.value = nextBy
    sortOrder.value = nextOrder
    offset.value = 0
    await loadPage()
  }

  async function goPrev(): Promise<void> {
    if (!canGoPrev.value) return
    offset.value = Math.max(0, offset.value - limit.value)
    await loadPage()
  }

  async function goNext(): Promise<void> {
    if (!canGoNext.value) return
    offset.value += limit.value
    await loadPage()
  }

  return {
    config,
    configError,
    isConfigLoading,
    isDisabled,
    spaces,
    workspaceDeepLink,
    spaceId,
    disposition,
    searchText,
    appliedSearch,
    sortBy,
    sortOrder,
    items,
    total,
    limit,
    offset,
    isLoading,
    listError,
    pageIndex,
    pageCount,
    canGoPrev,
    canGoNext,
    initialize,
    loadConfig,
    loadPage,
    selectSpace,
    selectDisposition,
    applySearch,
    changeSort,
    goPrev,
    goNext,
  }
}