<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type {
  PendingSelectionAction,
  SelectionPreview,
  SelectionReceipt,
  SelectionReceiptItem,
  SelectionSpace,
  SelectionKeyword,
  SelectionProfile,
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Button } from '@/components/ui/button'
import { formatDateTime } from '@/i18n'
import { AlertCircle, CheckCircle2, XCircle, Loader2, ExternalLink } from 'lucide-vue-next'

interface Props {
  open: boolean
  spaces: SelectionSpace[]
  selectedCount: number
  preview: SelectionPreview | null
  receipt: SelectionReceipt | null
  pendingAction: PendingSelectionAction | null
  isPreviewing: boolean
  isConfirming: boolean
  isRecovering: boolean
  errorMessage: string | null
  deepLinkOrigin: string | null
  defaultTarget: SelectionTarget | null
}

const props = defineProps<Props>()
const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'preview', target: SelectionTarget): void
  (e: 'confirm'): void
  (e: 'retry'): void
  (e: 'dismiss-pending'): void
  (e: 'reset'): void
}>()

const { t } = useI18n()

const spaceId = ref('')
const profileId = ref('')
const keywordId = ref('')

const currentSpace = computed<SelectionSpace | null>(
  () => props.spaces.find((space) => space.space_id === spaceId.value) || null
)
const profiles = computed<SelectionProfile[]>(() => currentSpace.value?.profiles || [])
const currentProfile = computed<SelectionProfile | null>(
  () => profiles.value.find((profile) => profile.profile_id === profileId.value) || null
)
const keywords = computed<SelectionKeyword[]>(() => currentProfile.value?.keywords || [])
const currentKeyword = computed<SelectionKeyword | null>(
  () => keywords.value.find((keyword) => keyword.keyword_id === keywordId.value) || null
)

const target = computed<SelectionTarget | null>(() => {
  if (!currentSpace.value || !currentProfile.value || !currentKeyword.value) return null
  return {
    space_id: currentSpace.value.space_id,
    profile_id: currentProfile.value.profile_id,
    keyword_id: currentKeyword.value.keyword_id,
    expected_profile_version: currentProfile.value.version,
  }
})

const validRows = computed(() => props.preview?.rows.filter((row) => row.valid) || [])
const canConfirm = computed(
  () => Boolean(props.preview) && validRows.value.length > 0 && !props.isConfirming
)

const stepTitle = computed(() => {
  if (props.receipt) return t('selection.dialog.receiptTitle')
  if (props.pendingAction) return t('selection.dialog.pendingTitle')
  if (props.preview) return t('selection.dialog.previewTitle')
  return t('selection.dialog.chooseTargetTitle')
})

function applyDefaults() {
  const preferred = props.defaultTarget
  const space =
    props.spaces.find((item) => item.space_id === preferred?.space_id) || props.spaces[0] || null
  spaceId.value = space?.space_id || ''
  const profile =
    space?.profiles.find((item) => item.profile_id === preferred?.profile_id) ||
    space?.profiles[0] ||
    null
  profileId.value = profile?.profile_id || ''
  const keyword =
    profile?.keywords.find((item) => item.keyword_id === preferred?.keyword_id) ||
    profile?.keywords[0] ||
    null
  keywordId.value = keyword?.keyword_id || ''
}

function handleSpaceChange(value: string) {
  spaceId.value = value
  const profile = profiles.value[0] || null
  profileId.value = profile?.profile_id || ''
  keywordId.value = profile?.keywords[0]?.keyword_id || ''
}

function handleProfileChange(value: string) {
  profileId.value = value
  keywordId.value = keywords.value[0]?.keyword_id || ''
}

function close() {
  emit('update:open', false)
}

function handlePreview() {
  if (!target.value) return
  emit('preview', target.value)
}

function receiptItemLink(item: SelectionReceiptItem): string | null {
  const origin = props.deepLinkOrigin
  const spaceIdValue = props.receipt?.target.space_id
  const productId = typeof item.product_id === 'string' ? item.product_id : ''
  if (!origin || !spaceIdValue || !productId) return null
  return `${origin.replace(/\/+$/, '')}/spaces/${encodeURIComponent(spaceIdValue)}/products/${encodeURIComponent(productId)}`
}

function countLabel(key: string) {
  const translated = t(`selection.counts.${key}`)
  return translated === `selection.counts.${key}` ? key : translated
}

