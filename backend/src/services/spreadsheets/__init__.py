"""表格进出：用表格导入建待审核草稿，以及 E01 / E03 / E04 的导出成形。

Excel 是输入，不是编辑器：导入建的是草稿，改数据要回程序里改。`parsing.py` 做字段
映射与保守的精确规范化（原单元格与问题作为证据留着，缺的值不从别的值推），
`service.py` 做草稿落库与导出表的版式成形。xlsx / csv 的字节级读写在
`integrations/spreadsheets.py`，不在本包。

依赖方向：spreadsheets → invoicing、purchasing、catalog、shared。
"""
