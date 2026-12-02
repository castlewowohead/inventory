"""单张单据：上传 → 识别 → 逐行审核 → 确认入账。

`extraction.py` 负责识别那一段（真实 OCR 的分流、分层校验、上限与草稿写入），
`invoices.py` 负责审核与确认——确认过的行才调用 purchasing 写进采购台账。
单据的整体状态由各行状态派生，不单独存一列。

依赖方向：invoicing → purchasing、catalog、shared。
"""
