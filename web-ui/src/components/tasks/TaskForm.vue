<script setup lang="ts">
import { ref, watch, computed, onBeforeUnmount } from 'vue'
import { uploadVisualReference, visualReferenceUrl } from '@/api/tasks'
import { Button } from '@/components/ui/button'
import { useI18n } from 'vue-i18n'
import { useAuth } from '@/composables/useAuth'
import type { Task, TaskGenerateRequest } from '@/types/task.d.ts'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { Textarea } from '@/components/ui/textarea'
import { toast } from '@/components/ui/toast'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import TaskRegionSelector from '@/components/tasks/TaskRegionSelector.vue'

type FormMode = 'create' | 'edit'
type EmittedData = TaskGenerateRequest | Partial<Task>
const AUTO_ACCOUNT_VALUE = '__auto__'
const EMPTY_CRON_VALUE = '__manual__'

const props = defineProps<{
  mode: FormMode
  initialData?: Task | null
  accountOptions?: { name: string; path: string }[]
  defaultAccount?: string
  defaultValues?: Partial<TaskGenerateRequest & Partial<Task>>
}>()

const emit = defineEmits<{
  (e: 'submit', data: EmittedData): void
  (e: 'uploading', value: boolean): void
}>()
const { t } = useI18n()
const { isAdmin } = useAuth()

const form = ref<any>({})
const accountStrategy = ref<'auto' | 'fixed' | 'rotate'>('auto')
const selectedAccountStateFile = ref(AUTO_ACCOUNT_VALUE)
const keywordRulesInput = ref('')
const cronMode = ref<'preset' | 'custom'>('preset')
const referenceError = ref('')
const uploading = ref(false)
const draggingReferences = ref(false)
const brokenPreviews = ref(new Set<string>())
let activeUpload: AbortController | undefined
const referenceIds = computed<string[]>(() => form.value.visual_reference_images ?? [])
const isAiMode = computed(() => form.value.decision_mode === 'ai')
const useReferenceImages = computed({
  get: () => Boolean(isAiMode.value ? form.value.ai_reference_enabled : form.value.visual_filter_enabled),
  set: (enabled: boolean) => {
    if (isAiMode.value) form.value.ai_reference_enabled = enabled
    else form.value.visual_filter_enabled = enabled
  },
})
const referenceLimit = 5
const referenceTypes = ['image/jpeg', 'image/png', 'image/webp']
const referenceUploadDisabled = computed(() => uploading.value || referenceIds.value.length >= referenceLimit)

function cancelUpload() {
  activeUpload?.abort()
  activeUpload = undefined
  uploading.value = false
  emit('uploading', false)
}

onBeforeUnmount(cancelUpload)

function selectReferences(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = ''
  void addReferences(files)
}

function dragReferences(event: DragEvent) {
  if (!event.dataTransfer?.types.includes('Files')) return
  event.preventDefault()
  event.dataTransfer.dropEffect = referenceUploadDisabled.value ? 'none' : 'copy'
  draggingReferences.value = !referenceUploadDisabled.value
}

function leaveReferenceZone(event: DragEvent) {
  const zone = event.currentTarget as HTMLElement
  if (event.relatedTarget instanceof Node && zone.contains(event.relatedTarget)) return
  draggingReferences.value = false
}

function dropReferences(event: DragEvent) {
  draggingReferences.value = false
  void addReferences(Array.from(event.dataTransfer?.files ?? []))
}

async function addReferences(files: File[]) {
  if (!files.length || uploading.value) return
  referenceError.value = ''
  if (referenceIds.value.length + files.length > referenceLimit) {
    referenceError.value = 'tooManyFiles'
    return
  }
  const controller = new AbortController()
  activeUpload = controller
  uploading.value = true
  emit('uploading', true)
  try {
    for (const file of files) {
      if (!referenceTypes.includes(file.type) || file.size === 0 || file.size > 5 * 1024 * 1024) {
        referenceError.value = 'invalidFile'
        continue
      }
      const timeout = window.setTimeout(() => controller.abort(), 30000)
      try {
        const { reference_id } = await uploadVisualReference(file, controller.signal)
        if (activeUpload !== controller) break
        if (!referenceIds.value.includes(reference_id)) {
          form.value.visual_reference_images = [...referenceIds.value, reference_id]
        }
      } catch {
        if (activeUpload === controller) referenceError.value = 'uploadFailed'
      } finally {
        window.clearTimeout(timeout)
      }
      if (controller.signal.aborted) break
    }
  } finally {
    if (activeUpload === controller) cancelUpload()
  }
}

