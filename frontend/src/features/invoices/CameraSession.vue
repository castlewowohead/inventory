<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { errorMessage } from '../../shared/api'
import { isCancelledPick, pickPhotos, type PickedFile } from '../../shared/platform/filePicker'
import { registerLeaveGuard } from '../../shared/platform/leaveGuard'
import { t } from '../../shared/i18n'

const emit = defineEmits<{ finish: [files: PickedFile[]] }>()
const files = ref<PickedFile[]>([])
const state = ref<'opening' | 'live' | 'capturing' | 'review' | 'unavailable'>('opening')
const message = ref('')
const previewUrl = ref('')
let stream: MediaStream | null = null
let video: HTMLVideoElement | null = null
let pending: File | null = null
let opening = 0
let shotNumber = 0
let closed = false

function stopStream() {
  stream?.getTracks().forEach((track) => track.stop())
  stream = null
  if (video) { video.srcObject = null; video.remove(); video = null }
}
function clearPending() {
  pending = null
  if (previewUrl.value) URL.revokeObjectURL(previewUrl.value)
  previewUrl.value = ''
}
async function openCamera() {
  const attempt = ++opening
  state.value = 'opening'
  message.value = ''
  if (!navigator.mediaDevices?.getUserMedia) {
    state.value = 'unavailable'
    message.value = !window.isSecureContext
      ? t('invoices.camera.insecure')
      : t('invoices.camera.unsupported')
    return
  }
  try {
    const acquired = await navigator.mediaDevices.getUserMedia({ audio: false, video: { facingMode: { ideal: 'environment' } } })
    if (closed || attempt !== opening) { acquired.getTracks().forEach((track) => track.stop()); return }
    stream = acquired
    acquired.getVideoTracks().forEach((track) => {
      track.addEventListener('ended', () => {
        if (closed || stream !== acquired) return
        stopStream()
        state.value = 'unavailable'
        message.value = t('invoices.camera.ended')
      }, { once: true })
    })
    video = document.createElement('video')
    video.autoplay = true
    video.muted = true
    video.playsInline = true
    video.setAttribute('aria-label', t('invoices.camera.liveLabel'))
    video.srcObject = acquired
    document.getElementById('inventory-camera-live')?.appendChild(video)
    await video.play()
    state.value = 'live'
  } catch (reason) {
    stopStream()
    if (closed) return
    state.value = 'unavailable'
    const name = reason instanceof DOMException ? reason.name : ''
    message.value = name === 'NotAllowedError' || name === 'PermissionDeniedError'
      ? t('invoices.camera.denied')
      : t('invoices.camera.failed')
  }
}
function takePhoto() {
  if (state.value !== 'live' || !video || !video.videoWidth || !video.videoHeight) return
  const scale = Math.min(1, 2560 / Math.max(video.videoWidth, video.videoHeight))
  const canvas = document.createElement('canvas')
  canvas.width = Math.round(video.videoWidth * scale)
  canvas.height = Math.round(video.videoHeight * scale)
  const context = canvas.getContext('2d')
  if (!context) { message.value = t('invoices.camera.shotFailed'); return }
  context.drawImage(video, 0, 0, canvas.width, canvas.height)
  state.value = 'capturing'
  canvas.toBlob((blob) => {
    if (closed || state.value !== 'capturing') return
    if (!blob) { state.value = 'live'; message.value = t('invoices.camera.shotFailed'); return }
    const stamp = new Date().toISOString().replace(/[-:TZ.]/g, '').slice(0, 14)
    pending = new File([blob], `photo-${stamp}-${++shotNumber}.jpg`, { type: 'image/jpeg' })
    previewUrl.value = URL.createObjectURL(pending)
    state.value = 'review'
    message.value = ''
  }, 'image/jpeg', 0.9)
}
function keepAndContinue() {
  if (!pending || state.value !== 'review') return
  files.value.push({ name: pending.name, size: pending.size, contentType: pending.type, source: pending })
  clearPending()
  state.value = 'live'
}
function finish() {
  ++opening
  closed = true
  clearPending()
  stopStream()
  emit('finish', files.value)
}
function useSystemCamera() {
  message.value = ''
  // The native picker must be called directly from this click gesture.
  pickPhotos('camera', 1).then((picked) => { files.value.push(...picked) })
    .catch((reason) => { if (!isCancelledPick(reason)) message.value = errorMessage(reason) })
}
const stopGuard = registerLeaveGuard(
  () => files.value.length || pending ? t('invoices.camera.leaveGuard') : null,
  () => { files.value = []; clearPending() }
)
onMounted(() => { void openCamera() })
onUnmounted(() => { closed = true; ++opening; stopGuard(); clearPending(); stopStream() })
</script>