// 每次打开时根据已有进度决定落在哪一步。
watch(
  () => props.open,
  (value) => {
    if (!value) return
    if (!props.preview && !props.receipt && !props.pendingAction) applyDefaults()
  }
)

watch(
  () => props.spaces,
  () => {
    if (props.open && !spaceId.value) applyDefaults()
  },
  { deep: true }
)

watch(
  () => props.preview,
  (value) => {
    if (value) spaceId.value = value.target.space_id
  }
)

watch(
  () => props.receipt,
  (value) => {
    if (value) spaceId.value = value.target.space_id
  }
)
</script>

<template>
  <Dialog :open="open" @update:open="emit('update:open', $event)">
    <DialogContent class="sm:max-w-[640px]">
      <DialogHeader>
        <DialogTitle>{{ stepTitle }}</DialogTitle>
        <DialogDescription>{{ t('selection.dialog.description') }}</DialogDescription>
      </DialogHeader>

      <div v-if="errorMessage" class="app-alert-error" role="alert">
        {{ errorMessage }}
      </div>

      <!-- 步骤一：选择目标 -->
      <div v-if="!receipt && !pendingAction && !preview" class="space-y-4">
        <div v-if="spaces.length === 0" class="rounded-xl border border-dashed border-slate-200 p-6 text-center text-sm text-slate-500">
          {{ t('selection.dialog.noTargets') }}
        </div>
        <template v-else>
          <div class="grid gap-3 sm:grid-cols-2">
            <div class="space-y-1.5">
              <label class="text-xs font-semibold text-slate-500">{{ t('selection.dialog.spaceLabel') }}</label>
              <Select :model-value="spaceId || undefined" @update:model-value="(value) => handleSpaceChange(value as string)">
                <SelectTrigger class="w-full">
                  <SelectValue :placeholder="t('selection.dialog.spacePlaceholder')" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem v-for="space in spaces" :key="space.space_id" :value="space.space_id">
                    {{ space.name || space.space_id }}
                  </SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div class="space-y-1.5">
              <label class="text-xs font-semibold text-slate-500">{{ t('selection.dialog.profileLabel') }}</label>
              <Select
                :model-value="profileId || undefined"
                :disabled="profiles.length === 0"
                @update:model-value="(value) => handleProfileChange(value as string)"
              >
                <SelectTrigger class="w-full">
                  <SelectValue :placeholder="t('selection.dialog.profilePlaceholder')" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem v-for="profile in profiles" :key="profile.profile_id" :value="profile.profile_id">
                    {{ profile.name || profile.profile_id }} · v{{ profile.version }}
                  </SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div class="space-y-1.5 sm:col-span-2">
              <label class="text-xs font-semibold text-slate-500">{{ t('selection.dialog.keywordLabel') }}</label>
              <Select
                :model-value="keywordId || undefined"
                :disabled="keywords.length === 0"
                @update:model-value="(value) => (keywordId = value as string)"
              >
                <SelectTrigger class="w-full">
                  <SelectValue :placeholder="t('selection.dialog.keywordPlaceholder')" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem v-for="keyword in keywords" :key="keyword.keyword_id" :value="keyword.keyword_id">
                    {{ keyword.name || keyword.keyword_id }}
                  </SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          <p class="text-xs leading-5 text-slate-500">
            {{ t('selection.dialog.selectedHint', { count: selectedCount, max: 100 }) }}
          </p>
        </template>
        <DialogFooter>
          <Button variant="outline" @click="close">{{ t('common.cancel') }}</Button>
          <Button :disabled="!target || selectedCount === 0 || isPreviewing" @click="handlePreview">
            <Loader2 v-if="isPreviewing" class="mr-2 h-4 w-4 animate-spin" />
            {{ isPreviewing ? t('selection.dialog.previewing') : t('selection.dialog.preview') }}
          </Button>
        </DialogFooter>
      </div>

      <!-- 步骤二：预览 -->
      <div v-else-if="preview && !receipt && !pendingAction" class="space-y-4">
        <div class="rounded-xl border border-slate-100 bg-slate-50/70 p-3 text-sm text-slate-600">
          <div class="flex flex-wrap gap-x-4 gap-y-1">
            <span>{{ t('selection.dialog.counts', { total: preview.counts.total, valid: preview.counts.valid, invalid: preview.counts.invalid }) }}</span>
            <span class="text-xs text-slate-400">{{ t('selection.dialog.expiresAt', { time: formatDateTime(preview.expires_at) }) }}</span>
          </div>
        </div>

        <div class="max-h-[38vh] space-y-1.5 overflow-y-auto pr-1">
          <div
            v-for="row in preview.rows"
            :key="row.row_key"
            class="flex items-start gap-2 rounded-lg border border-slate-100 px-3 py-2 text-sm"
            :class="row.valid ? 'bg-white' : 'bg-rose-50/60'"
          >
            <CheckCircle2 v-if="row.valid" class="mt-0.5 h-4 w-4 shrink-0 text-emerald-500" />
            <XCircle v-else class="mt-0.5 h-4 w-4 shrink-0 text-rose-500" />
            <div class="min-w-0">
              <div class="font-mono text-xs text-slate-700">{{ row.item_id }}</div>
              <div v-if="!row.valid" class="text-xs text-rose-600">
                {{ row.reason || t('selection.dialog.invalidRow') }}
              </div>
            </div>
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" :disabled="isConfirming" @click="emit('reset')">
            {{ t('selection.dialog.back') }}
          </Button>
          <Button :disabled="!canConfirm" @click="emit('confirm')">
            <Loader2 v-if="isConfirming" class="mr-2 h-4 w-4 animate-spin" />
            {{ isConfirming ? t('selection.dialog.confirming') : t('selection.dialog.confirm', { count: validRows.length }) }}
          </Button>
        </DialogFooter>
      </div>

      <!-- 步骤三：回执 -->
      <div v-else-if="receipt" class="space-y-4">
        <div class="flex items-center gap-2 rounded-xl border border-emerald-100 bg-emerald-50/70 p-3 text-sm text-emerald-700">
          <CheckCircle2 class="h-5 w-5" />
          <span>{{ t('selection.receipt.committedAt', { time: formatDateTime(receipt.committed_at) }) }}</span>
        </div>

        <div class="flex flex-wrap gap-2">
          <span
            v-for="(value, key) in receipt.counts"
            :key="key"
            class="rounded-full bg-slate-100 px-3 py-1 text-xs font-medium text-slate-600"
          >
            {{ countLabel(String(key)) }}: {{ value }}
          </span>
        </div>

        <div class="max-h-[38vh] space-y-1.5 overflow-y-auto pr-1">
          <div
            v-for="item in receipt.items"
            :key="item.row_key"
            class="flex items-center justify-between gap-3 rounded-lg border border-slate-100 px-3 py-2 text-sm"
          >
            <span class="font-mono text-xs text-slate-700">{{ item.source_item_id }}</span>
            <a
              v-if="receiptItemLink(item)"
              :href="receiptItemLink(item) || undefined"
              target="_blank"
              rel="noopener noreferrer"
              class="flex items-center gap-1 text-xs font-semibold text-primary"
            >
              {{ t('selection.receipt.openProduct') }} <ExternalLink class="h-3 w-3" />
            </a>
            <span v-else-if="item.rejected_reason" class="text-xs text-rose-600">
              {{ item.rejected_reason }}
            </span>
          </div>
        </div>

        <DialogFooter>
          <Button @click="close">{{ t('selection.receipt.done') }}</Button>
        </DialogFooter>
      </div>

      <!-- 步骤四：恢复待核对提交 -->
      <div v-else class="space-y-4">
        <div class="flex items-center gap-2 rounded-xl border border-amber-100 bg-amber-50/70 p-3 text-sm text-amber-700">
          <Loader2 v-if="isRecovering" class="h-5 w-5 animate-spin" />
          <AlertCircle v-else class="h-5 w-5" />
          <span>{{ isRecovering ? t('selection.dialog.recovering') : t('selection.dialog.recoveryPending') }}</span>
        </div>
        <p class="text-xs leading-5 text-slate-500">
          {{ t('selection.dialog.pendingHint', { time: pendingAction ? formatDateTime(pendingAction.createdAt) : '' }) }}
        </p>
        <DialogFooter>
          <Button variant="outline" :disabled="isConfirming" @click="emit('dismiss-pending')">
            {{ t('selection.dialog.dismissPending') }}
          </Button>
          <Button :disabled="isConfirming || isRecovering" @click="emit('retry')">
            <Loader2 v-if="isConfirming" class="mr-2 h-4 w-4 animate-spin" />
            {{ t('selection.dialog.retryPending') }}
          </Button>
        </DialogFooter>
      </div>
    </DialogContent>
  </Dialog>
</template>