<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { walletApi, type FundingKind, type FundingPreview, type Wallet, type WalletEntry, type WalletUser } from '@/api/wallet'
import AdminUserSupport from '@/components/billing/AdminUserSupport.vue'
import WalletLedger from '@/components/billing/WalletLedger.vue'
import { Badge } from '@/components/ui/badge'
import { formatDateTime } from '@/i18n'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { HttpError } from '@/lib/http'

const users = ref<WalletUser[]>([])
const offset = ref(0)
const entryOffset = ref(0)
const selected = ref<WalletUser>()
const wallet = ref<Wallet>()
const busy = ref(false)
const error = ref('')
const open = ref(false)
const saving = ref(false)
const fundingError = ref('')
const preview = ref<FundingPreview>()
const confirmed = ref<WalletEntry>()
const kind = ref<FundingKind>('recharge')
const amount = ref('')
const receipt = ref('')
const reason = ref('')
const original = ref<WalletEntry>()

async function refreshUsers(next = offset.value) {
  busy.value = true
  error.value = ''
  try { users.value = (await walletApi.users(next)).users; offset.value = next }
  catch (cause) { error.value = (cause as Error).message }
  finally { busy.value = false }
}
async function select(user: WalletUser, next = 0) {
  if (selected.value?.id !== user.id) {
    wallet.value = undefined
    confirmed.value = undefined
  }
  selected.value = user
  error.value = ''
  busy.value = true
  try { wallet.value = await walletApi.user(user.id, next); entryOffset.value = next }
  catch (cause) { error.value = (cause as Error).message }
  finally { busy.value = false }
}
function begin(entry?: WalletEntry) {
  original.value = entry
  kind.value = entry ? 'correction' : 'recharge'
  amount.value = ''
  receipt.value = ''
  reason.value = ''
  preview.value = undefined
  fundingError.value = ''
  open.value = true
}
async function submit() {
  const user = selected.value
  if (!user || saving.value) return
  saving.value = true
  fundingError.value = ''
  try {
    if (preview.value) {
      confirmed.value = await walletApi.confirm(preview.value.id)
      open.value = false
      await select(user)
      await refreshUsers()
    } else {
      preview.value = await walletApi.preview(user.id, {
        kind: kind.value,
        amount: original.value ? undefined : amount.value,
        receipt: kind.value === 'recharge' ? receipt.value : undefined,
        reason: kind.value !== 'recharge' ? reason.value : undefined,
        reversed_entry_id: original.value?.id,
      })
    }
  } catch (cause) {
    fundingError.value = (cause as Error).message
    if (cause instanceof HttpError && ['preview_stale', 'preview_expired'].includes(cause.code ?? '')) preview.value = undefined
  } finally { saving.value = false }
}
onMounted(() => refreshUsers())
</script>

