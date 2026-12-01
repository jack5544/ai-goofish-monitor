<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { walletApi, type Wallet } from '@/api/wallet'
import WalletLedger from '@/components/billing/WalletLedger.vue'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'

const wallet = ref<Wallet>()
const offset = ref(0)
const busy = ref(false)
const error = ref('')
async function load(next = offset.value) {
  busy.value = true
  error.value = ''
  try { wallet.value = await walletApi.own(next); offset.value = next }
  catch (cause) { error.value = (cause as Error).message }
  finally { busy.value = false }
}
onMounted(() => load())
</script>

<template>
  <Card>
    <CardHeader>
      <CardTitle>{{ $t('wallet.title') }}</CardTitle>
      <CardDescription>{{ $t('wallet.contact') }}</CardDescription>
    </CardHeader>
    <CardContent class="space-y-4">
      <p v-if="busy" role="status">{{ $t('wallet.loading') }}</p>
      <p v-if="error" role="alert" class="text-destructive">{{ error }} <Button variant="outline" @click="load()">{{ $t('wallet.retry') }}</Button></p>
      <template v-if="wallet">
        <p class="font-semibold tabular-nums">{{ $t('wallet.available') }} <span class="text-2xl">¥{{ wallet.available }}</span></p>
        <p class="text-sm text-muted-foreground tabular-nums">
          {{ $t('wallet.balance') }} ¥{{ wallet.balance }} · {{ $t('wallet.held') }} ¥{{ wallet.held }}
          <span>（{{ $t('wallet.pending') }} ¥{{ wallet.pending }}）</span>
        </p>
        <p v-if="wallet.registration_gift === 'exhausted'" class="text-sm text-muted-foreground">{{ $t('wallet.exhausted') }}</p>
        <WalletLedger :entries="wallet.entries" />
        <div class="flex gap-2">
          <Button variant="outline" :disabled="busy || offset === 0" @click="load(offset - 50)">{{ $t('wallet.previous') }}</Button>
          <Button variant="outline" :disabled="busy || wallet.entries.length < 50" @click="load(offset + 50)">{{ $t('wallet.next') }}</Button>
        </div>
      </template>
    </CardContent>
  </Card>
</template>
