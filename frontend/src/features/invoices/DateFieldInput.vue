<script setup lang="ts">
/**
 * A date typed into a fixed shape: `年 - 月 - 日`, with the dashes already there.
 *
 * It replaces the plain `YYYY-MM-DD` text box, which made the user responsible
 * for the separators and silently rejected `2026/6/3` or `6-3-2026`
 * (`docs/multifiles.md` 第 11 节 ②). Here each part is its own box, so there is
 * nothing to format and nothing to get wrong about the order.
 *
 * ⚠️ It emits an ISO date **only when all three boxes are filled**, and `''`
 * otherwise. The caller keeps its own validity check: an empty string is "not
 * finished", not "invalid", and the caller's button stays disabled either way.
 * `2026-02-31` is still the caller's to reject — this control only fixes shape.
 */
import { computed, ref, watch } from 'vue'
import { t } from '../../shared/i18n'

const props = withDefaults(defineProps<{
  modelValue: string
  disabled?: boolean
  label?: string
}>(), { disabled: false, label: '' })
/** 没传 `label` 时用「日期」，但那个默认值得跟着界面语言走，所以不写在 `withDefaults` 里。 */
const fieldLabel = computed(() => props.label || t('invoices.dateField.label'))
const emit = defineEmits<{ 'update:modelValue': [value: string] }>()

const year = ref('')
const month = ref('')
const day = ref('')
/** Which box the next keystroke should land in, after one fills up. */
const focused = ref<'year' | 'month' | 'day' | null>(null)
const problem = computed(() => {
  if (!year.value || !month.value || !day.value) return ''
  if (year.value.length !== 4) return t('invoices.dateField.badYear')
  const y = Number(year.value)
  const m = Number(month.value)
  const d = Number(day.value)
  if (m < 1 || m > 12) return t('invoices.dateField.badMonth')
  const leap = y % 4 === 0 && (y % 100 !== 0 || y % 400 === 0)
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
  return d < 1 || d > days[m - 1] ? t('invoices.dateField.badDay') : ''
})

function split(value: string) {
  const match = /^(\d{0,4})-?(\d{0,2})-?(\d{0,2})$/.exec(value ?? '')
  year.value = match?.[1] ?? ''
  month.value = match?.[2] ?? ''
  day.value = match?.[3] ?? ''
}
split(props.modelValue)
watch(() => props.modelValue, (value) => {
  if (value !== join()) split(value)
})

function join(): string {
  if (!year.value || !month.value || !day.value) return ''
  return `${year.value.padStart(4, '0')}-${month.value.padStart(2, '0')}-${day.value.padStart(2, '0')}`
}

/** uni-app H5 puts the text on `detail`; a plain DOM event has it on `target`. */
function typed(event: Event): string {
  const detail = (event as Event & { detail?: { value?: string } }).detail
  return detail?.value ?? (event.target as HTMLInputElement | null)?.value ?? ''
}

/** Digits only: a pasted `2026/06/03` fills the three boxes instead of failing. */
function edit(part: 'year' | 'month' | 'day', event: Event) {
  const size = part === 'year' ? 4 : 2
  const raw = typed(event)
  const digits = raw.replace(/\D/g, '')
  const full = /^\s*(\d{4})\D+(\d{1,2})\D+(\d{1,2})\s*$/.exec(raw)
    ?? (digits.length === 8 ? /^(\d{4})(\d{2})(\d{2})$/.exec(digits) : null)
  if (full) {
    year.value = full[1]
    month.value = full[2]
    day.value = full[3]
    focused.value = null
    emit('update:modelValue', join())
    return
  }
  if (part === 'year') year.value = digits.slice(0, size)
  else if (part === 'month') month.value = digits.slice(0, size)
  else day.value = digits.slice(0, size)
  if (digits.length >= size) focused.value = part === 'year' ? 'month' : part === 'month' ? 'day' : null
  emit('update:modelValue', join())
}

/** `6` means June; pad on the way out so the value is always a real ISO date. */
function pad(part: 'month' | 'day') {
  const box = part === 'month' ? month : day
  if (box.value.length === 1) box.value = box.value.padStart(2, '0')
  emit('update:modelValue', join())
}
</script>

<!--
  ⚠️ 外面这一层 `.date-field-wrap` 不是装饰，**不要为了少一层把它去掉**。
  2026-12-15 这一轮给组件加了「日期不存在」那行错误提示之后，模板一度是**两个根节点**
  （`.date-field` 和 `.date-error` 并排）。Vue 对多根组件**不会**把外面传进来的 `class`
  落到任何一个根上，只在控制台丢一句 "Extraneous non-props attributes"，于是
  `IntakeOrganizer.vue` 补填面板上那句 `class="fix-date"` 被整个丢掉，
  `.fix-date :deep(.box)` 那三条放大样式（52px 高、20px 字、绿框）一条都没生效——
  年份格量出来 88px 而不是 108px，字 16px 而不是 20px。同时那行错误提示会变成
  `.fix-fill` 这个 flex 行里的独立一项，横着挤在输入格和「保存」中间，而不是在下面。
  单根把这两件事一起解决（2026-12-15 改动后 critique，B 组实测抓到）。
-->
<template>
  <view class="date-field-wrap">
    <view class="date-field" role="group" :aria-label="label">
      <input class="box year" type="text" inputmode="numeric" :value="year" :disabled="disabled"
        placeholder="YYYY" :focus="focused === 'year'" :aria-invalid="!!problem"
        :aria-label="t('invoices.dateField.year', { label: fieldLabel })" @input="edit('year', $event)" />
      <text class="dash" aria-hidden="true">-</text>
      <input class="box part" type="text" inputmode="numeric" :value="month" :disabled="disabled"
        placeholder="MM" :focus="focused === 'month'" :aria-invalid="!!problem"
        :aria-label="t('invoices.dateField.month', { label: fieldLabel })" @input="edit('month', $event)" @blur="pad('month')" />
      <text class="dash" aria-hidden="true">-</text>
      <input class="box part" type="text" inputmode="numeric" :value="day" :disabled="disabled"
        placeholder="DD" :focus="focused === 'day'" :aria-invalid="!!problem"
        :aria-label="t('invoices.dateField.day', { label: fieldLabel })" @input="edit('day', $event)" @blur="pad('day')" />
    </view>
    <text v-if="problem" class="date-error" role="alert">{{ problem }}</text>
  </view>
</template>

<style scoped>
/* 单根：格子一行，错误提示另起一行贴在下面。`align-items: flex-start` 让这一层
   不会被外面的 flex 行拉宽，宽度还是三个格子那么宽。 */
.date-field-wrap { display: flex; flex-direction: column; align-items: flex-start; }
.date-field { display: flex; align-items: center; gap: 6px; }
.box { min-height: 44px; padding: 8px 10px; border: 1px solid var(--line); border-radius: 8px; background: #fff; color: var(--ink); font-size: 16px; text-align: center; }
.box.year { width: 88px; }
.box.part { width: 62px; }
.dash { color: var(--muted); font-size: 18px; }
.date-error { display: block; margin-top: 4px; color: var(--error); font-size: 14px; }
</style>
