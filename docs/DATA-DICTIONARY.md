# 数据字典 · `fire_code_rag`

## 1. 核心实体字段定义

### 1.1 消防条文记录（`clause_versions`）

| 字段名 | 类型 | 约束/格式 | 说明 |
|---|---|---|---|
| `clause_id` | `TEXT` | 主键，非空 | 规范条文唯一版本标识（如 `GB55037-2022-4.1.4`） |
| `clause_code` | `TEXT` | 非空 | 条款编号（如 `4.1.4`），用于修订链分组与精确匹配 |
| `standard_code` | `TEXT` | 非空 | 国家或地方标准编号（如 `GB 55037-2022`） |
| `version_tag` | `TEXT` | 非空 | 版本标签（如 `2022.v1`） |
| `status` | `TEXT` | `ACTIVE` / `SUPERSEDED` / `REVOKED` | 条文生命周期状态 |
| `eff_from` | `TEXT` | ISO-8601 UTC 时间戳 | 生效起始时刻（闭端，含） |
| `eff_to` | `TEXT` | ISO-8601 UTC 或 `NULL` | 失效截止时刻（开端，不含；`NULL` 表示长期有效） |
| `supersedes_id` | `TEXT` | 可空 | 被本版本替代的旧条文 `clause_id` |
| `brigade_scope` | `TEXT` | `*` 或支队编号 | 允许访问的支队辖区范围 |
| `battalion_scope` | `TEXT` | `*` 或大队编号 | 允许访问的大队辖区范围 |
| `clearance_level` | `TEXT` | `NONE` / `PUBLIC_CODE` / `LOCAL_DETAIL` / `CLASSIFIED_SITE` | 所需最高涉密/辖区访问级别 |
| `raw_text` | `TEXT` | UTF-8 原文 | 条文正文原串，供 span 切片与字节偏移核查 |

### 1.2 实体偏移映射（`EntitySpan`）

| 字段名 | 类型 | 说明 |
|---|---|---|
| `orig_char_start` / `orig_char_end` | `int` | 原始 Python 字符串半开字符区间 `[start, end)` |
| `orig_byte_start` / `orig_byte_end` | `int` | 原始文本 UTF-8 编码半开字节区间 `[byte_start, byte_end)` |
| `raw_substring` | `str` | 按 `orig_byte_start:orig_byte_end` 解码还原的原文子串 |

### 1.3 版本控制与台账表

- `corpus_meta`：单行激活表（`id=1`），保存当前 `revision`、`config_hash`（24 位 SHA-256 前缀）、`updated_at`、`note`。
- `corpus_snapshots`：按 `revision` 保存完整条文与 ACL 策略快照，支持任意历史版本回退。
- `acl_policy_state`：单行激活表（`id=1`），保存当前生效辖区树/密级策略 JSON；经 `acl/policy-update` 替换并在 `ROLLBACK` 时随快照恢复。未写入前回退读取 `configs/fire_acl_policies.json`。
- `version_events`：记录每次 `SEED`、`REVISE`、`REVOKE`、`ROLLBACK`、`ACL_POLICY_UPDATE` 的前后版本号、`config_hash` 与操作原因。
- `transcript_ledger`：保存每次问询的完整多阶段审计 JSON 载荷，支持原子文件导出。

### 1.4 标准体系与引文治理字段

| 字段名 | 所属对象 | 取值/说明 |
|---|---|---|
| `standard_family` | `RetrievalCandidate` / `AclPruneDecision` / `MemoSentence` | `NATIONAL`（GB 国标）或 `LOCAL`（地标/辖区细则），由标准编号前缀统一判定 |
| `citation_role` | `MemoSentence` | `PRIMARY`（主引文，国标优先排首位）/ `LOCAL_SUPPLEMENT`（地标本地验收例外补充）/ `NATIONAL_SUPPORTING`（国标配套条文） |
| `jurisdiction_note` | `MemoSentence` | 该引文适用辖区的可读描述（`支队/大队`，`*` 渲染为全域） |
| `primary_citation_id` | `GroundingAuditResult` / `TranscriptRecord` | 核查单主引文 `clause_id` |
| `dual_standard_applied` | `GroundingAuditResult` / `TranscriptRecord` | 本单是否同时引用国标与地标 |
| `national_governance_note` / `local_governance_note` | `GroundingAuditResult` | 分别说明国标统一审查基线与地标本地验收例外的管辖范围 |
| `jurisdiction_tree_validated` | `AclPruneResult` | 本次裁剪是否在生效辖区树上完成支队/大队相属校验 |
| `is_conflict` / `same_standard_family` / `jurisdiction_overlap` | `OverlapConflict` | 同号重叠是否硬冲突、是否同标准体系、辖区是否相交 |
| `isolated_overlap_ids` | `RevisionFilterResult` | 跨体系或跨辖区隔离（非硬冲突）、仍可召回的条文 ID |

## 2. 时区与半开区间约定

- 所有输入时间戳（含 `+08:00` 与 `Z`）在进入修订链裁决前统一转换为 UTC。
- 有效窗口严格定义为半开区间 $[t_{\text{from}}, t_{\text{to}})$：满足 $t_{\text{from}} \le t_{\text{query}} < t_{\text{to}}$ 方为当期生效。
