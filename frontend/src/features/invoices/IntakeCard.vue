<script setup lang="ts">
/**
 * One card on the organizing board (M10): a PDF/image page or a spreadsheet row.
 *
 * The card carries three visually separate things, and the separation is the
 * point (`docs/multifiles.md` section 4):
 *
 * - **已确认** — what a person decided. Solid chip.
 * - **建议** — a candidate and its basis. A date candidate has an explicit
 *   confirm button; the parent performs the same versioned move as drag/drop.
 * - **还缺什么 / 读到什么** — plain wording, so an empty supplier does not read
 *   as a failed one.
 *
 * The body opens the original; the grip drags. Frequently used actions stay
 * visible on the card, including 开始填表, 改日期, 改供应商 and 不是进货单.
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import type { IntakeItem } from '../../shared/api'
import { attachDragHandle } from '../../shared/platform/dragBoard'
import {
  cardLocation, decidedOf, formState, fullDateLabel, isDemoReading, isHandedOff, monthDayLabel,
  recognitionNote, suggestionsOf, yearLabel
} from './intakeBoard'
import { t } from '../../shared/i18n'

const props = defineProps<{
  item: IntakeItem
  selected: boolean
  confirmable: boolean
  proposedDate: boolean
  proposedSource: boolean
  proposedDateValue: string | null
  proposedSourceValue: string | null
  /** False on platforms without pointer dragging; the grip is then left out. */
  draggable: boolean
  compact?: boolean
  /**
   * Why this one card cannot start a form on its own, or `''` when it can.
   *
   * The card keeps its own 开始填表 (2026-11-24 feedback, 第 13 节 ⑤) so one
   * invoice does not need 勾选 → 找按钮 → 点. The parent owns the rule, because
   * only it knows which date/supplier group this card is being shown under.
   */
  startProblem: string
}>()
const emit = defineEmits<{
  toggle: []; preview: []; menu: []; drag: [event: unknown]; confirmDate: [date: string]
  /** Back into the draft this card is being filled in (第 11 节 ④). */
  resume: []
  /** Throw that draft away and come back to 已整理、还没开始填表 (第 11 节 ③). */
  withdraw: []
  /**
   * 已完成的单据重来一遍：清空它填过的数据，就地开一张新的空草稿（第 20 节）。
   *
   * ⚠️ 与 `withdraw` 的差别是**落点**：撤回填表回到「还没开始填」，重新填写直接
   * 落进那张新的空表。所以它们是两个按钮、两句话，不是同一条路的两种叫法。
   */
  refill: []
  archive: []
  /** Start a form for this one card alone, without touching the selection. */
  start: []
  /**
   * 只改这一张的供应商（2026-11-24 反馈，第 17 节 ①）。
   *
   * 组上的「修改供应商」改的是**整组的名字**，所以一张放错了供应商的纸没有出路：
   * 人工决定压过纸面候选，而卡片上以前只有「移到…」（它连日期一起要）。
   */
  editSource: []
  /**
   * 只改这一张的日期（2026-12-02 反馈）。
   *
   * ⚠️ 「只定了供应商，还缺日期」那一组**没有日期可改**：组头上只有「修改供应商」，
   * 而卡片上原来唯一能写日期的路是「移到…」，它连供应商一起要。于是一张读不出
   * 日期的纸在这一页上无路可走。它和 `editSource` 是一对，所以并排站。
   */
  editDate: []
}>()

