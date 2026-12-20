# Inventory agent 入口

本仓库的工作对象是根目录的 `backend/` 与 `frontend/`。旧的外部参考项目 `restaurant-erp/`、`kitchen-ledger/` 已删除，文档与代码注释里出现的这两个名字只是历史出处说明，别去找这两个目录。

- 需求对齐、范围或验收：读 `backend/docs/imp_notes.md`；多文件录入任务可参考 `backend/docs/multifiles.md`。
- 开发计划或任务拆分：可参考 `backend/docs/stru_dev.md` 和 `backend/docs/impl_record.md` 中对应步骤；skill 选择见 `agent-skills.md`。
- 修改后端结构或业务规则：读 `backend/docs/struct.md` 和 `backend/README.md` 中相关章节；前端任务读 `frontend/README.md`。只读取涉及的模块。
- 跨会话交接、agent 指令或 skill 设计：按 `agent-skills.md` 选择对应 skill，再读该 skill 的 `SKILL.md`。

`multifiles.md`、`stru_dev.md`、`impl_record.md` 是过去开发时的留档，不保证与现状一致——只当线索用，结论以代码和实跑为准，发现与现状不符时指出来，别照着过时描述动手。

⚠️ `imp_notes.md`、`stru_dev.md`、`impl_record.md` 这三份**只存在于开发机上，不在交付的仓库里**（它们引用了真实客户的单据与供应商）。从 clone 出来的仓库工作时，它们打不开是正常的，别去找——以 `backend/docs/struct.md`、`backend/README.md`、`backend/docs/deploy.md` 和代码本身为准。

每项工作以可核对的产出和验证结果结束；需求、实现与文档有分歧时，指出具体分歧并确认决策归属。
