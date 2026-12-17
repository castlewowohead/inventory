# Inventory 的 skill 选择索引

按任务选一条路径，再读已安装 skill 对应的 `SKILL.md`。本表只记录触发、依赖、产出与本项目的入口；具体步骤以 skill 本身为准。工程类 skill 首次使用前运行 `setup-matt-pocock-skills`，配置议题来源、标签和文档位置；配置前先核对本仓库现有约定。


| Skill | 何时使用 | 依赖与产出；本项目关联 |
| --- | --- | --- |
| `ask-matt` | 不确定该走哪条 skill 流程 | 入口路由；根据当前任务选后续 skill。 |
| `setup-matt-pocock-skills` | 首次采用工程工作流 | 需要项目经理决定议题来源等；产出项目级配置，先对照现有 `backend/docs/`。 |
| `grill-me` | 项目经理要澄清想法或方案 | 调用 `grilling`；产出已解决与待决的决策树，适合新需求早期。 |
| `grilling` | 需要深入追问范围、取舍、边界 | 被 `grill-me`、`grill-with-docs` 等复用；产出决策记录。 |
| `grill-with-docs` | 对齐需求同时沉淀术语与决策 | 依赖 `grilling`、`domain-modeling`；产出术语和 ADR，先核对 `imp_notes.md`。 |
| `domain-modeling` | 食材、采购、单据等术语有歧义 | 产出或修订术语表、ADR；先查 `imp_notes.md` 与现有模型。 |
| `to-spec` | 讨论已足够明确，需要可执行规格 | 依赖已对齐的需求和议题位置；产出规格，核对 `imp_notes.md`、相关计划。 |
| `to-tickets` | 需要把规格拆成有阻塞关系的任务 | 依赖规格或计划；产出任务与依赖边，核对 `stru_dev.md`。 |
| `triage` | 新议题或外部 PR 需要归类、核验 | 依赖议题来源与标签配置；产出可交给 agent 的任务说明。 |
| `wayfinder` | 长期目标跨多个会话、关键决策尚未确定 | 依赖议题来源；产出决策任务地图，适合较大产品阶段。 |
| `prototype` | 审核流程或界面状态模型尚不确定 | 产出可讨论的临时原型；对照 `multifiles.md` 和前端现状。 |
| `impeccable` | `frontend/` 页面或组件需要 UX 评审、可访问性与响应式审计或针对性改进 | 按需选 `critique`、`audit` 等流程，产出问题证据或修订与验证；Codex 用 `$impeccable`，Claude 可用 `/impeccable critique` 或 `/impeccable audit`。 |
| `frontend-design` | 新建或重塑 `frontend/` 界面时需要确定视觉方向 | 依据库存业务与用户任务规划配色、字体和布局，产出有针对性的设计与实现；Codex 用 `$frontend-design`，Claude 读 `.claude/skills/frontend-design/SKILL.md`。 |
| `research` | 需要外部技术、业务或 API 事实 | 产出有来源的研究文档；只在问题与本产品范围有关时使用。 |
| `implement` | 已有单个规格或任务需要落地 | 依赖任务与相关代码约定，按需使用 `tdd`、`code-review`；产出代码与验证。 |
| `implement-spec` | 一组有依赖关系的任务要整体实施 | 依赖规格及任务图，编排实施与复查；产出完整实现。 |
| `tdd` | 用户指定测试先行或集成测试 | 产出红绿重构证据；使用 `backend/tests/` 或对应前端测试。 |
| `diagnosing-bugs` | 上传、OCR、审核或价格计算出错 | 产出可复现原因、修复与回归验证。 |
| `code-review` | 分支、PR 或阶段改动需要审查 | 依赖固定比较点与规格；产出规范和需求两轴结论，参考 `struct.md`。 |
| `codebase-design` | 模块边界、接口或可测试性要改 | 产出设计判断；以 `struct.md` 的分层约定为起点。 |
| `improve-codebase-architecture` | 主动寻找值得调整的模块 | 依赖代码现状与 `codebase-design`；产出候选报告与决策。 |
| `pr` | 要撰写 PR 描述 | 依赖变更和验证结果；产出 PR 正文。 |
| `retro` | 一轮开发结束，需改善 agent 工作环境 | 依赖本轮证据；产出改进建议。 |
| `handoff` | 跨会话或换 agent 接手 | 产出当前状态、已定决策、下一步与验证的交接文档。 |
| `to-questionnaire` | 关键决定需餐厅方、导师等回答 | 产出可异步填写的问题单；把待答问题与产品范围关联。 |
| `writing-for-agents` | 修改 `AGENTS.md`、创建 skill 或 agent 文档 | 产出短入口及按需文档；保持任务触发条件清楚。 |
| `wizard` | 凭据、部署或迁移含人工操作 | 产出供人执行的交互向导；参考 `backend/docs/deploy.md`。 |
| `teach` | 用户要系统学习本项目相关概念 | 产出分阶段教学资料。 |
| `wait-what` | 用户指出解释未讲清楚 | 产出用项目术语重述的说明。 |


完成任何路径前，核对产出与原任务的验收条件；若结论改变现有产品或架构约定，指出应更新的权威文档。