const decided = computed(() => decidedOf(props.item))
const confirmationText = computed(() => {
  const parts: string[] = []
  if (props.proposedDate && props.proposedDateValue) parts.push(t('invoices.card.proposedDate', { date: fullDateLabel(props.proposedDateValue) }))
  if (props.proposedSource && props.proposedSourceValue) parts.push(t('invoices.card.proposedSource', { name: props.proposedSourceValue }))
  return parts.join(t('invoices.card.proposedJoin'))
})
const confirmedText = computed(() => {
  const parts: string[] = []
  if (decided.value.date) {
    const year = yearLabel(decided.value.date)
    parts.push(year
      ? t('invoices.card.decidedDated', { date: monthDayLabel(decided.value.date), year })
      : monthDayLabel(decided.value.date))
  }
  if (decided.value.source) parts.push(decided.value.source)
  return parts.join(t('invoices.card.decidedJoin'))
})
const missing = computed(() => {
  const noDate = !props.item.decided_purchase_date && !props.proposedDate
  const noSource = !props.item.decided_source_name && !props.proposedSource
  if (noDate && noSource) return t('invoices.card.missingBoth')
  if (noDate) return t('invoices.card.missingDate')
  if (noSource) return t('invoices.card.missingSource')
  return ''
})
const suggestions = computed(() => suggestionsOf(props.item).filter((chip) =>
  !(chip.field === 'purchase_date' && props.proposedDate)
  && !(chip.field === 'source_name' && props.proposedSource)))
/**
 * 日期是怎么来的，要说得出：同文件里另一页的明确格式（第 8 节），还是本项目
 * 默认的月/日/年（第 15 节）。两者都可在右侧改，但它们不是同一条依据。
 */
const note = computed(() => {
  const reading = props.item.recognition
  if (!props.proposedDate || !reading.date_ambiguous) return recognitionNote(props.item)
  if (reading.date_assumed_order) {
    const habit = t(reading.date_assumed_order === 'dmy'
      ? 'invoices.card.dateOrderDmy' : 'invoices.card.dateOrderMdy')
    return t('invoices.card.dateBasisHabit', { habit })
  }
  return t('invoices.card.dateBasisSameFile')
})
const kindLabel = computed(() => t(props.item.kind === 'page' ? 'invoices.card.kindPage' : 'invoices.card.kindRow'))
/**
 * 填表中: a draft exists for this card, so the organizer cannot move it.
 *
 * ⚠️ It is called 填表中 because the user has opened a form but not completed it.
 * The card
 * therefore offers both ways out as buttons on the card: 继续填表 and 撤回填表
 * (第 11 节 ③④; the second one came out of 更多 on 2026-11-24).
 */
const handedOff = computed(() => isHandedOff(props.item))
/** 填表中 / 已完成 / 草稿已作废 — and what the card offers for each. */
const form = computed(() => formState(props.item))

/**
 * The grip's `pointerdown` has to be a real DOM listener: `<view>` drops
 * template listeners it does not know (see `dragBoard.ts`). Re-attached when
 * the grip comes or goes, e.g. after the batch is closed.
 */
const grip = ref<unknown>(null)
let detachGrip = () => {}
function bindGrip() {
  detachGrip()
  detachGrip = attachDragHandle(grip.value, (event) => emit('drag', event))
}
onMounted(bindGrip)
watch(() => props.draggable, bindGrip, { flush: 'post' })
onUnmounted(() => detachGrip())
</script>

