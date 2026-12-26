import type { ingredientsZh } from '../zh/ingredients'

/**
 * 食材库那一摊（`features/ingredients/`）的英文词条。
 *
 * 用词出处：`PRODUCT.md`「界面术语」，**一个字都不许在这里自由发挥**；要换说法
 * 先改 `PRODUCT.md`、经用户确认，再回来改这个文件。本轮用到的硬约束：
 *
 * - 食材 **Ingredient(s)**（不用 `Food item`）、供应商 **Vendor**（不用 `Source`）、
 *   入库 **Record**、删除 **Delete**（不用 `Remove`）、核对 **Check**；
 * - **What unit is the price counted by?**（价格按什么单位算）与
 *   **How you usually count it**（平时怎么数）——两句都**必须保持成句**，
 *   不许缩成 `Price unit` / `Display unit`；
 * - 2026-12-26 第 3 次新拍板的：**What's in one {unit}?**（一箱里有多少，保持成句，
 *   不许写成 `Pack size` / `Case size`）。
 * - 分类里的 **Food** / **Supplies** 照导出表头（`食材 Food` / `杂货 Supplies`）。
 *
 * ⚠️ 文案一律写成**不依赖单复数**的形状（`Shown: 20 of 78`），不出现 `item(s)`。
 *
 * ### 后端来的中文在这一摊有三处，都**不改后端**、在前端按结构化字段重拼
 *
 * 1. `GET /api/prices/units` 的 `label` / `dimensions[].label` —— 第 1 次已在
 *    `unitCatalog.ts` 的 `UNIT_LABELS_EN` / `UNIT_GROUP_LABELS_EN` 解决。
 * 2. `POST /api/prices/pack-chain/preview` 的 `text` 与 `reason` —— `text` 由各级
 *    `pack_size` + 英文单位名重拼（`ingredients.pack.chainText`，数字仍取服务端
 *    算好的那个，前端不做乘除）；`reason` 按 `needs_more_levels` 落到
 *    `needsMoreLevels` / `incompatible` 两条。
 * 3. `POST /api/food-items/{id}/merge/preview` 的 `notes` 与 `blockers[].message`
 *    —— `blockers` 后端本来就给了 `code`（`merging.py` 明写「界面按 code 决定怎么
 *    说，不去解析 message」）；`notes` 没有 code，但三条都能从结构化字段派生
 *    （不可撤销那条恒有、重复箱规看 `duplicate_pack_spec_count`、换单位那条比
 *    `base_unit`），所以英文模式**自己拼一份 notes**，不印服务端那几句。
 * 4. `food_items.display_unit.text`（「1 罐 = 355 毫升」）—— 由 `unit` / `per_base`
 *    / `base_unit` 三个字段重拼，和价格页第 1 次的做法一致。
 */
