<script setup lang="ts">
/**
 * 识别结果：一张单据的所有行，一屏看完。
 *
 * 这是审核页的主角，F12 之后的重排把它放在最前面。原来这里只有一列
 * 「第 N 行 · 描述」，识别出来的数量/单价/金额**一个都看不见**——它们躺在每行
 * 展开后的草稿表单和更下面的「原文整行」里。老板上传完一张读得完全正确的单据，
 * 第一眼看到的是单据头、识别任务、行状态、对账四张卡片，唯独没有识别结果。
 *
 * 所以这里直接把值摆出来：认出来的照原样显示，没认出来的用橙色「待填」占位，
 * 绝不显示 0（0 在这个产品里是「赠品 / 0 元行」的确定含义）。模型读出来的值带
 * 虚线下划线，提醒「这是机器读的，核一眼」——它与人填过的值在显示上必须分开，
 * 否则「两个模型一致地读错」就会被当成已核实的事实。
 */
import { computed, ref, watch } from 'vue'
import type { Invoice, InvoiceLine } from '../../shared/api'
import { t, type DictKey } from '../../shared/i18n'

const props = defineProps<{
  invoice: Invoice
  selectedLineId: number | null
  narrow: boolean
  canManage: boolean
  addingLine: boolean
  needsAttentionCount: number
}>()
const emit = defineEmits<{ select: [line: InvoiceLine]; addLine: [] }>()
const showRemoved = ref(false)
watch(() => props.invoice.reconciliation.skipped_count, (next, previous) => {
  if (next > previous) showRemoved.value = false
})

const statusLabel: Record<InvoiceLine['status'], DictKey> = {
  pending: 'invoices.lineTable.statusPending',
  confirmed: 'invoices.lineTable.statusConfirmed',
  skipped: 'invoices.lineTable.statusSkipped',
}

/** 一个格子：显示什么、是不是还空着。 */
interface Cell { text: string; empty: boolean }

function cell(value: string | null): Cell {
  if (value === null || value === '') return { text: t('invoices.lineTable.cellBlank'), empty: true }
  return { text: value, empty: false }
}

interface Row {
  line: InvoiceLine
  description: Cell
  quantity: Cell
  unit: Cell
  unitPrice: Cell
  amount: Cell
  showCalculation: boolean
}

const rows = computed<Row[]>(() => props.invoice.lines.filter((line) => showRemoved.value || line.status !== 'skipped').map((line) => ({
  line,
  description: line.description ? cell(line.description) : { text: t('invoices.lineTable.noDescription'), empty: true },
  quantity: cell(line.quantity),
  unit: cell(line.purchase_unit),
  unitPrice: cell(line.unit_price),
  amount: cell(line.line_amount),
  showCalculation: Boolean(line.quantity && line.purchase_unit && line.unit_price && line.line_amount)
})))

interface DisplayEntry { key: string; row: Row }

const byOriginal = (a: Row, b: Row) => a.line.line_no - b.line.line_no

/**
 * 行永远按**原件上的顺序**排，这一页没有第二种排法（2026-12-15）。
 *
 * 这里原来还有一套「按食材类型排序」：一个 `order` 状态、一个切换按钮，以及
 * 把行按「类别 → 食材」两层分组、加标题、缩进 36px 的整套渲染。整块删掉的理由是
 * **这一页上不出现食材**（2026-12-06，U13）——给描述挑食材已经搬到入库前那一页
 * 统一问一次，所以这一页按食材分组，分的是一个人在这里根本看不见也改不了的东西；
 * 而员工在这一页做的唯一一件事就是拿屏幕比着原件一行行核，换一种顺序只会让他对不上行。
 */
const displayEntries = computed<DisplayEntry[]>(() =>
  [...rows.value].sort(byOriginal).map((row) => ({ key: `line-${row.line.id}`, row })))

