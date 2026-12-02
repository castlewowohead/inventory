"""食材库：食材、分类、单位、名称匹配与合并。

**本包是单位与名称词表的 owner。** `ingredients.py` 持有 `BASE_UNITS`、
`BASE_UNIT_SYNONYMS`、`PACKAGING_UNITS`、`PACKAGING_UNIT_SYNONYMS` 与
`normalize_name`，包内 `units.py` / `matching.py` / `merging.py` /
`suggestions.py` 以及包外的 `purchasing` / `invoicing` / `intake` 都 import 它，
**它一个都不 import 回来**。所以模糊匹配写不进 `ingredients.py`——那会是循环
import，不是风格问题。

依赖方向：catalog → shared，到此为止。catalog **不依赖** purchasing、invoicing、
spreadsheets、intake 中的任何一个。
"""