export const ingredientsEn: Record<keyof typeof ingredientsZh, string> = {
  // --- Ingredients library `IngredientList.vue` --------------------------
  'ingredients.list.eyebrow': 'LIBRARY / INGREDIENTS',
  'ingredients.list.title': 'Ingredients',
  'ingredients.list.caption': 'Look at and keep up the standard ingredients',
  'ingredients.list.create': 'Add an ingredient',
  'ingredients.list.searchLabel': 'Search ingredients',
  'ingredients.list.searchPlaceholder': 'Search the English name, the Chinese name or the note',
  'ingredients.list.categoryLabel': 'Category',
  'ingredients.list.categoryFilterLabel': 'Filter by category',
  'ingredients.list.categoryAll': 'All categories',
  'ingredients.list.neverPurchased': 'Never bought',
  'ingredients.list.filterHelp': 'A voided purchase still counts as bought. An ingredient with purchases recorded off an invoice cannot be deleted.',
  'ingredients.list.categoryLoading': 'Reading the categories…',
  'ingredients.list.categoryFailed': 'The categories could not be read: {message}',
  'ingredients.list.categoryRetry': 'Try the categories again',
  'ingredients.list.manageCategories': 'Categories',
  'ingredients.list.prices': 'Prices',
  'ingredients.list.headName': 'Ingredient',
  'ingredients.list.headCategory': 'Category',
  'ingredients.list.headBaseUnit': 'What unit is the price counted by?',
  'ingredients.list.loading': 'Reading the ingredients…',
  'ingredients.list.failed': 'The ingredients could not be read: {message}',
  'ingredients.list.empty': 'Nothing matches. Try another word, another category, or drop the filter.',
  'ingredients.list.rowLabel': 'Look at {name}',
  'ingredients.list.rowNote': 'Note: {text}',
  'ingredients.list.shown': 'Shown: {n} of {total}',
  'ingredients.list.loadingMore': 'Loading…',
  'ingredients.list.loadMore': 'Show more',
  'ingredients.list.moreFailed': 'Showing more did not work: {message} You can try again.',
  'ingredients.list.detailLabel': 'Ingredient details',
  'ingredients.list.detailEyebrow': 'Ingredient details',
  'ingredients.list.close': 'Close',
  'ingredients.list.detailLoading': 'Reading the details…',
  'ingredients.list.detailFailed': 'The details could not be read: {message}',
  'ingredients.list.labelNameZh': 'Chinese name',
  'ingredients.list.labelNameEn': 'English name',
  'ingredients.list.labelCategory': 'Category',
  'ingredients.list.labelBaseUnit': 'What unit is the price counted by?',
  'ingredients.list.labelDisplayUnit': 'How you usually count it',
  'ingredients.list.labelNote': 'Note',
  'ingredients.list.blank': 'Not filled in',
  'ingredients.list.edit': 'Change this ingredient',
  'ingredients.list.merge': 'Merge duplicates',
  'ingredients.list.delete': 'Delete this ingredient',
  // ⚠️ 这句话**不许砍短**（`ux-rules.md` 第 3 条）：危险动作旁要说清后果。
  'ingredients.list.deleteAsk': 'Delete "{name}"? If nothing was recorded off an invoice, the standalone purchase history for it goes away too.',
  'ingredients.list.cancel': 'Cancel',
  'ingredients.list.deleting': 'Deleting…',
  'ingredients.list.deleteConfirm': 'Go on, delete it',
  'ingredients.list.deleteBlockedLines': 'Invoice lines recorded against this ingredient: {n}. It cannot be deleted.',
  'ingredients.list.deleteBlockedBooked': 'This ingredient has purchases recorded off an invoice, so it cannot be deleted.',
  'ingredients.list.deleteBlocked': 'This ingredient is still used by an invoice, so it cannot be deleted.',
  'ingredients.list.merged': 'Merged. Purchases moved: {purchases}. Invoice lines moved: {lines}. They are all under the ingredient you kept.',
  'ingredients.list.retry': 'Try again',
  'ingredients.list.formLabel': 'Ingredient form',

  // --- Add / change an ingredient `IngredientForm.vue` -------------------
  'ingredients.form.titleEdit': 'Change this ingredient',
  'ingredients.form.titleCreate': 'Add an ingredient',
  'ingredients.form.nameLabel': 'English name *',
  'ingredients.form.nameAria': 'English name',
  'ingredients.form.namePlaceholder': 'For example Chicken Breast',
  'ingredients.form.nameRequired': 'Type the English name.',
  'ingredients.form.categoryLabel': 'Category *',
  'ingredients.form.categoryAria': 'Pick a category',
  'ingredients.form.categoryPlaceholder': 'Pick a category',
  'ingredients.form.categoryRequired': 'Pick a category.',
  'ingredients.form.baseUnitLabel': 'What unit is the price counted by? *',
  'ingredients.form.baseUnitAria': 'What unit is the price counted by?',
  'ingredients.form.baseUnitHelp': 'Whatever you pick here is what the price is compared by: pick "lb" and the price is so much per pound. Goods bought by the case, bottle or bag get a unit from this list too — how much is in one case goes in the box below.',
  'ingredients.form.baseUnitRequired': 'Pick one of the units below.',
  // ⚠️ U24 旧数据那一句。**不许砍短**：它要说清「原先按什么记、为什么作废、接下来做什么」。
  'ingredients.form.retired': 'This ingredient used to be counted by the {unit}. That no longer works: one {unit} can hold more or less, so a vendor can put less in and the unit price will not go up a cent. Pick a unit below that can be compared, then go to the details and add "1 {unit} = how much".',
  'ingredients.form.chosen': 'Picked: {unit}',
  'ingredients.form.packToggleOpen': 'Hide this',
  'ingredients.form.packToggleClosed': 'Bought by the case, pack or bag? Say how much is in one (you can do it later)',
  'ingredients.form.purchaseUnitLabel': 'What does the invoice buy it by?',
  'ingredients.form.sourceLabel': 'Vendor (you can leave this out)',
  'ingredients.form.sourceAria': 'Vendor',
  'ingredients.form.sourcePlaceholder': 'Which vendor packs it this way',
  'ingredients.form.packPending': 'Say how much is in one first, or choose "I do not know, I will do it later".',
  'ingredients.form.moreOpen': 'Hide the rest',
  'ingredients.form.moreClosed': 'More: Chinese name and note',
  'ingredients.form.nameZhLabel': 'Chinese name',
  'ingredients.form.nameZhAria': 'Chinese name',
  'ingredients.form.optional': 'Optional',
  'ingredients.form.noteLabel': 'Note',
  'ingredients.form.noteAria': 'Note',
  'ingredients.form.existing': 'This ingredient is already there: {name}',
  'ingredients.form.openExisting': 'Open the one that is already there',
  'ingredients.form.cancel': 'Cancel',
  'ingredients.form.saving': 'Saving…',
  'ingredients.form.save': 'Save this ingredient',

  // --- Categories `CategoryManager.vue` ----------------------------------
  'ingredients.category.title': 'Categories',
  'ingredients.category.close': 'Close',
  'ingredients.category.addTitle': 'Add a category',
  'ingredients.category.nameLabel': 'English name *',
  'ingredients.category.newNameAria': 'English name of the new category',
  'ingredients.category.namePlaceholder': 'For example Bakery',
  'ingredients.category.nameZhLabel': 'Chinese name',
  'ingredients.category.newNameZhAria': 'Chinese name of the new category',
  'ingredients.category.optional': 'Optional',
  'ingredients.category.kindLabel': 'Type *',
  'ingredients.category.newKindAria': 'Type of the new category',
  'ingredients.category.kindFood': 'Food',
  'ingredients.category.kindSupplies': 'Supplies',
  'ingredients.category.kindHelp': 'Supplies means takeout boxes, cleaning products and the like — things nobody eats. The Purchase Ledger export splits Food from Supplies by this.',
  'ingredients.category.add': 'Add this category',
  'ingredients.category.nameRequired': 'Type the English name of the category.',
  'ingredients.category.added': 'Category added.',
  'ingredients.category.updated': 'Category changed.',
  'ingredients.category.deleted': 'Category deleted.',
  'ingredients.category.editNameAria': 'English name of {name}',
  'ingredients.category.editNameZhAria': 'Chinese name of {name}',
  'ingredients.category.editKindAria': 'Type of {name}',
  'ingredients.category.kindChangeHelp': 'Change the type and every past purchase in this category moves to the other side of the export. That is what actually happened.',
  'ingredients.category.cancel': 'Cancel',
  'ingredients.category.save': 'Save this category',
  'ingredients.category.rename': 'Rename',
  'ingredients.category.delete': 'Delete',
  'ingredients.category.deleteAsk': 'Delete "{name}"? If any ingredient is still in this category, move those first.',
  'ingredients.category.deleteConfirm': 'Go on, delete it',
  'ingredients.category.inUse': 'Ingredients still in this category: {n}. Move them to another category first.',

  // --- Merge duplicates `IngredientMerge.vue` ----------------------------
  'ingredients.merge.title': 'Merge duplicates',
  'ingredients.merge.close': 'Close',
  'ingredients.merge.ledeBefore': 'The ingredients you pick below go into',
  'ingredients.merge.ledeAfter': '. Its name and its unit {unit} are the ones that stay.',
  'ingredients.merge.searchPlaceholder': 'Search by name for the ones to merge away',
  'ingredients.merge.searchAria': 'Search for the ingredients to merge away',
  'ingredients.merge.search': 'Search',
  'ingredients.merge.resultsAria': 'Ingredients you can pick',
  'ingredients.merge.keeper': 'This one stays',
  'ingredients.merge.loading': 'Reading the ingredients…',
  'ingredients.merge.loadMore': 'Show more',
  'ingredients.merge.tooMany': 'One merge takes {max} at most. A merge cannot be undone, so do it in a few goes.',
  'ingredients.merge.selected': 'Going into {name}: {n} of {max}',
  'ingredients.merge.previewing': 'Working it out…',
  'ingredients.merge.preview': 'See what the merge does',
  'ingredients.merge.planTitle': 'What the merge does',
  'ingredients.merge.planBlocked': 'The merge is held up',
  'ingredients.merge.planCounts': 'Purchases to move: {purchases}. Invoice lines to move: {lines}.',
  'ingredients.merge.planSource': '{name} — purchases: {purchases}, invoice lines: {lines}',
  // ⚠️ 这三条是后端 `notes` 的英文替身，**由结构化字段派生**，不印服务端那几句中文
  //    （见本文件顶上的说明）。一个字都不许砍短：`ux-rules.md` 第 3 条。
  'ingredients.merge.noteIrreversible': 'A merge cannot be undone. The other ingredients are deleted, and their purchases and invoice lines go under the one you keep.',
  'ingredients.merge.noteDuplicateSpecs': 'Both sides have the exact same pack entry (same vendor, same packing unit, same size, same unit for the price). The copy is dropped — a copy, not a fact.',
  'ingredients.merge.noteUnitChange': '{name} used to be compared by {from}; after the merge it is compared by {to}. The amounts on past purchases do not change.',
  'ingredients.merge.blockSelf': 'An ingredient cannot be merged into itself.',
  'ingredients.merge.blockPackSpec': 'These two ingredients hold different old unit conversions, so they cannot be merged yet.',
  'ingredients.merge.blockUnit': '{from_name} uses {from} and {to_name} uses {to}. Those two units cannot be converted into each other, so they cannot be merged.',
  'ingredients.merge.blockAtPackSpec': 'The old unit conversions on {name} have to be sorted out first.',
  'ingredients.merge.blockAtUnit': '{name} uses {from}; the ingredient you are keeping uses {to}.',
  'ingredients.merge.blockAtItem': 'the ingredient you picked',
  'ingredients.merge.merging': 'Merging…',
  'ingredients.merge.confirm': 'Go on, merge them',
  'ingredients.merge.failed': '{message} Work the merge out again.',
  'ingredients.merge.doneTitle': 'Merged into {name}',
  'ingredients.merge.doneCounts': 'Purchases moved: {purchases}. Invoice lines moved: {lines}.',
  'ingredients.merge.done': 'Done',

  // --- Ingredient picker `IngredientPicker.vue` --------------------------
  'ingredients.picker.titleSuggest': 'Ingredients it suggests',
  'ingredients.picker.titleLibrary': 'Pick an ingredient',
  'ingredients.picker.close': 'Close',
  'ingredients.picker.note': 'Found it? Press "Pick". The list never decides for you.',
  'ingredients.picker.searchAriaSuggest': 'Search for suggested ingredients',
  'ingredients.picker.searchAriaLibrary': 'Search the ingredients',
  'ingredients.picker.searchPlaceholderSuggest': 'Type a name for close matches; clear it for recent and usual',
  'ingredients.picker.searchPlaceholderLibrary': 'Search the English name, the Chinese name or the pack',
  'ingredients.picker.loading': 'Looking for ingredients…',
  'ingredients.picker.retry': 'Try again',
  'ingredients.picker.groupMatches': 'Name matches',
  'ingredients.picker.groupRecent': 'Recent',
  'ingredients.picker.groupFrequent': 'Usual',
  'ingredients.picker.noMatch': 'Nothing matches. Try another name, or add a new one.',
  'ingredients.picker.noRecords': 'Nothing here yet.',
  'ingredients.picker.reasonExact': 'Exact match',
  'ingredients.picker.reasonPrefix': 'Starts the same',
  'ingredients.picker.reasonContains': 'Name contains it',
  'ingredients.picker.reasonFuzzy': 'Close match',
  'ingredients.picker.reasonMerged': 'Old name, already merged',
  'ingredients.picker.reasonRecent': 'Bought recently',
  'ingredients.picker.reasonFrequent': 'Bought often',
  'ingredients.picker.mergedNote': 'The old name "{old}" was merged into "{name}".',
  'ingredients.picker.history': 'Bought {n} times · last bought {date}',
  'ingredients.picker.select': 'Pick',
  'ingredients.picker.selectAria': 'Pick {name}',
  'ingredients.picker.empty': 'Nothing matches.',
  'ingredients.picker.loadingMore': 'Loading…',
  'ingredients.picker.loadMore': 'Show more',
  'ingredients.picker.moreFailed': '{message} You can try showing more again.',

  // --- Unit picker `UnitPicker.vue` --------------------------------------
  'ingredients.unitPicker.loading': 'Reading the units…',
  'ingredients.unitPicker.retry': 'Try the units again',
  'ingredients.unitPicker.needsChoice': 'No usable unit came off the original. Pick one.',
  'ingredients.unitPicker.emptyCatalog': 'The unit list is empty. Press try again above.',
  'ingredients.unitPicker.optionAria': '{label}: {unit}',

  // --- What's in one case `PackSpecConfirm.vue` --------------------------
  //
  // ⚠️ 「一箱里有多少」**保持成句**（`PRODUCT.md` 2026-12-26 第 3 次拍板）：
  // 标题就是 `What's in one case?`，不缩成 `Pack size` / `Case size`。
  'ingredients.pack.titleUnit': "What's in one {unit}?",
  'ingredients.pack.titleGeneric': "What's in one case or one pack?",
  'ingredients.pack.titleBaseUnit': 'What unit is the price counted by?',
  'ingredients.pack.someUnit': 'the unit you picked',
  'ingredients.pack.needPurchaseUnit': 'Pick what it was bought by first (case, pack, bottle…), then say what is in one.',
  'ingredients.pack.needBaseUnit': 'Settle what unit the price is counted by for this ingredient first, then say what is in one {unit}.',
  'ingredients.pack.loading': 'Reading what was written down before…',
  'ingredients.pack.retry': 'Try again',
  'ingredients.pack.unknownUnit': 'The app does not know this buying unit. Check what the original says.',
  'ingredients.pack.sameUnit': 'Bought by the {unit}, and the price is counted by the {base} — the buying unit and the price unit are the same one, so there is nothing to fill in here. To compare by weight instead, change this ingredient to grams or kilograms first.',
  'ingredients.pack.notPackaging': 'Bought by the {unit}, price counted by the {base}. Nothing to fill in here. To compare by weight instead, change this ingredient to grams or kilograms first.',
  'ingredients.pack.legacyBase': 'This ingredient used to be priced by the {unit}. To see whether the price went up or down, say below how much is in one {unit} and pick a unit that can be compared, such as grams or pounds.',
  'ingredients.pack.lede': 'Bought by the {unit}, and what one {unit} costs is kept as it is. To compare it with other vendors, the app also needs to know how much {base} is in one {unit}.',
  'ingredients.pack.existing': 'Written down before: 1 {unit} = {size} {packUnit}{source}.',
  'ingredients.pack.existingSource': ' ({name})',
  'ingredients.pack.candidate': 'The original says "{text}", which looks like 1 {unit} = {size} {packUnit}. Please check it.',
  'ingredients.pack.chosenConfirmed': 'This one goes down as {text}.',
  'ingredients.pack.chosenFallback': 'what you just typed',
  'ingredients.pack.chosenUnknown': 'This one goes in without saying what is in one {unit}. It can still be recorded; the app just cannot work out {what} for now.',
  'ingredients.pack.chosenUnknownLegacy': 'a unit price you can compare',
  'ingredients.pack.chosenUnknownPerBase': 'what one {base} costs',
  'ingredients.pack.chosenExisting': 'This one goes down the way it was written down before.',
  'ingredients.pack.keptExisting': 'This one keeps what was written down before. Nothing to check.',
  'ingredients.pack.levelLead': '1 {unit} =',
  'ingredients.pack.levelAria': "What's in one {unit}",
  'ingredients.pack.levelPlaceholder': 'For example 24',
  'ingredients.pack.levelNoUnit': 'No unit picked yet',
  'ingredients.pack.dropLevel': 'Take this step out',
  'ingredients.pack.levelPickerLabel': "What's inside one {unit}",
  'ingredients.pack.addLevel': 'Add one more step',
  'ingredients.pack.addLevelLong': "Add one more step: say what's in one {unit}",
  'ingredients.pack.evidenceAria': 'The pack as printed on the original',
  'ingredients.pack.evidencePlaceholder': 'The pack as printed on the original, if you want',
  'ingredients.pack.reasonAria': 'Why the pack changed',
  'ingredients.pack.reasonPlaceholder': 'For example the vendor moved to 500 g bags',
  'ingredients.pack.badNumber': 'Line {n} needs a number above 0, four decimals at most.',
  'ingredients.pack.noUnitAt': "Line {n} has no unit picked yet: what's inside one {unit}.",
  'ingredients.pack.cannotCollapse': 'This chain still does not work out to a price per unit. Check the lines above.',
  'ingredients.pack.confirm': 'This one goes down like this',
  'ingredients.pack.useExisting': 'Keep the old one instead',
  'ingredients.pack.unknown': 'I do not know, I will do it later',
  'ingredients.pack.editExisting': 'Packed differently this time? Change it',
  'ingredients.pack.editChosen': 'Change what you just typed',
  // 服务端折链结果的英文替身，按结构化字段重拼（见本文件顶上的说明）。
  'ingredients.pack.chainText': '1 {unit} = {text}',
  'ingredients.pack.needsMoreLevels': 'This chain stops at the {from}, and the price is counted by the {to}: how much {to} is in one {from} has to be said once. Add one more step, "1 {from} = how much {to}".',
  'ingredients.pack.incompatible': 'This chain stops at the {from}, and the price is counted by the {to}. Those two cannot be converted: without a density, volume does not turn into weight or the other way round. Change the unit on the last step, or move this ingredient to a price unit of the same kind.',

  // --- Change a pack already written down `PackSpecEditor.vue` -----------
  'ingredients.specEditor.title': "When it's bought by the case, bag or bottle, what's in one",
  'ingredients.specEditor.loading': 'Reading what was written down before…',
  'ingredients.specEditor.retry': 'Try again',
  'ingredients.specEditor.empty': 'Nothing written down yet. Next time this is bought by the case or by the bag, the app asks once what is in one, and what you type lands here.',
  'ingredients.specEditor.edit': 'Change it',
  'ingredients.specEditor.forSource': 'This is how "{name}" packs it. Other vendors go by the any-vendor entry.',
  'ingredients.specEditor.anySource': 'Any vendor.',
  'ingredients.specEditor.notReaching': 'This chain stops at "{last}" and never gets to {base}, so purchases bought by the {unit} have no price yet. Press "Change it" and add one more step.',
  'ingredients.specEditor.editingHead': '1 {unit} = ?',
  'ingredients.specEditor.levelLead': '1 {unit} =',
  'ingredients.specEditor.levelAria': "What's in one {unit}",
  'ingredients.specEditor.levelPlaceholder': 'For example 24',
  'ingredients.specEditor.levelNoUnit': 'No unit picked yet',
  'ingredients.specEditor.dropLevel': 'Take this step out',
  'ingredients.specEditor.levelPickerLabel': "What's inside one {unit}",
  'ingredients.specEditor.addLevel': 'Add one more step',
  'ingredients.specEditor.addLevelLong': "Add one more step: say what's in one {unit}",
  // ⚠️ 这句话**不许砍短**（`ux-rules.md` 第 3 条）：它说清了这一下动什么、不动什么。
  'ingredients.specEditor.scopeNote': 'A change here only counts for purchases from now on. What is already recorded for this ingredient keeps the pack confirmed at the time; not one of them moves.',
  'ingredients.specEditor.badNumber': 'Line {n} needs a number above 0, four decimals at most.',
  'ingredients.specEditor.noUnitAt': "Line {n} has no unit picked yet: what's inside one {unit}.",
  'ingredients.specEditor.cannotCollapse': 'This still does not work out to a price per unit. Check the lines above.',
  'ingredients.specEditor.saving': 'Saving…',
  'ingredients.specEditor.save': 'Save this',
  'ingredients.specEditor.cancel': 'Cancel',
  'ingredients.specEditor.saved': 'Changed to: {text}. Purchases bought by the {unit} go by this from now on; nothing already recorded moved.',

  // --- Server-side footnotes in the ingredient picker (round 4) ----------
  //
  // ⚠️ 「后端来的中文」的一处。形状是闭集（三种），前端查表换成英文；
  // 对不上形状时原样回显后端那句，不编一句假的。
  'ingredients.picker.noteMerged': '{raw}',
  'ingredients.picker.noteTooMany': '{raw}',
  'ingredients.picker.noteFrequentWindow': '{raw}',
  'ingredients.picker.noteMergedText': '"{old}" was merged into "{name}", so what you see is the merged one.',
  'ingredients.picker.noteTooManyText': 'There are a lot of ingredients, so this list may not hold everything. If what you want is not here, type a more exact name.',
  'ingredients.picker.noteFrequentWindowText': '"Often used" counts purchases from {since} on (the last {days} days). Purchases with no date cannot make this list; they still show under "Recent".',
}
