<script setup lang="ts">
/**
 * 一个组里的卡片列表。
 *
 * 同一套十个事件在板子上接三遍：待整理、某一天某一家的组、以及「只定了供应商，
 * 还缺日期」。接线放在这里一处，三处只传各自的 `target`——哪些标签算「建议」、
 * 这张卡能不能自己开始填表，都由 `target` 自己说得出来：
 *
 * - 待整理 `{date: null, source: null}`：两个建议标签都不出现；
 * - 日期组 `{date, source}`：没确认日期就标日期建议，没确认供应商且这一组真有供应商
 *   时标供应商建议（供应商待填那一组不标）；
 * - 缺日期组 `{date: null, source}`：只标供应商建议。
 */
import IntakeCard from '../IntakeCard.vue'
import type { BoardTarget } from '../intakeBoard'
import type { Bucket, CardActions } from './types'

const props = withDefaults(defineProps<{
  bucket: Bucket | null
  target: BoardTarget
  selectedIds: Set<number>
  actions: CardActions
  draggable: boolean
  confirmable: boolean
  compact?: boolean
}>(), { compact: false })

const items = () => props.bucket?.items ?? []
</script>

<template>
  <IntakeCard v-for="item in items()" :key="item.id" :item="item"
    :selected="props.selectedIds.has(item.id)"
    :draggable="props.draggable" :confirmable="props.confirmable" :compact="props.compact"
    :proposed-date="props.target.purchaseDate !== null && !item.decided_purchase_date"
    :proposed-source="props.target.sourceName !== null && !item.decided_source_name"
    :proposed-date-value="props.target.purchaseDate"
    :proposed-source-value="props.target.sourceName"
    :start-problem="props.actions.startProblem(item, props.target.purchaseDate, props.target.sourceName)"
    @toggle="props.actions.toggle(item)" @preview="props.actions.preview(item)"
    @menu="props.actions.menu(item)" @drag="props.actions.drag(item, $event)"
    @confirm-date="props.actions.confirmDate(item, $event)"
    @resume="props.actions.resume(item)" @withdraw="props.actions.withdraw(item)"
    @refill="props.actions.refill(item)" @archive="props.actions.archive(item)"
    @start="props.actions.start(item, props.target.purchaseDate, props.target.sourceName)"
    @edit-source="props.actions.editSource(item)" @edit-date="props.actions.editDate(item)" />
</template>
