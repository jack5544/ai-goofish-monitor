<script setup lang="ts">
import type { WalletEntry } from '@/api/wallet'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
defineProps<{ entries: WalletEntry[] }>()
</script>

<template>
  <Table v-if="entries.length">
    <TableHeader><TableRow>
      <TableHead>{{ $t('wallet.source') }}</TableHead>
      <TableHead>{{ $t('wallet.amount') }}</TableHead>
      <TableHead>{{ $t('wallet.balanceAfter') }}</TableHead>
      <TableHead>{{ $t('wallet.time') }}</TableHead>
      <TableHead v-if="$slots.action">{{ $t('wallet.action') }}</TableHead>
    </TableRow></TableHeader>
    <TableBody><TableRow v-for="entry in entries" :key="entry.id">
      <TableCell>
        {{ $t('wallet.kinds.' + entry.kind) }}
        <span v-if="entry.receipt || entry.reason" class="block text-xs text-muted-foreground">{{ entry.receipt || entry.reason }}</span>
        <span v-if="entry.reversed_entry_id" class="block text-xs text-muted-foreground">{{ entry.reversed_entry_id }}</span>
      </TableCell>
      <TableCell class="tabular-nums whitespace-nowrap">¥{{ entry.amount }}</TableCell>
      <TableCell class="tabular-nums whitespace-nowrap">¥{{ entry.balance_after }}</TableCell>
      <TableCell class="whitespace-nowrap">{{ new Date(entry.created_at).toLocaleString() }}</TableCell>
      <TableCell v-if="$slots.action"><slot name="action" :entry="entry" /></TableCell>
    </TableRow></TableBody>
  </Table>
  <p v-else class="py-4 text-sm text-muted-foreground">{{ $t('wallet.noEntries') }}</p>
</template>
