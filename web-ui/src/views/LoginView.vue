<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { useAuth } from '@/composables/useAuth'
import LocaleToggle from '@/components/layout/LocaleToggle.vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '@/components/ui/card'
import { useI18n } from 'vue-i18n'

const username = ref('')
const password = ref('')
const isLoading = ref(false)
const error = ref('')
const registrationEnabled = ref(false)
const registering = ref(false)
const codeSent = ref(false)
const verificationCode = ref('')
const notice = ref('')

const { login } = useAuth()
const router = useRouter()
const route = useRoute()
const { t } = useI18n()

onMounted(async () => {
  try {
    const response = await fetch('/auth/registration')
    if (response.ok) registrationEnabled.value = (await response.json()).enabled === true
  } catch {
    registrationEnabled.value = false
  }
})

function toggleRegistration() {
  registering.value = !registering.value
  codeSent.value = false
  verificationCode.value = ''
  password.value = ''
  error.value = ''
  notice.value = ''
}

async function handleRegistration() {
  const verify = codeSent.value
  isLoading.value = true
  error.value = ''
  try {
    const response = await fetch(verify ? '/auth/register/verify' : '/auth/register', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(verify
        ? { email: username.value, code: verificationCode.value.trim(), password: password.value }
        : { email: username.value }),
    })
    if (!response.ok) {
      error.value = t(verify ? 'login.signup.invalidCode' : 'login.signup.sendFailed')
      return
    }
    if (verify) {
      const outcome = await response.json()
      toggleRegistration()
      notice.value = t(outcome.registration_gift === 'granted'
        ? 'wallet.granted' : 'wallet.verifiedExhausted')
    } else {
      codeSent.value = true
      notice.value = t('login.signup.checkInbox')
    }
  } catch {
    error.value = t('login.errors.unexpected')
  } finally {
    isLoading.value = false
  }
}

async function submitForm() {
  if (registering.value) await handleRegistration()
  else await handleLogin()
}

async function handleLogin() {
  if (!username.value || !password.value) {
    error.value = t('login.errors.missingCredentials')
    return
  }

  isLoading.value = true
  error.value = ''

  try {
    const success = await login(username.value, password.value)
    if (success) {
      const redirectPath = (route.query.redirect as string) || '/'
      router.push(redirectPath)
    } else {
      error.value = t('login.errors.invalidCredentials')
    }
  } catch (e) {
    error.value = t('login.errors.unexpected')
  } finally {
    isLoading.value = false
  }
}
</script>

<template>
  <div class="relative flex min-h-screen items-center justify-center overflow-hidden bg-slate-100 px-4">
    <div aria-hidden="true" class="absolute inset-0">
      <div class="absolute left-[-10%] top-[-10%] h-72 w-72 rounded-full bg-primary/10 blur-3xl"></div>
      <div class="absolute bottom-[-10%] right-[-5%] h-72 w-72 rounded-full bg-blue-300/10 blur-3xl"></div>
    </div>
    <div class="absolute right-6 top-6">
      <LocaleToggle />
    </div>
    <Card class="app-surface relative z-10 w-full max-w-md border-none">
      <CardHeader>
        <CardTitle class="text-2xl text-center">{{ t(registering ? 'login.signup.title' : 'login.title') }}</CardTitle>
        <CardDescription class="text-center">
          {{ t(registering ? 'login.signup.description' : 'login.description') }}
        </CardDescription>
      </CardHeader>
      <form @submit.prevent="submitForm">
        <CardContent class="grid gap-4">
          <div class="grid gap-2">
            <Label for="username">{{ t(registering ? 'login.signup.email' : 'login.username') }}</Label>
            <Input id="username" :type="registering ? 'email' : 'text'" v-model="username"
              :readonly="registering && codeSent" autocomplete="username" required />
          </div>
          <div v-if="registering && codeSent" class="grid gap-2">
            <Label for="verification-code">{{ t('login.signup.code') }}</Label>
            <Input id="verification-code" v-model="verificationCode" autocomplete="one-time-code" required />
          </div>
          <div v-if="!registering || codeSent" class="grid gap-2">
            <Label for="password">{{ t('login.password') }}</Label>
            <Input id="password" type="password" v-model="password"
              :autocomplete="registering ? 'new-password' : 'current-password'"
              :minlength="registering ? 12 : undefined" required />
          </div>
          <p v-if="notice" class="text-sm text-muted-foreground" role="status">{{ notice }}</p>
          <div v-if="error" class="text-sm font-medium text-red-500" role="alert">
            {{ error }}
          </div>
        </CardContent>
        <CardFooter class="flex flex-col gap-2">
          <Button class="w-full" type="submit" :disabled="isLoading" :aria-busy="isLoading">
            {{ t(isLoading ? 'login.submitting' : registering
              ? (codeSent ? 'login.signup.verify' : 'login.signup.send') : 'login.submit') }}
          </Button>
          <Button v-if="registrationEnabled" type="button" variant="ghost"
            :disabled="isLoading" @click="toggleRegistration">
            {{ t(registering ? 'login.signup.back' : 'login.signup.title') }}
          </Button>
        </CardFooter>
      </form>
    </Card>
  </div>
</template>
