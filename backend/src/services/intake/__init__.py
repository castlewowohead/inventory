"""多文件整理批次（多文件计划 M02–M08）：混合上传后按「采购日 + 商家」整理，再送审。

一条流水线，按阶段分文件：`batches.py` 定事务边界与读写原语，`ingest.py` 管字节与
页，`spreadsheets.py` 管表格行入批次，`recognition.py` 产候选，`suggestions.py` 出
商家记忆与相似堆，`moves.py` 管手工归组与撤销，`projection.py` 把内容派生成组，
`reviews.py` 把整理好的组送进 invoicing 的审核。

两条贯穿本包的约定：**系统建议与人工确认分两处**（候选在 `intake_item_candidates`，
人的决定在 `intake_items.decided_*`，再有把握的候选也不会自己变成决定）；
**日期/商家组的成员名单不落表**，它是 `(实际采购日, 规范化来源)` 的分组结果。

依赖方向：intake → spreadsheets、invoicing、purchasing、catalog、shared。
本包是 service 分层的最上层，没有任何包依赖它。
"""
