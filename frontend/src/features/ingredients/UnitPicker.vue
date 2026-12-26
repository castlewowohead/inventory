<script setup lang="ts">
/**
 * 单位选择器：四组按钮铺成一屏，不滚动（2026-12-17 用户拍板，第 7 次网页端 UX）。
 *
 * ⚠️ **改之前是什么样**：同一张目录（21 个单位）在界面上有三种形状——
 * `FoodItemIntakePage` 和 `IngredientForm` 各有一条 220px 高的纵向滚动列表，
 * `PackSpecConfirm` 用的是浏览器原生 `<select>`。21 项分 4 组纵向堆着，要滚两屏才
 * 看得完，而看它的人是 45 岁上下、电脑水平初高中的员工（`PRODUCT.md` 产品原则 3）。
 *
 * ⚠️ **对得上就一个字都不说**（用户 2026-12-17 第 2 条，推翻了本组件第一版）。
 * 第一版对每种情况都印一行黄底提示，其中对上了的那种写的是「原件上写的是『OZ』，
 * 按『盎司』记」。用户的原话：「什么叫原件上写的是[OZ]，原件上写的不是这个，
 * 这里选择是填表人判断的结果，这里的表述要改。我建议不要这行黄色的提示，如果能
 * 读出原件上的单位跟我们库里的直接吻合的，就什么都不用问，自动选。」
 *
 * 他说的两件事都对，而且是两件事：
 *
 * 1. **措辞错了**。「原件上写的是 X」把*系统的归一结果*说成了*纸面上的事实*，
 *    而纸上印的可能是 `CS`、`Ctn`、`12/CS`。真正的事实只有「这一格现在选的是箱」。
 * 2. **这句话根本不该出现**。对上了就是没有要人决定的事，印一行字出来等于让人
 *    停下来读一句「一切正常」。
 *
 * 所以现在只有两种情况：
 *
 * - 原件写法归一得出目录里的 token：**调用方直接选上，本组件一个字不说**。
 * - 归一不出来（`pacs`、`Ctn`、`件/2`）：一个都不选，印一行**最短的灰字**请人挑。
 *   不复述原文、不解释为什么——原文本来就印在这一行旁边的单元格里。
 *
 * ⚠️ `hint` 是留给调用方说**那一页特有的话**的（入库前新建食材那一页要说「填表的
 * 时候，写的是按「袋」记」）。本组件自己不编这种话：同一个选择器在四个地方用，
 * 哪一页该说什么只有那一页知道。
 *
 * 无障碍（`PRODUCT.md` 硬要求）：按钮 44px 起，分组标题 14px 起，选中状态同时给
 * 颜色、勾号和 `aria-pressed`，不靠颜色单独表意。
 */
import { computed } from 'vue'
import type { PriceUnits } from '../../shared/api'
import { t } from '../../shared/i18n'
import { unitDisplayLabel, unitGroupLabel } from './unitCatalog'

const props = defineProps<{
  /** 已选中的 token；没选是 `null` 或空串。 */
  modelValue: string | null
  catalog: PriceUnits | null
  /** 这一格在问什么，用在 `aria-label` 和分组标题前。 */
  label: string
  /** 原件上写的那个写法。**只用来判断「有没有写过但没认出来」**，不复述给人看。 */
  rawText?: string | null
  /** 原件写法归一出来的 token；服务端给，前端不自己认（`lbs.` 这类认不出）。 */
  rawToken?: string | null
  /**
   * 这一页特有的那句说明，原样印成灰字。
   *
   * ⚠️ 本组件自己不编这种话——同一个选择器在四处用，哪一页该说什么只有那一页知道。
   */
  hint?: string | null
  /** 不给选的 token（例如「一箱里装什么」不能再是箱）。 */
  exclude?: string[]
  /** 只给这些分组（`mass` / `volume` / `count` / `package`）。 */
  onlyGroups?: string[]
  /**
   * 只给能当食材「价格按什么单位算」的那些单位（U24，2026-12-17）。
   *
   * ⚠️ 判据是服务端每个单位上的 `can_be_base_unit`，**不是**分组名。
   * 照「`package:` 开头的就滤掉」写等于把业务规则抄一份到界面上。
   *
   * ⚠️ 这是**滤掉**而不是**置灰**。置灰的话人会盯着那个灰掉的「箱」琢磨怎么点亮
   * 它——而答案不在这一格里（要去填包装规格）。该说的话由调用方放在 `hint` 里。
   */
  onlyBaseUnits?: boolean
  disabled?: boolean
  loading?: boolean
  /** 读目录失败时的原因；有值时显示重试。 */
  failure?: string | null
}>()
const emit = defineEmits<{ 'update:modelValue': [value: string]; retry: [] }>()

