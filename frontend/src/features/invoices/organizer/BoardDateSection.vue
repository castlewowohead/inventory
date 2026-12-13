<script setup lang="ts">
/**
 * 板子右边的一天：日期标题，加这一天下面的几个商家组。
 *
 * ⚠️ 整块都是「只定这一天」的投放区（第 17 节 ②），不只是标题那一条：用户说的
 * 「拖到 Day1 里面」指的就是这一整块。里面的商家组各有自己的 `data-drop-key`，
 * `closest()` 取最近的那个，所以放到某一家头上仍然是「日期和商家一起定」。
 */
import {
  bucketKey, dropKey, monthDayLabel, yearLabel,
  type BoardTarget, type DateSection, type DropZone
} from '../intakeBoard'
import BoardCards from './BoardCards.vue'
import type { Bucket, CardActions } from './types'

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
        <text class="date-label">{{ monthDayLabel(props.section.purchaseDate) }}</text>
        <text class="muted">{{ yearLabel(props.section.purchaseDate) }} · {{ props.section.itemCount }} 项<text v-if="props.section.suggestedCount"> · 系统建议 {{ props.section.suggestedCount }} 项</text></text>
      </view>
      <button class="ui-button ghost small" :disabled="props.loadingGroupEdit || props.moving || !props.canMove"
        @click="emit('editDate', props.section.groups, props.section.purchaseDate, props.section.itemCount)">修改日期</button>
      <button v-if="props.section.itemCount === 0" class="ui-button ghost small" :disabled="props.dateBusy || !props.canMove"
        @click="emit('deleteDate', props.section.purchaseDate)">删除类别</button>
      <button class="ui-button secondary small" :disabled="!props.selectionCount || props.moving || !props.canMove"
        @click="emit('moveSelected', dateZone())">
        只定这一天（{{ props.selectionCount }}）
      </button>
    </view>
    <text v-if="props.section.itemCount === 0" class="muted empty-inline">这个日期暂无内容，可把原件拖到这里，或选中后点「只定这一天」。</text>
    <view v-for="group in props.section.groups" :key="group.sourceName ?? 'unknown'" class="group"
      :class="zoneClass(groupZone(group.sourceName))"
      :data-drop-key="dropKey(groupZone(group.sourceName))">
      <view class="group-head">
        <text class="group-name" :class="{ unknown: group.sourceName === null }">
          {{ group.sourceName ?? '商家待定' }} · {{ group.itemCount }} 项
        </text>
        <text v-if="group.suggestedCount" class="muted">系统建议 {{ group.suggestedCount }} 项</text>
        <view class="group-actions">
          <button class="ui-button ghost small" :disabled="props.loadingGroupEdit || props.moving || !props.canMove"
            @click="emit('editSource', groupTarget(group.sourceName), group.sourceName ?? '', group.itemCount)">修改商家</button>
          <button class="ui-button secondary small" :disabled="!props.selectionCount || props.moving || !props.canMove"
            @click="emit('moveSelected', groupZone(group.sourceName))">
            移入所选（{{ props.selectionCount }}）
          </button>
          <!-- 2026-12-13：组上那个「勾选多个文件填表」没有了。填表一次一张，
               入口是卡片上的「开始填表」。勾选本身留着，它还给
               「移入所选」「修改商家」这些分组操作用。 -->
          <button class="ui-button ghost small" @click="emit('toggleExpanded', groupTarget(group.sourceName))">
            {{ isOpen(group.sourceName) ? '收起' : '查看内容' }}
          </button>
        </view>
      </view>
      <view v-if="isOpen(group.sourceName)" class="cards">
        <text v-if="bucketFor(group.sourceName)?.loading && !bucketFor(group.sourceName)?.items.length"
          class="muted" role="status">正在读取…</text>
        <text v-else-if="bucketFor(group.sourceName)?.error" class="conflict-text" role="alert">
          {{ bucketFor(group.sourceName)!.error }}
        </text>
        <BoardCards :bucket="bucketFor(group.sourceName)" :target="groupTarget(group.sourceName)"
          :selected-ids="props.selectedIds" :actions="props.actions"
          :draggable="props.canDrag && props.canMove" :confirmable="props.canMove && !props.moving" />
        <button
          v-if="(bucketFor(group.sourceName)?.items.length ?? 0) < (bucketFor(group.sourceName)?.total ?? 0)"
          class="ui-button secondary" @click="emit('loadMore', groupTarget(group.sourceName))">
          加载更多
        </button>
      </view>
    </view>
  </view>
</template>

<style scoped>
/* ⚠️ 和 `IntakeOrganizer.vue` 里的那几条**逐字相同**：`scoped` 样式管不到子组件
   根元素以下，所以这一天这一块的样式必须跟着搬过来。改任何一条都要两边一起改。 */
.muted { color: var(--muted); font-size: 13px; line-height: 1.6; }
.conflict-text { color: var(--error); font-size: 14px; line-height: 1.6; }
.empty-inline { padding: 8px 0; color: var(--muted); font-size: 13px; line-height: 1.6; }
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
.ui-button.small { min-height: 44px; padding: 6px 10px; font-size: 13px; font-weight: 500; }
/* A drop zone only announces itself while something is being dragged. */
.droppable { border: 1px dashed var(--green); background: #f6faf6; }
.over { border: 2px solid var(--green); background: #e6f1e9; }
@media (max-width: 899px) {
  .section { padding: 12px; }
  .group-actions { width: 100%; }
}
</style>
