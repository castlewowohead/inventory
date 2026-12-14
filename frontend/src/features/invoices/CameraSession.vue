<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { errorMessage } from '../../shared/api'
import { isCancelledPick, pickPhotos, type PickedFile } from '../../shared/platform/filePicker'
import { registerLeaveGuard } from '../../shared/platform/leaveGuard'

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
      ? '当前网址不是安全连接，无法打开应用内相机。请用 HTTPS 打开，或改用系统相机逐张拍摄。'
      : '此浏览器无法打开应用内相机。可改用系统相机，每拍一张后手动点“再拍一张”。'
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
        message.value = '相机已断开。可以重试应用内相机，或改用系统相机。'
      }, { once: true })
    })
    video = document.createElement('video')
    video.autoplay = true
    video.muted = true
    video.playsInline = true
    video.setAttribute('aria-label', '相机实时预览')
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
      ? '相机权限未开启。请在浏览器中允许相机，或改用系统相机。'
      : '应用内相机无法启动。请检查相机是否被其他应用占用，或改用系统相机。'
  }
}
function takePhoto() {
  if (state.value !== 'live' || !video || !video.videoWidth || !video.videoHeight) return
  const scale = Math.min(1, 2560 / Math.max(video.videoWidth, video.videoHeight))
  const canvas = document.createElement('canvas')
  canvas.width = Math.round(video.videoWidth * scale)
  canvas.height = Math.round(video.videoHeight * scale)
  const context = canvas.getContext('2d')
  if (!context) { message.value = '拍照失败，请重试。'; return }
  context.drawImage(video, 0, 0, canvas.width, canvas.height)
  state.value = 'capturing'
  canvas.toBlob((blob) => {
    if (closed || state.value !== 'capturing') return
    if (!blob) { state.value = 'live'; message.value = '拍照失败，请重试。'; return }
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
  () => files.value.length || pending ? '已拍的照片还在本机，结束拍照后才会上传。离开会丢失这些照片。' : null,
  () => { files.value = []; clearPending() }
)
onMounted(() => { void openCamera() })
onUnmounted(() => { closed = true; ++opening; stopGuard(); clearPending(); stopStream() })
</script>

<template>
  <view class="camera-session" role="dialog" aria-modal="true" aria-label="连续拍照">
    <view class="camera-head">
      <text>拍照 · 已留 {{ files.length }} 张</text>
      <button v-if="state !== 'review'" class="camera-exit" aria-label="结束拍照" @click="finish">× 结束</button>
    </view>
    <view class="camera-frame">
      <view id="inventory-camera-live" class="camera-live" :class="{ hidden: state !== 'live' }"></view>
      <img v-if="state === 'review'" class="camera-preview" :src="previewUrl" alt="刚拍的照片，尚未保存" />
      <view v-if="state === 'opening' || state === 'capturing'" class="camera-placeholder" role="status">{{ state === 'opening' ? '正在打开相机…' : '正在生成照片…' }}</view>
      <view v-if="state === 'unavailable'" class="camera-placeholder" role="alert">{{ message }}</view>
    </view>
    <view class="camera-controls">
      <text v-if="state === 'live'" class="camera-hint">拍摄后核对照片</text>
      <button v-if="state === 'live'" class="camera-shutter" aria-label="拍摄照片" @click="takePhoto"><span></span></button>
      <template v-else-if="state === 'review'">
        <text class="camera-hint">本张尚未保存</text>
        <view class="camera-confirm">
          <button aria-label="丢弃本张并结束拍照" @click="finish">×<text>结束</text></button>
          <button aria-label="保留本张并继续拍照" @click="keepAndContinue">✓<text>保留并继续拍</text></button>
        </view>
      </template>
      <template v-else-if="state === 'unavailable'">
        <button class="ui-button secondary" @click="openCamera">重试应用内相机</button>
        <button class="ui-button" @click="useSystemCamera">{{ files.length ? '再拍一张（系统相机）' : '使用系统相机' }}</button>
      </template>
      <text v-if="message && state !== 'unavailable'" class="camera-error" role="alert">{{ message }}</text>
      <text v-if="files.length" class="camera-saved" role="status">已留 {{ files.length }} 张；结束后一起上传</text>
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