<template>
  <div class="space-y-4">
    <Card>
      <CardHeader><CardTitle>{{ $t('wallet.users') }}</CardTitle></CardHeader>
      <CardContent class="space-y-4">
        <p v-if="busy" role="status">{{ $t('wallet.loading') }}</p>
        <p v-if="error" role="alert" class="text-destructive">{{ error }} <Button variant="outline" @click="selected ? select(selected, entryOffset) : refreshUsers()">{{ $t('wallet.retry') }}</Button></p>
        <Table v-if="users.length">
          <TableHeader>
            <TableRow>
              <TableHead>{{ $t('wallet.email') }}</TableHead>
              <TableHead class="hidden md:table-cell">{{ $t('wallet.registeredAt') }}</TableHead>
              <TableHead>{{ $t('wallet.available') }}</TableHead>
              <TableHead class="hidden sm:table-cell">{{ $t('wallet.taskCount') }}</TableHead>
              <TableHead>{{ $t('wallet.action') }}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody><TableRow v-for="user in users" :key="user.id">
            <TableCell class="whitespace-normal">
              <span class="break-all">{{ user.email }}</span>
              <Badge variant="secondary" class="ml-1">{{ $t('wallet.userStates.' + user.state) }}</Badge>
              <p class="text-xs text-muted-foreground md:hidden">{{ formatDateTime(user.verified_at, { dateStyle: 'short', timeStyle: 'short' }) }}</p>
              <p class="text-xs text-muted-foreground sm:hidden">{{ $t('wallet.taskCount') }} {{ user.task_count }}</p>
            </TableCell>
            <TableCell class="hidden md:table-cell">{{ formatDateTime(user.verified_at, { dateStyle: 'short', timeStyle: 'short' }) }}</TableCell>
            <TableCell class="tabular-nums">¥{{ user.available }}
              <span v-if="user.held !== '0.00'" class="block text-xs text-muted-foreground">{{ $t('wallet.held') }} ¥{{ user.held }}</span>
            </TableCell>
            <TableCell class="hidden sm:table-cell">{{ user.task_count }}</TableCell>
            <TableCell><Button variant="outline" :disabled="busy" @click="select(user)">{{ $t('wallet.open') }}</Button></TableCell>
          </TableRow></TableBody>
        </Table>
        <p v-else-if="!busy">{{ $t('wallet.noUsers') }}</p>
        <div class="flex gap-2">
          <Button variant="outline" :disabled="busy || offset === 0" @click="refreshUsers(offset - 50)">{{ $t('wallet.previous') }}</Button>
          <Button variant="outline" :disabled="busy || users.length < 50" @click="refreshUsers(offset + 50)">{{ $t('wallet.next') }}</Button>
        </div>
      </CardContent>
    </Card>
    <Card v-if="selected && wallet">
      <CardHeader><CardTitle>{{ selected.email }} · ¥{{ wallet.balance }}</CardTitle></CardHeader>
      <CardContent class="space-y-4">
        <p v-if="confirmed" role="status">{{ $t('wallet.confirmed') }} <span class="break-all">{{ confirmed.id }}</span></p>
        <Button :disabled="busy" @click="begin()">{{ $t('wallet.fund') }}</Button>
        <WalletLedger :entries="wallet.entries">
          <template #action="{ entry }">
            <Button v-if="['recharge','gift','compensation'].includes(entry.kind) && !wallet.entries.some(row => row.reversed_entry_id === entry.id)"
              variant="outline" size="sm" @click="begin(entry)">{{ $t('wallet.kinds.correction') }}</Button>
          </template>
        </WalletLedger>
        <div class="flex gap-2">
          <Button variant="outline" :disabled="busy || entryOffset === 0" @click="select(selected, entryOffset - 50)">{{ $t('wallet.previous') }}</Button>
          <Button variant="outline" :disabled="busy || wallet.entries.length < 50" @click="select(selected, entryOffset + 50)">{{ $t('wallet.next') }}</Button>
        </div>
      </CardContent>
    </Card>
    <AdminUserSupport v-if="selected && wallet" :key="selected.id" :user-id="selected.id" />
    <Dialog :open="open" @update:open="value => { if (!saving) open = value }">
      <DialogContent>
        <DialogHeader><DialogTitle>{{ $t('wallet.fund') }}</DialogTitle><DialogDescription>{{ selected?.email }}</DialogDescription></DialogHeader>
        <form class="space-y-4" @submit.prevent="submit">
          <p v-if="fundingError" role="alert" class="text-destructive">{{ fundingError }}</p>
          <template v-if="preview">
            <p>{{ $t('wallet.kinds.' + preview.kind) }} · ¥{{ preview.amount }}</p>
            <p>{{ $t('wallet.balance') }} ¥{{ preview.balance_before }} → ¥{{ preview.balance_after }}</p>
            <p v-if="preview.receipt" class="break-all">{{ $t('wallet.receipt') }} · {{ preview.receipt }}</p>
            <p v-if="preview.reason" class="break-words">{{ $t('wallet.reason') }} · {{ preview.reason }}</p>
            <p v-if="preview.reversed_entry_id" class="break-all">{{ $t('wallet.original') }} · {{ preview.reversed_entry_id }}</p>
          </template>
          <template v-else>
            <div v-if="!original" class="space-y-2">
              <Label for="funding-kind">{{ $t('wallet.source') }}</Label>
              <select id="funding-kind" v-model="kind" class="h-10 w-full rounded-md border bg-background px-3">
                <option v-for="item in ['recharge','gift','compensation']" :key="item" :value="item">{{ $t('wallet.kinds.' + item) }}</option>
              </select>
              <Label for="funding-amount">{{ $t('wallet.amount') }}</Label>
              <Input id="funding-amount" v-model="amount" inputmode="decimal" maxlength="12" required />
            </div>
            <p v-else>{{ $t('wallet.kinds.correction') }} · ¥{{ original.amount }}</p>
            <div v-if="kind === 'recharge'" class="space-y-2">
              <Label for="funding-receipt">{{ $t('wallet.receipt') }}</Label>
              <Input id="funding-receipt" v-model="receipt" maxlength="160" required />
            </div>
            <div v-else class="space-y-2">
              <Label for="funding-reason">{{ $t('wallet.reason') }}</Label>
              <Input id="funding-reason" v-model="reason" maxlength="300" required />
            </div>
          </template>
          <Button v-if="preview" type="button" variant="outline" :disabled="saving" @click="preview = undefined">{{ $t('wallet.edit') }}</Button>
          <Button type="submit" :disabled="saving">{{ $t(preview ? 'wallet.confirm' : 'wallet.preview') }}</Button>
        </form>
      </DialogContent>
    </Dialog>
  </div>
</template>