const groups = computed(() => (props.catalog?.dimensions ?? [])
  .filter(group => !props.onlyGroups || props.onlyGroups.includes(group.name))
  .map(group => ({
    name: group.name,
    // ⚠️ 服务端给的 `dimensions[].label` 是中文，英文模式查 `unitGroupLabel()`。
    label: unitGroupLabel(group) || group.name,
    units: group.units.filter(unit =>
      !(props.exclude ?? []).includes(unit.unit)
      && (!props.onlyBaseUnits || unit.can_be_base_unit))
  }))
  .filter(group => group.units.length > 0))

/**
 * 原件上写了东西、但归一不出目录里的单位，而且这一格还空着。
 *
 * ⚠️ 三个条件都要满足才说话。少了 `!modelValue` 那一条的话，人挑完之后这句话还
 * 挂在那儿——他已经把事做完了，界面却还在催。
 */
const needsChoice = computed(() =>
  Boolean(props.rawText?.trim()) && !props.rawToken && !props.modelValue)

function choose(unit: string) {
  if (props.disabled) return
  emit('update:modelValue', unit)
}
</script>

<template>
  <view class="unit-picker" role="group" :aria-label="label">
    <text v-if="loading" class="unit-note">{{ t('ingredients.unitPicker.loading') }}</text>
    <view v-else-if="failure" class="unit-error" role="alert">
      {{ failure }}
      <button class="unit-retry" @click="emit('retry')">{{ t('ingredients.unitPicker.retry') }}</button>
    </view>
    <template v-else>
      <!-- 这一页特有的那句话，由调用方给。 -->
      <text v-if="hint" class="unit-note" role="status">{{ hint }}</text>
      <!-- 对得上就什么都不说；对不上只有这一句，不复述原文、不解释（用户第 2 条）。 -->
      <text v-else-if="needsChoice" class="unit-note" role="status">
        {{ t('ingredients.unitPicker.needsChoice') }}
      </text>

      <view v-for="group in groups" :key="group.name" class="unit-group">
        <text class="unit-group-label">{{ group.label }}</text>
        <view class="unit-row">
          <button v-for="unit in group.units" :key="unit.unit" class="unit-chip"
            :class="{ chosen: unit.unit === modelValue }"
            :aria-pressed="unit.unit === modelValue"
            :aria-label="t('ingredients.unitPicker.optionAria', { label, unit: unitDisplayLabel(catalog, unit.unit) })"
            :disabled="disabled" @click="choose(unit.unit)">
            <!-- 勾号：选中不只靠底色（`PRODUCT.md`「状态不能只靠颜色表达」）。 -->
            <text v-if="unit.unit === modelValue" class="unit-tick" aria-hidden="true">✓ </text>{{ unitDisplayLabel(catalog, unit.unit) }}
          </button>
        </view>
      </view>
      <text v-if="!groups.length" class="unit-note">{{ t('ingredients.unitPicker.emptyCatalog') }}</text>
    </template>
  </view>
</template>

<style scoped>
.unit-picker { display: flex; flex-direction: column; gap: 10px; }
/* 说明文字 15px：`PRODUCT.md` 的下限是 14px，这里是整段要读的话，15px 比压在
   下限上好读（DESIGN.md 的 Secondary 14px 是**下限**，不是目标值）。 */
.unit-note { color: var(--muted); font-size: 15px; line-height: 1.55; }
.unit-error { color: var(--error); font-size: 15px; line-height: 1.55; }
.unit-retry { min-height: 44px; margin: 0 0 0 6px; padding: 10px 12px; border: 0; background: transparent; color: var(--green); font-size: 15px; text-decoration: underline; cursor: pointer; }
.unit-retry::after { border: 0; }
.unit-group { display: flex; flex-direction: column; gap: 6px; }
.unit-group-label { color: var(--muted); font-size: 14px; font-weight: 700; }
.unit-row { display: flex; flex-wrap: wrap; gap: 8px; }
/* 44px 起（`PRODUCT.md` 硬要求）。`flex: 0 0 auto` + `flex-wrap` 让「按件计数」
   那 9 个在 1280 下自然折到第二行，不出现横向滚动。 */
.unit-chip { flex: 0 0 auto; min-width: 72px; min-height: 44px; margin: 0; padding: 10px 14px; border: 1px solid #aebeb3; border-radius: 8px; background: #fff; color: var(--ink); font-size: 15px; font-weight: 600; line-height: 1.25; text-align: center; cursor: pointer; }
.unit-chip::after { border: 0; }
.unit-chip:hover { border-color: var(--green); background: #f1f7f2; }
.unit-chip.chosen { border-color: var(--green); border-width: 2px; background: #e4efe7; color: var(--green-dark); }
.unit-chip[disabled] { background: #f4f6f2; color: var(--muted); cursor: not-allowed; }
.unit-tick { font-weight: 700; }
</style>
