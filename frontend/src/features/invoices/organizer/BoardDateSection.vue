<script setup lang="ts">
/**
 * 板子右边的一天：日期标题，加这一天下面的几个供应商组。
 *
 * ⚠️ 整块都是「只定这一天」的投放区（第 17 节 ②），不只是标题那一条：用户说的
 * 「拖到 Day1 里面」指的就是这一整块。里面的供应商组各有自己的 `data-drop-key`，
 * `closest()` 取最近的那个，所以放到某一家头上仍然是「日期和供应商一起定」。
 */
import {
  bucketKey, dropKey, monthDayLabel, yearLabel,
  type BoardTarget, type DateSection, type DropZone
} from '../intakeBoard'
import BoardCards from './BoardCards.vue'
import type { Bucket, CardActions } from './types'
import { t } from '../../../shared/i18n'

const props = defineProps<{
  section: DateSection
  buckets: Record<string, Bucket>
  expandedKeys: string[]
  selectedIds: Set<number>
  selectionCount: number
  canMove: boolean
  canDrag: boolean
  moving: boolean
  loadingGroupEdit: boolean
  dateBusy: boolean
  dragging: boolean
  hoverKey: string | null
  actions: CardActions
}>()

const emit = defineEmits<{
  toggleExpanded: [target: BoardTarget]
  loadMore: [target: BoardTarget]
  editDate: [targets: BoardTarget[], value: string, count: number]
  editSource: [target: BoardTarget, value: string, count: number]
  moveSelected: [zone: DropZone]
  deleteDate: [date: string]
}>()

const dateZone = (): DropZone => ({ kind: 'date', purchaseDate: props.section.purchaseDate })
const groupZone = (sourceName: string | null): DropZone =>
  ({ kind: 'group', purchaseDate: props.section.purchaseDate, sourceName })
const groupTarget = (sourceName: string | null): BoardTarget =>
  ({ purchaseDate: props.section.purchaseDate, sourceName })

function zoneClass(zone: DropZone) {
  return { droppable: props.dragging, over: props.hoverKey === dropKey(zone) }
}
const bucketFor = (sourceName: string | null): Bucket | null =>
  props.buckets[bucketKey(groupTarget(sourceName))] ?? null
const isOpen = (sourceName: string | null): boolean =>
  props.expandedKeys.includes(bucketKey(groupTarget(sourceName)))
</script>