<template>
  <view class="card" :class="{ selected, 'handed-off': handedOff, compact }">
    <button class="pick" :aria-pressed="selected ? 'true' : 'false'"
      :aria-label="t('invoices.card.toggleLabel', { action: t(selected ? 'invoices.card.toggleOff' : 'invoices.card.toggleOn'), name: item.original_name, where: cardLocation(item) })"
      @click="emit('toggle')"><text class="box">{{ selected ? '✓' : '' }}</text></button>
    <view class="card-main" role="button" tabindex="0" :aria-label="t('invoices.card.openLabel', { name: item.original_name, where: cardLocation(item) })"
      @click="emit('preview')" @keydown.enter.stop.prevent="emit('preview')" @keydown.space.stop.prevent="emit('preview')">
      <text class="card-title">{{ item.original_name }}</text>
      <text class="card-meta muted">{{ t('invoices.card.meta', { where: cardLocation(item), kind: kindLabel }) }}</text>
      <view class="chips">
        <text v-if="confirmedText" class="chip confirmed">{{ t('invoices.card.confirmed', { text: confirmedText }) }}</text>
        <text v-if="proposedDate || proposedSource" class="chip suggest">{{ t('invoices.card.suggested') }}</text>
        <text v-if="missing" class="chip missing">{{ missing }}</text>
        <template v-for="chip in suggestions" :key="chip.id">
          <button v-if="chip.field === 'purchase_date'" class="chip suggest suggest-action"
            :disabled="!confirmable || handedOff" :aria-label="t('invoices.card.suggestChipLabel', { text: chip.text, basis: chip.basis })"
            @click.stop="emit('confirmDate', chip.value)">
            {{ t('invoices.card.suggestChipConfirm', { text: chip.text, basis: chip.basis }) }}
          </button>
          <text v-else class="chip suggest">{{ t('invoices.card.suggestChip', { text: chip.text, basis: chip.basis }) }}</text>
        </template>
        <text v-if="form" class="chip handed">{{ form.label }}</text>
        <text v-if="isDemoReading(item)" class="chip demo">{{ t('invoices.card.demoReading') }}</text>
      </view>
      <text v-if="form" class="card-note muted">{{ form.note }}</text>
      <text v-if="note" class="card-note muted">{{ note }}</text>
    </view>
    <!-- ⚠️ 这一块的按钮**排成一横排，放不下才换行**（2026-12-15 用户反馈）。
         2026-12-15 之前它们分两行：主操作一行、次级操作一行，于是填表中的卡片上
         「继续填表」和「撤回填表 + 更多」明明三个按钮放得下，却竖着堆成两层，用户
         问「为什么要竖排，这有什么好处」。分两行并没有带来好处——轻重已经由按钮
         自己的颜色和样式说清楚了，不需要再用换行说一遍。
         ⚠️ 这一块在正文**下面**而不是右边，是另一回事，别一起改回去：原来它是右边
         一个最宽 160px 的窄条，会把 R08 那种长文件名挤成一条细带（改动前 critique 的
         F1）。放到下面，文件名才能占满一整行。 -->
    <view class="card-side">
      <view class="side-row">
        <button v-if="form && form.action === 'resume'" class="ui-button resume"
          :aria-label="t('invoices.card.keepFillingLabel', { name: item.original_name, where: cardLocation(item) })"
          @click.stop="emit('resume')">{{ t('invoices.card.keepFilling') }}</button>
        <!-- 已完成的卡片：主按钮是「重新填写」（蓝），不再是只能看的「查看单据」。
             它会清空这张单据并撤销它的入库，所以确认仍在对话框里问一次（第 20 节）。 -->
        <button v-else-if="form && form.action === 'refill'" class="ui-button refill"
          :aria-label="t('invoices.card.refillLabel', { name: item.original_name, where: cardLocation(item) })"
          @click.stop="emit('refill')">{{ t('invoices.card.refill') }}</button>
        <!-- 还没开始填的卡片：自己就能开始填表，按钮在「拖动」左边（第 13 节 ⑤）。 -->
        <button v-if="!handedOff" class="ui-button start" :disabled="startProblem !== ''" :title="startProblem"
          :aria-label="t('invoices.card.startLabel', { name: item.original_name, where: cardLocation(item) })"
          @click.stop="emit('start')">{{ t('invoices.card.start') }}</button>
        <view v-if="!handedOff && draggable" ref="grip" class="grip" role="img" :aria-label="t('invoices.card.gripLabel', { where: cardLocation(item) })">⠿<text class="grip-label">{{ t('invoices.card.gripText') }}</text></view>
        <!-- 完成之后看一眼那张单据：整理页到它的唯一一条路，所以留着，只是让「重新
             填写」排在前面（用户的话是「绿色按钮变成蓝色的重新填写」）。 -->
        <button v-if="form && form.action === 'refill'" class="ui-button ghost source"
          :aria-label="t('invoices.card.openInvoiceLabel', { name: item.original_name, where: cardLocation(item) })"
          @click.stop="emit('resume')">{{ t('invoices.card.openInvoice') }}</button>
        <!-- 改日期在改供应商左边：缺日期的那一组组头上只有「修改供应商」，这张卡片
             自己得有一条写日期的路（2026-12-02 反馈）。 -->
        <button v-if="!handedOff" class="ui-button ghost source"
          :aria-label="t('invoices.card.editDateLabel', { name: item.original_name, where: cardLocation(item) })"
          @click.stop="emit('editDate')">{{ t('invoices.card.editDate') }}</button>
        <!-- 只改这一张的供应商。放在卡片上而不是「更多」里：组上的「修改供应商」一眼
             看得见，单张的那条路不该比它深一层（同第 13 节 ② 的理由）。 -->
        <button v-if="!handedOff" class="ui-button ghost source"
          :aria-label="t('invoices.card.editSourceLabel', { name: item.original_name, where: cardLocation(item) })"
          @click.stop="emit('editSource')">{{ t('invoices.card.editSource') }}</button>
        <button v-if="!handedOff" class="ui-button ghost source not-purchase" :disabled="!confirmable"
          :aria-label="t('invoices.card.archiveLabel', { name: item.original_name, where: cardLocation(item) })"
          @click.stop="emit('archive')">{{ t('invoices.card.archive') }}</button>
        <button class="ui-button ghost more" :aria-label="t('invoices.card.moreLabel', { name: item.original_name, where: cardLocation(item) })"
          @click="emit('menu')">{{ t('invoices.card.more') }}</button>
        <!-- 撤回填表排在这一排的**最后**，并用 `margin-left: auto` 推到行尾，和左端的
             「继续填表」分列两头（2026-12-15 用户拍板）。原来它紧挨着「继续填表」，
             两个实心按钮相距 6px——一个是「接着做」，一个是「把已经填的扔掉」，
             差一下手就按错（改动后 critique 的 F38）。拉开距离，不改颜色和大小。
             ⚠️ 它仍然是红底实心（同日用户拍板）：轻重跟着同一排的按钮走，这一排的
             主按钮「继续填表」是实心的，所以它也实心。**不要**因为挪了位置就顺手
             改成红字描边——位置解决的是误触，颜色表达的是「会丢东西」，两件事分开。
             已完成的卡片（action === 'refill'）不给这一个——它那条路是左边的「重新填写」。 -->
        <button v-if="form && (form.action === 'resume' || form.action === 'withdraw')"
          class="ui-button danger withdraw"
          :aria-label="t('invoices.card.withdrawLabel', { name: item.original_name, where: cardLocation(item) })"
          @click.stop="emit('withdraw')">{{ t('invoices.card.withdraw') }}</button>
      </view>
      <!-- 这两句在按钮**下面**：它们解释的是上面那一排为什么现在这样，不是又一个操作。 -->
      <text v-if="!handedOff && confirmationText && !startProblem" class="card-note confirm-note">
        {{ t('invoices.card.willConfirm', { text: confirmationText }) }}
      </text>
      <text v-if="!handedOff && startProblem" class="card-note unavailable-note">{{ startProblem }}</text>
    </view>
  </view>
