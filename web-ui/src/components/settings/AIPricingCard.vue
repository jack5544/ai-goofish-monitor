<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getAiPricing, saveAiPricing } from '@/api/settings'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'

const props = defineProps<{ revision: number; disabled: boolean }>()
const { t } = useI18n()
const fields = ['input_rate', 'output_rate', 'cached_rate', 'image_rate'] as const
const rates = ref<Record<(typeof fields)[number], string>>({ input_rate: '', output_rate: '', cached_rate: '', image_rate: '' })
const inputBound = ref('')
const card = ref<Awaited<ReturnType<typeof getAiPricing>>['pricing']>(null)
const target = ref<Awaited<ReturnType<typeof getAiPricing>>['target']>(null)
const error = ref('')
const busy = ref(false)
const done = ref(false)
let loadId = 0

async function load() {
  const id = ++loadId
  busy.value = true
  target.value = null
  done.value = false
  error.value = ''
  try {
    const result = await getAiPricing()
    if (id !== loadId) return
    card.value = result.pricing
    target.value = result.target
    inputBound.value = result.pricing?.input_token_bound?.toString() ?? ''
    for (const field of fields) rates.value[field] = result.pricing?.[field] ?? ''
  } catch (cause) {
    if (id === loadId) error.value = (cause as Error).message
  } finally {
    if (id === loadId) busy.value = false
  }
}
watch(() => props.revision, load, { immediate: true })

async function save() {
  if (busy.value || props.disabled || !target.value) return
  const id = loadId
  error.value = ''
  done.value = false
  busy.value = true
  try {
    const result = await saveAiPricing({
      target: target.value.token,
      input_rate: rates.value.input_rate.trim(),
      output_rate: rates.value.output_rate.trim(),
      cached_rate: rates.value.cached_rate?.trim() || null,
      image_rate: rates.value.image_rate?.trim() || null,
      input_token_bound: inputBound.value ? Number(inputBound.value) : null,
    })
    if (id === loadId) {
      card.value = result.pricing
      done.value = true
    }
  } catch (cause) {
    if (id === loadId) error.value = (cause as Error).message
  } finally {
    if (id === loadId) busy.value = false
  }
}
</script>

<template>
  <Card class="mt-4">
    <CardHeader>
      <CardTitle>{{ t('settings.pricing.title') }}</CardTitle>
      <CardDescription>{{ t('settings.pricing.hint') }}</CardDescription>
    </CardHeader>
    <CardContent>
      <form class="space-y-4" @submit.prevent="save">
        <div class="grid gap-4 sm:grid-cols-2">
          <div v-for="(field, index) in fields" :key="field" class="grid gap-2">
            <Label :for="field">{{ t('settings.pricing.' + field) }}</Label>
            <Input :id="field" v-model="rates[field]" inputmode="decimal" maxlength="16" :disabled="busy || disabled" :required="index < 2" />
          </div>
        </div>
        <div class="grid gap-2">
          <Label for="input-token-bound">{{ t('settings.pricing.inputBound') }}</Label>
          <Input id="input-token-bound" v-model="inputBound" inputmode="numeric" pattern="[0-9]+" maxlength="13" :disabled="busy || disabled" />
          <p class="text-sm text-muted-foreground">{{ t('settings.pricing.inputBoundHint') }}</p>
        </div>
        <p v-if="target" class="break-all text-sm text-muted-foreground">{{ target.provider_host }} · {{ target.model }}<span v-if="card"> · {{ t('settings.pricing.version', { id: card.id }) }}</span></p>
        <p v-if="done" role="status" class="text-sm">{{ t('settings.pricing.saved') }}</p>
        <p v-if="error" role="alert" class="text-sm text-destructive">{{ error }}</p>
        <Button v-if="error" class="mr-2" :disabled="busy" type="button" variant="outline" @click="load">{{ t('wallet.retry') }}</Button>
        <Button :disabled="busy || disabled || !target" type="submit">{{ t('settings.pricing.save') }}</Button>
      </form>
    </CardContent>
  </Card>
</template>