<template>
  <view class="ui-card section" :class="zoneClass(dateZone())" :data-drop-key="dropKey(dateZone())">
    <view class="section-head" :class="zoneClass(dateZone())">
      <view class="section-title-wrap">
        <!-- 2026-12-15：「修改日期」从右上角搬到标题旁边，并换成「铅笔 + 文字」的带框小按钮。
             右上角离标题一千多像素，不在同一个注视点，用户找不到它；贴着标题才在视线路径上。
             边框是「这里能按」的信号（原来的 ghost 绿字混在说明文字里像链接），文字不能去掉——
             图标负责一眼扫到，文字负责知道按下去干什么。

             ⚠️ **只有这一天不止 1 项时才给这个按钮**（2026-12-15 用户拍板，同日的后续反馈
             「按钮还是让人疑惑」）。整组改和卡片上的「改日期」是两个作用域，但这个区别
             **屏幕上一个字都没写**，只能靠人记。而当这一天只有 1 项时，两者做的是完全同一件
             事——不是容易混淆，是真的重复，员工在找一个根本不存在的区别。不止 1 项时它才
             有独立的用处，这时它紧跟在标题下面那句「· N 项」后面，作用域是读出来的。
             ⚠️ 判的是 `itemCount`（这一天一共几项），不是组数：一天下面三家供应商各 1 项，
             整组改日期一次顶三次，仍然该给。 -->
        <view class="title-line">
          <text class="date-label" role="heading" aria-level="2">{{ monthDayLabel(props.section.purchaseDate) }}</text>
          <button v-if="props.section.itemCount > 1" class="ui-button edit-chip"
            :disabled="props.loadingGroupEdit || props.moving || !props.canMove"
            :aria-label="t('invoices.dateSection.editDateLabel', { date: monthDayLabel(props.section.purchaseDate) })"
            @click="emit('editDate', props.section.groups, props.section.purchaseDate, props.section.itemCount)">
            <svg class="edit-chip-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
              stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L7 20l-4 1 1-4Z" />
              <path d="m15 5 4 4" />
            </svg>
            <text class="edit-chip-text">{{ t('invoices.dateSection.editDateText') }}</text>
          </button>
        </view>
        <text class="muted">{{ t('invoices.dateSection.meta', { year: yearLabel(props.section.purchaseDate), n: props.section.itemCount }) }}</text>
      </view>
      <view v-if="props.section.itemCount === 0 || props.selectionCount" class="section-actions">
        <button v-if="props.section.itemCount === 0" class="ui-button ghost small" :disabled="props.dateBusy || !props.canMove"
          @click="emit('deleteDate', props.section.purchaseDate)">{{ t('invoices.dateSection.deleteDate') }}</button>
        <button v-if="props.selectionCount" class="ui-button secondary small" :disabled="props.moving || !props.canMove"
          @click="emit('moveSelected', dateZone())">
          {{ t('invoices.dateSection.onlyThisDay', { n: props.selectionCount }) }}
        </button>
      </view>
    </view>
    <text v-if="props.section.itemCount === 0" class="muted empty-inline">{{ t('invoices.dateSection.emptyInline') }}</text>
    <view v-for="group in props.section.groups" :key="group.sourceName ?? 'unknown'" class="group"
      :class="zoneClass(groupZone(group.sourceName))"
      :data-drop-key="dropKey(groupZone(group.sourceName))">
      <view class="group-head">
        <!-- 2026-12-15：「修改供应商」和上面的「修改日期」同样处理，样式逐字相同，
             用户在这一页只需要认一种「可以改」的样子；**只有这一组不止 1 张时才给**，
             理由同上面那段。1 张时它和卡片上的「改供应商」是同一件事。 -->
        <view class="title-line">
          <text class="group-name" role="heading" aria-level="3" :class="{ unknown: group.sourceName === null }">
            {{ t('invoices.dateSection.groupName', { name: group.sourceName ?? t('invoices.list.vendorBlank'), n: group.itemCount }) }}
          </text>
          <button v-if="group.itemCount > 1" class="ui-button edit-chip"
            :disabled="props.loadingGroupEdit || props.moving || !props.canMove"
            :aria-label="t('invoices.dateSection.editSourceLabel', { name: group.sourceName ?? t('invoices.list.vendorBlank') })"
            @click="emit('editSource', groupTarget(group.sourceName), group.sourceName ?? '', group.itemCount)">
            <svg class="edit-chip-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
              stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L7 20l-4 1 1-4Z" />
              <path d="m15 5 4 4" />
            </svg>
            <text class="edit-chip-text">{{ t('invoices.dateSection.editSourceText') }}</text>
          </button>
        </view>
        <text v-if="group.suggestedCount" class="muted">{{ t('invoices.dateSection.suggested', { n: group.suggestedCount }) }}</text>
        <view class="group-actions">
          <button v-if="props.selectionCount" class="ui-button secondary small" :disabled="props.moving || !props.canMove"
            @click="emit('moveSelected', groupZone(group.sourceName))">
            {{ t('invoices.dateSection.moveHere', { n: props.selectionCount }) }}
          </button>
          <!-- 2026-12-13：组上那个「勾选多个文件填表」没有了。填表一次一张，
               入口是卡片上的「开始填表」。勾选本身留着，它还给
               「移入所选」「修改供应商」这些分组操作用。 -->
          <button class="ui-button ghost small" @click="emit('toggleExpanded', groupTarget(group.sourceName))">
            {{ t(isOpen(group.sourceName) ? 'invoices.dateSection.collapse' : 'invoices.dateSection.expand') }}
          </button>
        </view>
      </view>
      <view v-if="isOpen(group.sourceName)" class="cards">
        <text v-if="bucketFor(group.sourceName)?.loading && !bucketFor(group.sourceName)?.items.length"
          class="muted" role="status">{{ t('invoices.dateSection.loading') }}</text>
        <text v-else-if="bucketFor(group.sourceName)?.error" class="conflict-text" role="alert">
          {{ bucketFor(group.sourceName)!.error }}
        </text>
        <BoardCards :bucket="bucketFor(group.sourceName)" :target="groupTarget(group.sourceName)"
          :selected-ids="props.selectedIds" :actions="props.actions"
          :draggable="props.canDrag && props.canMove" :confirmable="props.canMove && !props.moving" />
        <button
          v-if="(bucketFor(group.sourceName)?.items.length ?? 0) < (bucketFor(group.sourceName)?.total ?? 0)"
          class="ui-button secondary" @click="emit('loadMore', groupTarget(group.sourceName))">
          {{ t('invoices.dateSection.more') }}
        </button>
      </view>
    </view>
  </view>
</template>

<style scoped>
/* ⚠️ 和 `IntakeOrganizer.vue` 里的那几条**逐字相同**：`scoped` 样式管不到子组件
   根元素以下，所以这一天这一块的样式必须跟着搬过来。改任何一条都要两边一起改。 */
.muted { color: var(--muted); font-size: 14px; line-height: 1.6; }
.conflict-text { color: var(--error); font-size: 14px; line-height: 1.6; }
.empty-inline { padding: 8px 0; color: var(--muted); font-size: 14px; line-height: 1.6; }
.cards { display: flex; flex-direction: column; gap: 8px; }
.section { display: flex; flex-direction: column; gap: 8px; padding: 14px 16px; }
.section-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 8px; border: 1px dashed transparent; border-radius: 8px; }
.section-title-wrap { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.date-label { font-size: 18px; font-weight: 700; }
.group { display: flex; flex-direction: column; gap: 8px; padding: 10px; border: 1px solid var(--line); border-radius: 8px; }
.group-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.group-name { font-size: 15px; font-weight: 650; overflow-wrap: anywhere; }
.group-name.unknown { color: var(--warning); }
.group-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.section-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.ui-button.small { min-height: 44px; padding: 6px 10px; font-size: 14px; font-weight: 500; }
/* ⚠️ `.title-line` 和 `.edit-chip*` 这几条在 `IntakeOrganizer.vue` 里**逐字相同**
   （「只定了供应商，还缺日期」那一块也用同一个按钮），改一边要两边一起改。 */
.title-line { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; min-width: 0; }
.ui-button.edit-chip { gap: 6px; min-height: 44px; padding: 7px 12px; border-color: var(--line); background: #fff; color: var(--green); }
.ui-button.edit-chip:hover { border-color: var(--green); background: #edf5ef; }
.ui-button.edit-chip:active { background: #e6f1e9; }
.edit-chip-icon { flex: none; width: 18px; height: 18px; }
.edit-chip-text { font-size: 15px; font-weight: 600; line-height: 1.25; }
/* A drop zone only announces itself while something is being dragged. */
.droppable { border: 1px dashed var(--green); background: #f6faf6; }
.over { border: 2px solid var(--green); background: #e6f1e9; }
@media (max-width: 899px) {
  .section { padding: 12px; }
  .group-actions { width: 100%; }
}
</style>
