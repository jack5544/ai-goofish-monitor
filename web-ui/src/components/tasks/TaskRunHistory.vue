<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { type TaskRunSummary } from '@/api/tasks'
import { Badge } from '@/components/ui/badge'

defineProps<{ summary: TaskRunSummary; showDiagnostics?: boolean }>()
const { t, locale } = useI18n()
</script>

<template>
  <div class="min-w-0 space-y-4 text-sm tabular-nums">
    <p>{{ t('tasks.runs.criteria') }} <strong>¥{{ summary.criteria_charged }}</strong></p>
    <p v-if="!summary.runs.length" class="text-muted-foreground">{{ t('tasks.runs.empty') }}</p>
    <div v-for="run in summary.runs" :key="run.id" class="space-y-2 rounded-md border p-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <time :datetime="run.started_at">{{ new Date(run.started_at).toLocaleString(locale) }}</time>
        <Badge variant="secondary">{{ t('tasks.runs.states.' + run.state) }}</Badge>
      </div>
      <p class="text-muted-foreground">{{ t('tasks.runs.processed', { count: run.item_count }) }}
        <code v-if="showDiagnostics && run.error_code" class="break-all">· {{ run.error_code }}</code>
      </p>
      <p v-if="run.state === 'paused_balance'" class="text-muted-foreground">{{ t('tasks.runs.balanceHelp') }}</p>
      <dl class="grid grid-cols-2 gap-x-3 gap-y-2 sm:grid-cols-4">
        <div><dt class="text-muted-foreground">{{ t('tasks.runs.actual') }}</dt><dd>¥{{ run.charged }}</dd></div>
        <div><dt class="text-muted-foreground">{{ t('wallet.held') }}</dt><dd>¥{{ run.held }}</dd></div>
        <div><dt class="text-muted-foreground">{{ t('wallet.pending') }}</dt><dd>¥{{ run.pending }}</dd></div>
        <div><dt class="text-muted-foreground">{{ t('tasks.runs.estimate') }}</dt><dd>{{ run.estimate ? '¥' + run.estimate.amount : '—' }}</dd></div>
      </dl>
      <p v-if="run.estimate" class="text-muted-foreground">
        {{ t('tasks.runs.samples', { count: run.estimate.sample_count, price: run.estimate.price_version_id }) }}
      </p>
    </div>
  </div>
</template>