const counts = computed(() => props.invoice.reconciliation)
const handwritten = computed(() => props.invoice.recognition.raw_document_fields?.doc_class === 'handwritten_scan')
function automaticReason(line: InvoiceLine): string {
  if (line.food_item?.id !== line.food_item_match?.food_item_id) return ''
  switch (line.food_item_match?.reason) {
    case 'description_exact': return t('invoices.lineTable.reasonDescription')
    case 'keyword_exact': return t('invoices.lineTable.reasonKeyword')
    case 'keyword_created': return t('invoices.lineTable.reasonCreated')
    default: return ''
  }
}
</script>

<template>
  <view class="ui-card section" role="region" :aria-label="t('invoices.lineTable.region')">
    <view class="section-heading">
      <text class="section-title" role="heading" aria-level="2">{{ t('invoices.lineTable.title') }}</text>
      <view class="heading-actions">
        <button v-if="canManage" class="ui-button secondary" :disabled="addingLine" @click="emit('addLine')">
          {{ addingLine ? t('invoices.lineTable.adding') : t('invoices.lineTable.addLine') }}
        </button>
      </view>
    </view>

    <view class="counts-row">
      <text class="counts" role="status" aria-live="polite">
        {{ t('invoices.lineTable.counts', { total: counts.line_count, attention: needsAttentionCount, confirmed: counts.confirmed_count }) }}
      </text>
      <button v-if="counts.skipped_count" class="removed-toggle" :aria-expanded="showRemoved" @click="showRemoved = !showRemoved">
        {{ showRemoved ? t('invoices.lineTable.hideSkipped') : t('invoices.lineTable.showSkipped', { n: counts.skipped_count }) }}
      </button>
    </view>

    <template v-if="rows.length">
      <template v-for="entry in displayEntries" :key="entry.key">
      <view
        class="line-wrap"
        :class="{ active: selectedLineId === entry.row.line.id, [entry.row.line.status]: true }">
        <button
          class="line"
          :aria-expanded="selectedLineId === entry.row.line.id"
          @click="emit('select', entry.row.line)">
          <view class="line-top">
            <text class="no">{{ entry.row.line.line_no }}</text>
            <text class="desc" :class="{ empty: entry.row.description.empty }">{{ entry.row.description.text }}</text>
            <text class="state">{{ t(statusLabel[entry.row.line.status]) }}</text>
            <text class="chevron" aria-hidden="true">{{ selectedLineId === entry.row.line.id ? '▲' : '▼' }}</text>
          </view>
          <view
            v-if="entry.row.showCalculation || entry.row.line.line_kind === 'adjustment' || automaticReason(entry.row.line) || entry.row.line.food_item?.needs_review || (!entry.row.line.food_item && entry.row.line.food_item_match?.reason === 'needs_base_unit') || (!entry.row.line.food_item && handwritten) || entry.row.line.amount_check?.status === 'mismatch'"
            class="line-figures">
            <template v-if="entry.row.showCalculation">
              <text>{{ entry.row.quantity.text }}</text>
              <text class="unit">· {{ entry.row.unit.text }}</text>
              <text class="sep">×</text>
              <text>{{ entry.row.unitPrice.text }}</text>
              <text class="sep">=</text>
              <text class="amount">{{ entry.row.amount.text }}</text>
            </template>
            <!-- 只剩「调整项」这一个标记：它说的是**这一行不是进货行**（运费、折让），
                 不是食材。行上原来还写「食材 X」，U13 之后这一页不该出现食材，删掉了。 -->
            <text v-if="entry.row.line.line_kind === 'adjustment'" class="food">{{ entry.row.showCalculation ? '· ' : '' }}{{ t('invoices.lineTable.adjustment') }}</text>
            <!-- ⚠️ 算术对不上要在**合着的那一行上**就看得见（2026-12-07）：
                 入库是整张单据最后那一下，没人会为了找问题把每一行都展开一遍。 -->
            <text v-if="entry.row.line.status === 'pending' && entry.row.line.amount_check?.status === 'mismatch'"
              class="review-badge">{{ t('invoices.lineTable.amountMismatch') }}</text>
            <text v-if="automaticReason(entry.row.line)" class="source-badge">{{ automaticReason(entry.row.line) }}</text>
            <text v-if="entry.row.line.food_item?.needs_review" class="review-badge">{{ t('invoices.lineTable.needsReview') }}</text>
            <text v-if="!entry.row.line.food_item && entry.row.line.food_item_match?.reason === 'needs_base_unit'" class="source-badge">{{ t('invoices.lineTable.needsUnit') }}</text>
            <text v-if="!entry.row.line.food_item && handwritten" class="source-badge">{{ t('invoices.lineTable.handwritten') }}</text>
          </view>
        </button>
        <view v-if="selectedLineId === entry.row.line.id" class="line-body">
          <slot name="editor" :line="entry.row.line" />
          <button class="collapse" @click="emit('select', entry.row.line)">{{ t('invoices.lineTable.collapse', { n: entry.row.line.line_no }) }}</button>
        </view>
      </view>
      </template>

    </template>
    <text v-else class="muted">{{ t('invoices.lineTable.empty') }}</text>
  </view>
