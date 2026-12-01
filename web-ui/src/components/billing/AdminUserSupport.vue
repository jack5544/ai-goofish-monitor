<script setup lang="ts">
import { ref, watch } from 'vue'
import { walletApi, type AdminTaskSupport, type AdminUserSupport } from '@/api/wallet'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Label } from '@/components/ui/label'
import TaskRunHistory from '@/components/tasks/TaskRunHistory.vue'

const props = defineProps<{ userId: string }>()
const user = ref<AdminUserSupport>()
const detail = ref<AdminTaskSupport>()
const taskId = ref<number>()
const runId = ref('')
const taskOffset = ref(0)
const operationOffset = ref(0)
const userBusy = ref(false)
const detailBusy = ref(false)
const userError = ref('')
const detailError = ref('')
let userRequest = 0
let taskRequest = 0

async function loadUser(offset = taskOffset.value) {
  const request = ++userRequest
  userBusy.value = true
  userError.value = ''
  try {
    const result = await walletApi.userSupport(props.userId, offset)
    if (request !== userRequest) return
    user.value = result
    taskOffset.value = offset
  } catch (cause) {
    if (request === userRequest) userError.value = (cause as Error).message
  } finally {
    if (request === userRequest) userBusy.value = false
  }
}

async function loadTask(id: number, offset = 0) {
  const request = ++taskRequest
  if (taskId.value !== id) {
    detail.value = undefined
    runId.value = ''
  }
  taskId.value = id
  detailBusy.value = true
  detailError.value = ''
  try {
    const result = await walletApi.taskSupport(props.userId, id, runId.value || undefined, offset)
    if (request !== taskRequest) return
    detail.value = result
    operationOffset.value = offset
  } catch (cause) {
    if (request === taskRequest) detailError.value = (cause as Error).message
  } finally {
    if (request === taskRequest) detailBusy.value = false
  }
}

watch(() => props.userId, () => {
  taskRequest += 1
  taskId.value = undefined
  detail.value = undefined
  detailError.value = ''
  detailBusy.value = false
  user.value = undefined
  void loadUser(0)
}, { immediate: true })
</script>