<template>
  <view class="camera-session" role="dialog" aria-modal="true" :aria-label="t('invoices.camera.dialog')">
    <view class="camera-head">
      <text>{{ t('invoices.camera.head', { n: files.length }) }}</text>
      <button v-if="state !== 'review'" class="camera-exit" :aria-label="t('invoices.camera.exitLabel')" @click="finish">{{ t('invoices.camera.exit') }}</button>
    </view>
    <view class="camera-frame">
      <view id="inventory-camera-live" class="camera-live" :class="{ hidden: state !== 'live' }"></view>
      <img v-if="state === 'review'" class="camera-preview" :src="previewUrl" :alt="t('invoices.camera.previewAlt')" />
      <view v-if="state === 'opening' || state === 'capturing'" class="camera-placeholder" role="status">{{ t(state === 'opening' ? 'invoices.camera.opening' : 'invoices.camera.capturing') }}</view>
      <view v-if="state === 'unavailable'" class="camera-placeholder" role="alert">{{ message }}</view>
    </view>
    <view class="camera-controls">
      <text v-if="state === 'live'" class="camera-hint">{{ t('invoices.camera.hintLive') }}</text>
      <button v-if="state === 'live'" class="camera-shutter" :aria-label="t('invoices.camera.shutterLabel')" @click="takePhoto"><span></span></button>
      <template v-else-if="state === 'review'">
        <text class="camera-hint">{{ t('invoices.camera.hintReview') }}</text>
        <view class="camera-confirm">
          <button :aria-label="t('invoices.camera.discardLabel')" @click="finish">×<text>{{ t('invoices.camera.discard') }}</text></button>
          <button :aria-label="t('invoices.camera.keepLabel')" @click="keepAndContinue">✓<text>{{ t('invoices.camera.keep') }}</text></button>
        </view>
      </template>
      <template v-else-if="state === 'unavailable'">
        <button class="ui-button secondary" @click="openCamera">{{ t('invoices.camera.retryInApp') }}</button>
        <button class="ui-button" @click="useSystemCamera">{{ t(files.length ? 'invoices.camera.deviceAgain' : 'invoices.camera.deviceFirst') }}</button>
      </template>
      <text v-if="message && state !== 'unavailable'" class="camera-error" role="alert">{{ message }}</text>
      <text v-if="files.length" class="camera-saved" role="status">{{ t('invoices.camera.saved', { n: files.length }) }}</text>
    </view>
  </view>
</template>

<style scoped>
.camera-session { position: fixed; z-index: 30; inset: 0; display: flex; flex-direction: column; background: #111; color: #fff; padding-bottom: env(safe-area-inset-bottom); }
.camera-head { display: flex; align-items: center; justify-content: space-between; gap: 16px; min-height: 56px; padding: 8px 16px; font-size: 16px; }
.camera-exit { flex: none; min-height: 44px; padding: 8px 12px; border: 0; background: transparent; color: #fff; font-size: 16px; }
.camera-frame { position: relative; flex: 1; min-height: 0; display: grid; place-items: center; overflow: hidden; }
.camera-live, .camera-preview { width: 100%; height: 100%; object-fit: contain; }
.camera-live :deep(video) { width: 100%; height: 100%; object-fit: contain; }
.camera-live.hidden { position: absolute; visibility: hidden; }
.camera-placeholder { max-width: 32rem; padding: 24px; color: #fff; text-align: center; font-size: 16px; line-height: 1.5; }
.camera-controls { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 12px; min-height: 150px; padding: 12px 16px 24px; }
.camera-hint, .camera-saved { color: #ddd; font-size: 14px; text-align: center; }
.camera-shutter { display: grid; place-items: center; width: 76px; height: 76px; padding: 0; border: 3px solid #fff; border-radius: 50%; background: transparent; }
.camera-shutter span { display: block; width: 60px; height: 60px; border-radius: 50%; background: #fff; }
.camera-confirm { display: flex; justify-content: space-around; width: min(100%, 440px); }
.camera-confirm uni-button { display: flex; flex-direction: column; align-items: center; gap: 4px; min-width: 112px; min-height: 76px; margin: 0; padding: 0; border: 0; background: transparent; color: #fff; font-size: 44px; }
.camera-confirm uni-button::after { border: 0; }
.camera-confirm text { font-size: 14px; }
.camera-error { color: #ffb4a8; }
uni-button:focus-visible { outline: 3px solid #fff; outline-offset: 3px; }
</style>
