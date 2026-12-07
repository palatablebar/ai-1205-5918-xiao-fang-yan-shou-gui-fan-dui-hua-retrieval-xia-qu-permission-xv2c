# 技术规格说明书 · `fire_code_rag`

## 1. 系统架构与有向无环依赖（DAG）

系统由 `core/fire_wal_store.py` 与 7 个物理隔离的领域子包组成，依赖关系为严格 DAG：

1. `fire_dialog_rewriter`（仅依赖标准库）：多轮建筑属性继承与全角/Emoji/组合字符 UTF-8 字节偏移对齐。
2. `district_acl_pruner`（依赖 `core`）：支队/大队辖区及涉密等级前置裁剪与 `config_hash` 绑定缓存。
3. `code_revision_chain`（依赖 `core`）：半开区间 `[eff_from, eff_to)` 裁决、重叠窗口检测与时间线缓存。
4. `clause_hybrid_retriever`（依赖 `core`、前三者公开 `contracts`）：稀疏 BM25 + 32 维语义余弦打分、max-shift Softmax、空集合安全返回与自由能 OOD 拒识。
5. `citation_grounding_check`（依赖 `core`、修订链与检索 `contracts`）：逐句引文 span 与字节偏移精确核查。
6. `fire_rag_transcript`（依赖 `core` 及上游 `contracts`）：多阶段 `config_hash` 校验、SQLite 持久化与 `tempfile + os.replace` 原子 JSON 导出。
7. `fire_corpus_version_db`（依赖 `core` 及 `district_acl_pruner`、`code_revision_chain`、`fire_rag_transcript` 公开 `service`）：SQLite WAL `BEGIN IMMEDIATE` 乐观锁修订/废止/回退及 `config_hash` 广播。

## 2. 数学公式与数值容限

- **Max-shift Softmax 与 LogSumExp**：
  给定温度 $T > 0$ 与打分向量 $z \in \mathbb{R}^N$：
  $$m = \max_i (z_i / T), \quad \text{LSE}(z/T) = m + \ln \sum_{i=1}^N e^{z_i / T - m}, \quad P_i = \frac{e^{z_i / T - m}}{\sum_{j=1}^N e^{z_j / T - m}}$$
  相对 50 位 `Decimal` 高精度参考实现的最大绝对误差容限：$\le 10^{-6}$。
- **归一化自由能 OOD 门限**：
  $$E_{\text{norm}}(x) = -T \left(\text{LSE}(z/T) - \ln N\right)$$
  当 $E_{\text{norm}}(x) > 0.45$ 且最大稀疏/语义对齐度 $< 0.40$ 时，触发 `OOD_OUT_OF_DOMAIN` 拒识。
- **期望校准误差（ECE）**：按 10 个等宽置信度分桶统计加权平均 $|\text{acc}(B_m) - \text{conf}(B_m)|$，空桶自动跳过。

## 3. 状态迁移与版本广播机制

1. 语料库在 `corpus_meta` 表维护单调递增 `revision` 与 24 位十六进制 SHA-256 `config_hash`。
2. 任何 `REVISE`、`REVOKE`、`ROLLBACK` 操作必须在 `BEGIN IMMEDIATE` 事务内校验 `expected_revision == current_revision`，否则回滚并返回 `409 STALE_REVISION_CONFLICT`。
3. 提交成功后立即调用下游三模块的 `on_corpus_config_updated(to_revision, new_config_hash)` 使旧缓存失效，并在后续请求中校验 `expected_config_hash` 一致性。

## 4. 退化原因码表

| 原因码 | HTTP 状态 | 触发条件 |
|---|---:|---|
| `OK` | 200 | 检索、核查与台账记录正常完成 |
| `EMPTY_AUTHORIZED_CORPUS` | 200 | 前置 ACL 或生效窗口裁剪后无可用在效条文 |
| `OOD_OUT_OF_DOMAIN` | 200 | 提问超出消防验收规范范围触发自由能拒识 |
| `STALE_REVISION_CONFLICT` | 409 | 修订/废止/回退/ACL 策略更新提交的 `expected_revision` 落后于库内版本 |
| `STALE_CONFIG_HASH_MISMATCH` | 409 | 调用方或中间阶段持有的 `config_hash` 与当前激活版本不一致（辖区规则更新/回滚后旧权限判定即以此码失效） |
| `REVISION_INTERVAL_OVERLAP` | 409 | 同条款号、同标准体系且适用辖区相交的版本存在生效区间 `[eff_from, eff_to)` 重叠 |
| `ACL_JURISDICTION_DENIED` | 403 | 密级不足、角色未知，或支队/大队在生效辖区树上不相属（越权问询在召回前硬拦截） |
| `GROUNDING_REVOKED_CLAUSE_CITED` | 200 | 核查单引用了已废止或已替代条文 |
| `GROUNDING_SPAN_MISMATCH` | 200 | 核查单引文片段或字节偏移与原文不一致 |

## 5. 标准体系、辖区树与同号冲突隔离规则

- **标准体系分类**：标准编号去空格大写后以 `GB` 开头者归入国标体系（`NATIONAL`），其余（地方 `DB`、省/支队细则如 `HZ-XF-2025`、`ZJ-SEC-2025`）归入地标体系（`LOCAL`），由 `core/standards.py` 统一判定。
- **主引文排序**：同一核查依据单中国标条文恒为主引文（`citation_role=PRIMARY`）排首位，作为统一审查基线；同号并行适用的地标条文标注 `LOCAL_SUPPLEMENT`（本地验收例外/补充），核查单分别写明国标与地标各自管辖范围。无国标候选时，首位地标条文作为主引文。
- **辖区树相属校验**：`district_acl_pruner` 在召回前依据生效 `jurisdiction_tree` 校验 `principal` 的大队必须挂在其支队节点下；不相属（含未登记支队）直接抛 `ACL_JURISDICTION_DENIED`（403），角色的跨大队授权不得绕过该校验。
- **辖区规则版本失效**：ACL 策略通过 `POST /api/v1/fire-rag/acl/policy-update` 在 `BEGIN IMMEDIATE` 事务内替换并重算 `config_hash`，向三模块广播失效；策略同时持久化于 `acl_policy_state` 表，`ROLLBACK` 时随快照一并恢复。旧 `config_hash` 的权限判定在后续请求中以 409 拒绝，不得复用。
- **同号重叠隔离**：`detect_overlap_conflicts` 仅在同条款号、**同标准体系**且**适用辖区相交**（支队、大队两维度均相交，`*` 为全域）时判定硬冲突并隔离双方；跨体系或辖区不相交的重叠标记 `is_conflict=False`，记入 `isolated_overlap_ids` 但条文仍可在各自体系/辖区内召回。