// 常用 cron 预设选项
const cronPresets = computed(() => [
  { value: EMPTY_CRON_VALUE, label: t('tasks.form.cron.manual') },
  { value: '*/5 * * * *', label: t('tasks.form.cron.every5Minutes') },
  { value: '*/15 * * * *', label: t('tasks.form.cron.every15Minutes') },
  { value: '*/30 * * * *', label: t('tasks.form.cron.every30Minutes') },
  { value: '0 * * * *', label: t('tasks.form.cron.hourly') },
  { value: '0 */2 * * *', label: t('tasks.form.cron.every2Hours') },
  { value: '0 */6 * * *', label: t('tasks.form.cron.every6Hours') },
  { value: '0 8 * * *', label: t('tasks.form.cron.daily8') },
  { value: '0 12 * * *', label: t('tasks.form.cron.daily12') },
  { value: '0 18 * * *', label: t('tasks.form.cron.daily18') },
  { value: '0 20 * * *', label: t('tasks.form.cron.daily20') },
  { value: '0 8,12,18 * * *', label: t('tasks.form.cron.daily81218') },
  { value: '0 9 * * 1-5', label: t('tasks.form.cron.weekday9') },
  { value: '0 10 * * 6,0', label: t('tasks.form.cron.weekend10') },
])

// 判断 cron 值是否为预设值
function isPresetCronValue(value: string): boolean {
  if (!value) return true
  return cronPresets.value.some((preset) => preset.value === value)
}

// 判断当前 cron 是否为预设值
const isPresetCron = computed(() => isPresetCronValue(form.value.cron))

// 预设选择的值
const presetCronValue = computed({
  get: () => {
    if (!isPresetCron.value) return EMPTY_CRON_VALUE
    return form.value.cron || EMPTY_CRON_VALUE
  },
  set: (val: string) => { form.value.cron = val === EMPTY_CRON_VALUE ? '' : val },
})
const accountStrategyOptions = computed(() => [
  { value: 'auto', label: t('tasks.form.accountStrategy.auto'), description: t('tasks.form.accountStrategy.autoDescription') },
  { value: 'fixed', label: t('tasks.form.accountStrategy.fixed'), description: t('tasks.form.accountStrategy.fixedDescription') },
  { value: 'rotate', label: t('tasks.form.accountStrategy.rotate'), description: t('tasks.form.accountStrategy.rotateDescription') },
])

function parseKeywordText(text: string): string[] {
  const values = String(text || '')
    .split(/[\n,]+/)
    .map((item) => item.trim())
    .filter((item) => item.length > 0)

  const seen = new Set<string>()
  const deduped: string[] = []
  for (const value of values) {
    const key = value.toLowerCase()
    if (seen.has(key)) continue
    seen.add(key)
    deduped.push(value)
  }
  return deduped
}