</template>

<style scoped>
.section { padding: 16px; display: flex; flex-direction: column; gap: 10px; }
.section-heading { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; }
.heading-actions { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 8px; }
.section-title { font-size: 17px; font-weight: 700; }
.counts { color: var(--muted); font-size: 14px; }
.counts-row { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px 12px; }
.removed-toggle { width: auto; min-height: 44px; margin: 0; padding: 4px 0; border: 0; background: transparent; color: var(--green); font-size: 14px; cursor: pointer; }
.removed-toggle::after { border: 0; }
/* 一行 = 可点的摘要头 + 展开后的草稿表单，边框画在外层，于是展开的表单看起来
   就长在这一行里，而不是飘在下面的另一张卡。 */
.line-wrap { border: 1px solid var(--line); border-radius: 8px; overflow: hidden; }
.line-wrap + .line-wrap { margin-top: 6px; }
.line-wrap.active { border-color: var(--green); }
.line-wrap.skipped { opacity: .7; }
.line {
  display: flex; flex-direction: column; gap: 4px; width: 100%; min-height: 48px; margin: 0; padding: 10px 12px;
  border: 0; border-radius: 0; background: transparent;
  font-size: 15px; text-align: left; line-height: 1.4; cursor: pointer;
}
.line::after { border: 0; }
.line-wrap.active .line { background: #f1f7f3; }
.line-body { padding: 0 12px 12px; border-top: 1px solid var(--line); }
.collapse {
  display: block; width: 100%; min-height: 44px; margin: 10px 0 0; padding: 10px;
  border: 1px solid var(--line); border-radius: 8px; background: transparent;
  color: var(--green); font-size: 14px; cursor: pointer;
}
.collapse::after { border: 0; }
.chevron { flex: none; color: var(--muted); font-size: 14px; }
.line-top { display: flex; align-items: baseline; gap: 8px; width: 100%; }
.no { flex: none; min-width: 16px; color: var(--muted); font-size: 14px; }
.desc { flex: 1 1 auto; min-width: 0; font-weight: 600; overflow-wrap: break-word; }
.state { flex: none; color: var(--muted); font-size: 14px; }
.line-wrap.confirmed .state { color: var(--green); font-weight: 600; }
.line-figures {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px;
  padding-left: 24px; color: var(--ink); font-size: 14px;
}
.amount { font-weight: 600; }
.unit { color: var(--muted); }
.food { color: var(--muted); }
.source-badge, .review-badge { padding: 2px 6px; border-radius: 4px; background: #edf3eb; color: #155c3f; font-size: 14px; }
.review-badge { background: #fff0d9; color: #704007; font-weight: 700; }
.sep { color: var(--muted); }
.empty { color: var(--warning); font-style: italic; }
</style>