<template>
  <Card>
    <CardHeader><CardTitle>{{ $t('wallet.support.title') }}</CardTitle></CardHeader>
    <CardContent class="space-y-4">
      <p v-if="userBusy" role="status">{{ $t('wallet.loading') }}</p>
      <p v-if="userError" role="alert" class="text-destructive">{{ userError }}
        <Button size="sm" variant="outline" @click="loadUser()">{{ $t('wallet.retry') }}</Button>
      </p>
      <template v-if="user">
        <p class="text-sm tabular-nums">
          {{ $t('wallet.available') }} ¥{{ user.wallet.available }} · {{ $t('wallet.held') }} ¥{{ user.wallet.held }}
          （{{ $t('wallet.pending') }} ¥{{ user.wallet.pending }}）
        </p>
        <details v-for="job in user.generation_jobs" :key="job.id" class="rounded-md border p-3 text-sm">
          <summary class="cursor-pointer">{{ $t('wallet.support.criteriaJob') }} · {{ job.state }}</summary>
          <p class="break-all">{{ job.id }}<span v-if="job.error_code"> · {{ job.error_code }}</span></p>
          <p v-if="job.operation_id" class="break-all">{{ job.operation_id }} · {{ job.settlement_state }}</p>
        </details>
        <p v-if="!user.tasks.length" class="text-sm text-muted-foreground">{{ $t('wallet.support.emptyTasks') }}</p>
        <div v-for="task in user.tasks" :key="task.id" class="flex flex-wrap items-center justify-between gap-2 rounded-md border p-2">
          <div class="min-w-0 break-words text-sm">
            <strong>{{ task.task_name }}</strong>
            <p class="text-muted-foreground">{{ task.keyword }} · {{ task.cron || $t('tasks.table.manualTrigger') }}</p>
          </div>
          <Button variant="outline" size="sm" :disabled="detailBusy" @click="loadTask(task.id)">
            {{ $t('wallet.support.taskDetails', { name: task.task_name }) }}
          </Button>
        </div>
        <div v-if="taskOffset > 0 || user.tasks.length === 50" class="flex gap-2">
          <Button variant="outline" :disabled="userBusy || taskOffset === 0" @click="loadUser(taskOffset - 50)">{{ $t('wallet.previous') }}</Button>
          <Button variant="outline" :disabled="userBusy || user.tasks.length < 50" @click="loadUser(taskOffset + 50)">{{ $t('wallet.next') }}</Button>
        </div>
      </template>
      <p v-if="detailBusy" role="status">{{ $t('wallet.loading') }}</p>
      <p v-if="detailError" role="alert" class="text-destructive">{{ detailError }}
        <Button v-if="taskId != null" variant="outline" size="sm" @click="loadTask(taskId, operationOffset)">{{ $t('wallet.retry') }}</Button>
      </p>
      <section v-if="detail" class="space-y-4 border-t pt-4">
        <h3 class="font-semibold">{{ detail.task.task_name }}</h3>
        <p class="flex flex-wrap gap-2 text-sm text-muted-foreground">
          <span>{{ $t(detail.task.decision_mode === 'ai' ? 'tasks.form.aiMode' : 'tasks.form.keywordMode') }}</span>
          <span>{{ $t('tasks.form.maxPages') }} {{ detail.task.max_pages }}</span>
          <span v-if="detail.task.visual_filter_enabled">{{ $t('tasks.form.visual.title') }}</span>
          <span v-if="detail.task.analyze_images && detail.task.decision_mode === 'ai'">{{ $t('tasks.form.analyzeImages') }}</span>
          <span v-if="detail.task.require_exact_title">{{ $t('results.filters.exactTitleOnly') }}</span>
          <span v-if="!detail.task.enabled">{{ $t('tasks.table.disabled') }}</span>
        </p>
        <TaskRunHistory :summary="detail.summary" show-diagnostics />
        <div class="flex flex-wrap items-end gap-2">
          <div class="grid gap-2">
            <Label for="support-run">{{ $t('wallet.support.calls') }}</Label>
            <select id="support-run" v-model="runId" class="max-w-full rounded-md border bg-background p-2 text-sm"
              :disabled="detailBusy" @change="loadTask(detail.task.id)">
              <option value="">{{ $t('wallet.support.allCalls') }}</option>
              <option v-for="run in detail.summary.runs" :key="run.id" :value="run.id">
                {{ new Date(run.started_at).toLocaleString() }}
              </option>
            </select>
          </div>
          <Button variant="outline" :disabled="detailBusy" @click="loadTask(detail.task.id, operationOffset)">{{ $t('tasks.runs.refresh') }}</Button>
        </div>
        <p v-if="!detail.operations.length" class="text-sm text-muted-foreground">{{ $t('wallet.support.emptyCalls') }}</p>
        <details v-for="operation in detail.operations" :key="operation.id" class="space-y-2 rounded-md border p-3 text-sm">
          <summary class="cursor-pointer break-words">
            {{ $t('wallet.support.purposes.' + operation.purpose) }} · {{ $t('wallet.support.states.' + operation.state) }}
            <span v-if="operation.item_id"> · {{ operation.item_id }}</span>
          </summary>
          <p class="tabular-nums">{{ $t('tasks.runs.actual') }} ¥{{ operation.charged }} · {{ $t('wallet.support.supplier') }} ¥{{ operation.supplier_known }}</p>
          <p v-if="operation.unknown_attempts > 0" class="text-muted-foreground">
            {{ $t('wallet.support.unknown', { count: operation.unknown_attempts }) }} · {{ $t('wallet.held') }} ¥{{ operation.held }}
          </p>
          <p v-if="operation.resolution" class="text-muted-foreground">{{ $t('wallet.support.resolutions.' + operation.resolution) }}</p>
          <p class="break-all text-muted-foreground">{{ operation.provider_host }} · {{ operation.model }} · {{ operation.id }}</p>
          <ul class="space-y-2">
            <li v-for="attempt in operation.attempts" :key="attempt.id" class="break-words rounded border p-2">
              <Badge variant="secondary">{{ attempt.protocol }}</Badge>
              {{ attempt.http_status || '' }} {{ attempt.error_kind || attempt.risk_code || '' }}
              · {{ attempt.request_ref || '—' }} · {{ attempt.supplier_cost == null ? '—' : '¥' + attempt.supplier_cost }}
              <p v-if="attempt.input_tokens != null" class="text-muted-foreground tabular-nums">
                {{ $t('wallet.support.tokens', { input: attempt.input_tokens, output: attempt.output_tokens }) }}
              </p>
            </li>
          </ul>
        </details>
        <div v-if="operationOffset > 0 || detail.operations.length === 50" class="flex gap-2">
          <Button variant="outline" :disabled="detailBusy || operationOffset === 0" @click="loadTask(detail.task.id, operationOffset - 50)">{{ $t('wallet.previous') }}</Button>
          <Button variant="outline" :disabled="detailBusy || detail.operations.length < 50" @click="loadTask(detail.task.id, operationOffset + 50)">{{ $t('wallet.next') }}</Button>
        </div>
      </section>
    </CardContent>
  </Card>
</template>