</template>

<style scoped>
.card { display: grid; grid-template-columns: 44px minmax(0, 1fr); align-items: start; gap: 8px 10px; padding: 12px; border: 1px solid var(--line); border-radius: 8px; background: #fff; }
.card.compact { border-radius: 12px; box-shadow: 0 3px 10px rgba(23, 59, 46, .12); }
.card.selected { border-color: var(--green); box-shadow: inset 0 0 0 1px var(--green); background: #f3f8f3; }
/* 44px 的是**点击区**，看得见的方框只有 22px：原来整块 44px 都画成边框，
   大得不像勾选框，倒像一个空按钮（2026-11-24 反馈，第 13 节 ④）。 */
.pick { width: 44px; height: 44px; flex: none; display: flex; align-items: center; justify-content: center; margin: 0; padding: 0; border: 0; background: transparent; cursor: pointer; }
.pick::after { border: 0; }
.box { width: 22px; height: 22px; display: flex; align-items: center; justify-content: center; border: 2px solid #8aa394; border-radius: 4px; background: #fff; color: transparent; font-size: 15px; font-weight: 800; line-height: 1; }
.card.selected .box { border-color: var(--green); background: var(--green); color: #fff; }
.card.handed-off { background: #f7f9fb; border-color: #b7c8de; }
.card-main { grid-column: 2; min-width: 0; display: flex; flex-direction: column; gap: 4px; cursor: pointer; }
.card-main:focus-visible { outline: 3px solid var(--warning); outline-offset: 2px; border-radius: 4px; }
.card-title { font-size: 16px; font-weight: 650; overflow-wrap: anywhere; }
.card-meta { font-size: 14px; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { padding: 4px 8px; border-radius: 5px; font-size: 14px; line-height: 1.5; }
/* Solid = decided by a person. Dashed = still only a suggestion. */
.chip.confirmed { background: var(--green); color: #fff; font-weight: 650; }
.chip.missing { background: #fff5e9; color: #704007; border: 1px solid #e3c9a6; font-weight: 650; }
.chip.suggest { background: #fff; color: var(--muted); border: 1px dashed #aebeb3; }
.chip.suggest-action { min-height: 44px; margin: 0; text-align: left; cursor: pointer; }
.chip.suggest-action::after { border: 0; }
.chip.suggest-action:disabled { cursor: default; opacity: .55; }
.chip.demo { background: #fff5e9; color: #704007; font-weight: 700; }
.chip.handed { background: #e7eef7; color: #1f3b63; border: 1px solid #b7c8de; font-weight: 650; }
.card-note { font-size: 14px; line-height: 1.5; }
.card-side { grid-column: 1 / -1; min-width: 0; display: flex; flex-direction: column; align-items: flex-start; gap: 6px; }
.confirm-note { color: var(--muted); }
.unavailable-note { color: var(--warning); }
/* 窄屏放不下「撤回填表 + 更多」时让它们换行，而不是把卡片正文挤没。 */
/* ⚠️ `align-self: stretch` 不能省：父层 `.card-side` 是 `align-items: flex-start`，
   不写这一条，这一排只有内容那么宽（实测 222px），「撤回填表」的 `margin-left: auto`
   就**没有空间可推**，看上去完全没挪。其余按钮仍然靠左（`justify-content: flex-start`），
   所以没有「撤回填表」的那些卡片一点没变。 */
.side-row { display: flex; flex-wrap: wrap; justify-content: flex-start; align-items: center; align-self: stretch; gap: 6px; }
/* `touch-action: none` on this grip only: a finger anywhere else on the card
   still scrolls the list, which is why dragging never steals the scroll. */
.grip { align-self: center; width: 52px; height: 52px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px; border: 1px solid var(--line); border-radius: 7px; color: var(--muted); font-size: 18px; cursor: grab; touch-action: none; user-select: none; }
.grip-label { font-size: 14px; line-height: 1; }
.more { min-width: 44px; min-height: 44px; padding: 4px 8px; font-size: 14px; }
.source { min-height: 44px; margin: 0; padding: 6px 10px; font-size: 14px; white-space: nowrap; }
/* ⚠️ 这个**不用待核黄**：它就在「先确认采购日期，再开始填表。」那句黄字的正下方，
   同一个颜色会让人把「还差一步」和「这张不要了」读成同一件事。归档不丢任何东西
   （见 `useBoard.setNotPurchase`），所以它和「改日期 / 改供应商」是同一层的普通操作。 */
.not-purchase { color: var(--muted); }
/* 红的：它会把这张草稿里已经填的东西清空。真正的确认仍在对话框里问一次。 */
.start { min-height: 44px; margin: 0; padding: 8px 12px; font-size: 14px; font-weight: 650; white-space: nowrap; }
/* `margin-left: auto` 把它推到行尾，和左端的「继续填表」分列两头（见模板里的注释）。
   换行之后这一条仍然成立：它是这一排的最后一个，换到第二行也还是靠右。 */
.withdraw { min-height: 44px; margin: 0 0 0 auto; padding: 8px 12px; border-color: var(--error); background: var(--error); color: #fff; font-size: 14px; font-weight: 650; white-space: nowrap; }
.resume { min-height: 44px; margin: 0; padding: 8px 12px; font-size: 14px; white-space: nowrap; }
/* 蓝的：它不像绿按钮那样往前走一步，也不像红按钮那样只清空——它清空之后把人直接
   放回一张空表。颜色取的是这张卡片「有草稿」那一族已经在用的蓝（`.chip.handed`）。 */
.refill { min-height: 44px; margin: 0; padding: 8px 12px; border-color: var(--blue); background: var(--blue); color: #fff; font-size: 14px; font-weight: 650; white-space: nowrap; }
</style>