watch(() => [props.mode, props.initialData, props.defaultValues, props.defaultAccount], () => {
  cancelUpload()
  draggingReferences.value = false
  referenceError.value = ''
  brokenPreviews.value.clear()
  const defaultValues = props.defaultValues || {}
  if (props.mode === 'edit' && props.initialData) {
    form.value = {
      ...props.initialData,
      ...defaultValues,
      account_strategy:
        defaultValues.account_strategy ||
        props.initialData.account_strategy ||
        (props.initialData.account_state_file ? 'fixed' : 'auto'),
      account_state_file:
        defaultValues.account_state_file ||
        props.initialData.account_state_file ||
        AUTO_ACCOUNT_VALUE,
      analyze_images: defaultValues.analyze_images ?? props.initialData.analyze_images ?? true,
      free_shipping: defaultValues.free_shipping ?? props.initialData.free_shipping ?? true,
      new_publish_option:
        defaultValues.new_publish_option || props.initialData.new_publish_option || '__none__',
      region: defaultValues.region || props.initialData.region || '',
      decision_mode: defaultValues.decision_mode || props.initialData.decision_mode || 'ai',
    }
    keywordRulesInput.value = (defaultValues.keyword_rules || props.initialData.keyword_rules || []).join('\n')
    // 编辑模式下，根据 cron 值判断模式
    const cronVal = defaultValues.cron ?? props.initialData.cron ?? ''
    cronMode.value = isPresetCronValue(cronVal) ? 'preset' : 'custom'
  } else {
    form.value = {
      task_name: '',
      keyword: '',
      description: '',
      analyze_images: true,
      max_pages: 3,
      personal_only: true,
      min_price: undefined,
      max_price: undefined,
      cron: '',
      account_strategy: props.defaultAccount ? 'fixed' : 'auto',
      account_state_file: props.defaultAccount || AUTO_ACCOUNT_VALUE,
      free_shipping: true,
      new_publish_option: '__none__',
      region: '',
      decision_mode: 'ai',
      require_exact_title: false,
      ...defaultValues,
    }
    if (!form.value.account_strategy) {
      form.value.account_strategy = props.defaultAccount ? 'fixed' : 'auto'
    }
    if (!form.value.account_state_file) {
      form.value.account_state_file = props.defaultAccount || AUTO_ACCOUNT_VALUE
    }
    if (!form.value.new_publish_option) {
      form.value.new_publish_option = '__none__'
    }
    keywordRulesInput.value = ''
    if (defaultValues.keyword_rules && defaultValues.keyword_rules.length > 0) {
      keywordRulesInput.value = defaultValues.keyword_rules.join('\n')
    }
    // 创建模式下，根据默认值判断模式
    const cronVal = defaultValues.cron ?? ''
    cronMode.value = isPresetCronValue(cronVal) ? 'preset' : 'custom'
  }

  if (!isAdmin.value) {
    form.value.account_strategy = 'auto'
    form.value.account_state_file = null
  }
  accountStrategy.value = form.value.account_strategy || (props.defaultAccount ? 'fixed' : 'auto')
  selectedAccountStateFile.value =
    form.value.account_state_file || props.defaultAccount || AUTO_ACCOUNT_VALUE
}, { immediate: true, deep: true })

watch(accountStrategy, (value) => {
  form.value.account_strategy = value
  if (value === 'fixed') {
    form.value.account_state_file = selectedAccountStateFile.value || props.defaultAccount || AUTO_ACCOUNT_VALUE
    return
  }
  form.value.account_state_file = null
})

watch(selectedAccountStateFile, (value) => {
  if (accountStrategy.value !== 'fixed') return
  form.value.account_state_file = value || props.defaultAccount || AUTO_ACCOUNT_VALUE
})

function handleAccountStrategyChange(event: Event) {
  const value = (event.target as HTMLSelectElement).value as 'auto' | 'fixed' | 'rotate'
  accountStrategy.value = value
}

function handleAccountStateFileChange(event: Event) {
  selectedAccountStateFile.value = (event.target as HTMLSelectElement).value || AUTO_ACCOUNT_VALUE
}

function handleSubmit() {
  if (uploading.value) return
  if (!form.value.task_name || !form.value.keyword) {
    toast({
      title: t('tasks.form.validation.incomplete'),
      description: t('tasks.form.validation.nameAndKeywordRequired'),
      variant: 'destructive',
    })
    return
  }

  const decisionMode = form.value.decision_mode || 'ai'
  if (decisionMode === 'ai' && !String(form.value.description || '').trim()) {
    toast({
      title: t('tasks.form.validation.incomplete'),
      description: t('tasks.form.validation.aiDescriptionRequired'),
      variant: 'destructive',
    })
    return
  }

  const keywordRules = parseKeywordText(keywordRulesInput.value)
  if (decisionMode === 'keyword' && keywordRules.length === 0) {
    toast({
      title: t('tasks.form.validation.keywordRuleIncomplete'),
      description: t('tasks.form.validation.keywordRuleRequired'),
      variant: 'destructive',
    })
    return
  }

  // Filter out fields that shouldn't be sent in update requests
  const { id, is_running, next_run_at, ...submitData } = form.value as any
  const currentAccountStrategy = accountStrategy.value || 'auto'
  if (currentAccountStrategy === 'fixed') {
    const currentAccountStateFile = selectedAccountStateFile.value || AUTO_ACCOUNT_VALUE
    if (currentAccountStateFile === AUTO_ACCOUNT_VALUE) {
      toast({
        title: t('tasks.form.validation.accountStrategyIncomplete'),
        description: t('tasks.form.validation.fixedAccountRequired'),
        variant: 'destructive',
      })
      return
    }
    submitData.account_state_file = currentAccountStateFile
  } else {
    submitData.account_state_file = null
  }

  if (typeof submitData.region === 'string') {
    const normalized = submitData.region
      .trim()
      .split('/')
      .map((part: string) => part.trim().replace(/(省|市)$/u, ''))
      .filter((part: string) => part.length > 0)
      .join('/')
    submitData.region = normalized
  }

  if (submitData.new_publish_option === '__none__') {
    submitData.new_publish_option = ''
  }

  submitData.decision_mode = decisionMode
  submitData.account_strategy = currentAccountStrategy
  submitData.analyze_images = submitData.analyze_images !== false
  submitData.keyword_rules = decisionMode === 'keyword' ? keywordRules : []
  delete submitData.visual_similarity_threshold
  submitData.ai_reference_enabled = decisionMode === 'ai' && submitData.analyze_images && Boolean(submitData.ai_reference_enabled)
  const referenceEnabled = decisionMode === 'ai' ? submitData.ai_reference_enabled : submitData.visual_filter_enabled
  if (referenceEnabled && !referenceIds.value.length) {
    referenceError.value = 'referenceRequired'
    document.getElementById('visual-reference-file')?.focus()
    return
  }
  if (decisionMode === 'keyword' && !submitData.description) {
    submitData.description = ''
  }

  emit('submit', submitData)
}
</script>

<template>
  <form id="task-form" novalidate @submit.prevent="handleSubmit">
    <div class="grid gap-6 py-4">
      <div class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label for="task-name" class="sm:text-right">{{ t('tasks.form.taskName') }}</Label>
        <Input id="task-name" v-model="form.task_name" class="sm:col-span-3" :placeholder="t('tasks.form.taskNamePlaceholder')" required />
      </div>
      <div class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label for="keyword" class="sm:text-right">{{ t('tasks.form.keyword') }}</Label>
        <Input id="keyword" v-model="form.keyword" class="sm:col-span-3" :placeholder="t('tasks.form.keywordPlaceholder')" required />
      </div>
      <div class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label class="sm:text-right">{{ t('tasks.form.decisionMode') }}</Label>
        <div class="sm:col-span-3">
          <Select v-model="form.decision_mode">
            <SelectTrigger>
              <SelectValue :placeholder="t('tasks.form.decisionModePlaceholder')" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="ai">{{ t('tasks.form.aiMode') }}</SelectItem>
              <SelectItem value="keyword">{{ t('tasks.form.keywordMode') }}</SelectItem>
            </SelectContent>
          </Select>
        </div>
      </div>
      <div class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label for="description" class="sm:text-right">{{ t('tasks.form.description') }}</Label>
        <div class="space-y-1 sm:col-span-3">
          <Textarea
            id="description"
            v-model="form.description"
            :placeholder="t('tasks.form.descriptionPlaceholder')"
          />
          <p v-if="form.decision_mode === 'keyword'" class="text-xs text-gray-500">
            {{ t('tasks.form.keywordDescriptionHint') }}
          </p>
        </div>
      </div>
      <div v-if="form.decision_mode === 'ai'" class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label for="analyze-images" class="sm:text-right">{{ t('tasks.form.analyzeImages') }}</Label>
        <div class="space-y-1 sm:col-span-3">
          <Switch id="analyze-images" v-model="form.analyze_images" />
          <p class="text-xs text-gray-500">
            {{ t('tasks.form.analyzeImagesHint') }}
          </p>
        </div>
      </div>

      <div v-if="form.decision_mode === 'keyword'" class="grid gap-2 sm:grid-cols-4 sm:gap-4">
        <Label class="pt-1 sm:pt-2 sm:text-right">{{ t('tasks.form.keywordRules') }}</Label>
        <div class="space-y-2 sm:col-span-3">
          <p class="text-xs text-gray-500">
            {{ t('tasks.form.keywordRulesHint') }}
          </p>
          <Textarea
            v-model="keywordRulesInput"
            class="min-h-[120px]"
            :placeholder="t('tasks.form.keywordRulesPlaceholder')"
          />
        </div>
      </div>

      <div class="grid gap-2 sm:grid-cols-4 sm:items-start sm:gap-4">
        <Label for="require-exact-title" class="sm:text-right">{{ t('tasks.form.requireExactTitle') }}</Label>
        <div class="space-y-1 sm:col-span-3">
          <Switch id="require-exact-title" v-model="form.require_exact_title" aria-describedby="exact-title-hint" />
          <p id="exact-title-hint" class="text-xs text-muted-foreground">{{ t('tasks.form.requireExactTitleHint') }}</p>
        </div>
      </div>

      <fieldset v-if="!isAiMode || form.analyze_images !== false" class="space-y-3 rounded-xl border border-border p-3">
        <legend class="px-1 text-sm font-semibold">{{ t(isAiMode ? 'tasks.form.visual.aiTitle' : 'tasks.form.visual.title') }}</legend>
        <div class="flex items-center gap-2">
          <Switch id="visual-enabled" v-model="useReferenceImages" />
          <Label for="visual-enabled">{{ t(isAiMode ? 'tasks.form.visual.aiEnable' : 'tasks.form.visual.enable') }}</Label>
        </div>
        <p v-if="isAiMode" class="text-xs text-muted-foreground">{{ t('tasks.form.visual.aiHint') }}</p>
        <div v-if="useReferenceImages" class="space-y-3">
          <div class="space-y-2 rounded-md border border-dashed p-3"
            :class="draggingReferences ? 'border-primary bg-primary/10' : 'border-border'"
            @dragover="dragReferences" @dragleave="leaveReferenceZone" @drop.prevent="dropReferences">
            <Label for="visual-reference-file">{{ t('tasks.form.visual.choose') }}</Label>
            <Input id="visual-reference-file" type="file" :accept="referenceTypes.join(',')" multiple
              :disabled="referenceUploadDisabled"
              :aria-invalid="['invalidFile', 'tooManyFiles', 'referenceRequired'].includes(referenceError)"
              aria-describedby="visual-reference-drop-hint visual-reference-hint visual-reference-status"
              @change="selectReferences" />
            <p id="visual-reference-drop-hint" class="text-xs text-muted-foreground">
              {{ t('tasks.form.visual.dropHint') }}
            </p>
            <p id="visual-reference-hint" class="text-xs text-muted-foreground">
              {{ t('tasks.form.visual.hint', { limit: referenceLimit }) }}
            </p>
          </div>
          <div v-if="referenceIds.length" class="flex flex-wrap gap-2">
            <div v-for="(id, index) in referenceIds" :key="id" class="w-24 space-y-1">
              <img v-if="!brokenPreviews.has(id)" :src="visualReferenceUrl(id)"
                :alt="t('tasks.form.visual.preview', { index: index + 1 })"
                class="aspect-square w-full rounded-md border border-border object-contain"
                @error="brokenPreviews.add(id)" />
              <div v-else class="grid aspect-square place-items-center rounded-md border border-border p-1 text-center text-xs text-muted-foreground">
                {{ t('tasks.form.visual.previewFailed') }}
              </div>
              <Button type="button" variant="outline" size="sm" class="w-full" :disabled="uploading"
                :aria-label="t('tasks.form.visual.removeNamed', { index: index + 1 })"
                @click="form.visual_reference_images = referenceIds.filter((value) => value !== id)">
                {{ t('tasks.form.visual.remove') }}
              </Button>
            </div>
          </div>
        </div>
        <div id="visual-reference-status" role="status" class="min-h-4 text-xs">
          <span v-if="uploading">{{ t('tasks.form.visual.uploading') }}</span>
          <span v-else-if="referenceError" class="text-destructive">{{ t(`tasks.form.visual.${referenceError}`, { limit: referenceLimit }) }}</span>
        </div>
        <Button v-if="uploading" type="button" variant="outline" size="sm" @click="cancelUpload">
          {{ t('common.cancel') }}
        </Button>
      </fieldset>

      <div class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label class="sm:text-right">{{ t('tasks.form.priceRange') }}</Label>
        <div class="grid grid-cols-[1fr_auto_1fr] items-center gap-2 sm:col-span-3">
          <Input type="number" v-model="form.min_price as any" :aria-label="t('tasks.form.minPrice')" :placeholder="t('tasks.form.minPrice')" />
          <span>-</span>
          <Input type="number" v-model="form.max_price as any" :aria-label="t('tasks.form.maxPrice')" :placeholder="t('tasks.form.maxPrice')" />
        </div>
      </div>
      <div class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label for="max-pages" class="sm:text-right">{{ t('tasks.form.maxPages') }}</Label>
        <Input id="max-pages" v-model.number="form.max_pages" type="number" class="sm:col-span-3" />
      </div>
      <div class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label for="cron" class="sm:text-right">{{ t('tasks.form.schedule') }}</Label>
        <div class="space-y-2 sm:col-span-3">
          <Tabs v-model="cronMode" class="w-full">
            <TabsList class="grid w-full grid-cols-2">
              <TabsTrigger value="preset">{{ t('tasks.form.cronPresetTab') }}</TabsTrigger>
              <TabsTrigger value="custom">{{ t('tasks.form.cronCustomTab') }}</TabsTrigger>
            </TabsList>
            <TabsContent value="preset">
              <Select v-model="presetCronValue">
                <SelectTrigger>
                  <SelectValue :placeholder="t('tasks.form.cronPlaceholder')" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem v-for="preset in cronPresets" :key="preset.value" :value="preset.value">
                    {{ preset.label }}
                  </SelectItem>
                </SelectContent>
              </Select>
            </TabsContent>
            <TabsContent value="custom">
              <Input
                id="cron"
                v-model="form.cron"
                :placeholder="t('tasks.form.cronCustomPlaceholder')"
              />
              <p class="text-xs text-gray-500 mt-1">
                {{ t('tasks.form.cronCustomHintLine1') }}
              </p>
              <p class="text-xs text-gray-500">
                {{ t('tasks.form.cronCustomHintLine2') }}
              </p>
            </TabsContent>
          </Tabs>
        </div>
      </div>
      <div v-if="isAdmin" class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label class="sm:text-right">{{ t('tasks.form.accountStrategyLabel') }}</Label>
        <div class="space-y-2 sm:col-span-3">
          <select
            :value="accountStrategy"
            class="flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
            @change="handleAccountStrategyChange"
          >
            <option v-for="option in accountStrategyOptions" :key="option.value" :value="option.value">
              {{ option.label }}
            </option>
          </select>
          <p class="text-xs text-gray-500">
            {{ accountStrategyOptions.find((option) => option.value === accountStrategy)?.description }}
          </p>
        </div>
      </div>
      <div v-if="accountStrategy === 'fixed'" class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label class="sm:text-right">{{ t('tasks.form.fixedAccount') }}</Label>
        <div class="sm:col-span-3">
          <select
            :value="selectedAccountStateFile"
            class="flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
            @change="handleAccountStateFileChange"
          >
            <option :value="AUTO_ACCOUNT_VALUE">{{ t('tasks.form.selectAccount') }}</option>
            <option v-for="account in accountOptions || []" :key="account.path" :value="account.path">
              {{ account.name }}
            </option>
          </select>
        </div>
      </div>
      <div class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label for="personal-only" class="sm:text-right">{{ t('tasks.form.personalOnly') }}</Label>
        <div class="sm:col-span-3">
          <Switch id="personal-only" v-model="form.personal_only" />
        </div>
      </div>
      <div class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label for="free-shipping" class="sm:text-right">{{ t('tasks.form.freeShipping') }}</Label>
        <div class="sm:col-span-3">
          <Switch id="free-shipping" v-model="form.free_shipping" />
        </div>
      </div>
      <div class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label class="sm:text-right">{{ t('tasks.form.newPublish') }}</Label>
        <div class="sm:col-span-3">
          <Select v-model="form.new_publish_option as any">
            <SelectTrigger>
              <SelectValue :placeholder="t('tasks.form.publishOptions.none')" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__none__">{{ t('tasks.form.publishOptions.none') }}</SelectItem>
              <SelectItem value="最新">{{ t('tasks.form.publishOptions.latest') }}</SelectItem>
              <SelectItem value="1天内">{{ t('tasks.form.publishOptions.oneDay') }}</SelectItem>
              <SelectItem value="3天内">{{ t('tasks.form.publishOptions.threeDays') }}</SelectItem>
              <SelectItem value="7天内">{{ t('tasks.form.publishOptions.sevenDays') }}</SelectItem>
              <SelectItem value="14天内">{{ t('tasks.form.publishOptions.fourteenDays') }}</SelectItem>
            </SelectContent>
          </Select>
        </div>
      </div>
      <div class="grid gap-2 sm:grid-cols-4 sm:items-center sm:gap-4">
        <Label class="sm:text-right">{{ t('tasks.form.region') }}</Label>
        <div class="space-y-1 sm:col-span-3">
          <TaskRegionSelector v-model="form.region as any" />
          <p class="text-xs text-gray-500">{{ t('tasks.form.regionHint') }}</p>
        </div>
      </div>
    </div>
  </form>
</template>
