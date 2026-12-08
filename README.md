# 【S3-SALES-030】会员空间平台 · 价格规则表的维护、发布校验与版本对比接口

价格规则集（`draft` / `published` / `archived`）的后端实现：会所负责人与 `sys_admin` 维护草稿并发布，
招商顾问与主管只读当前生效版本；发布前跑 6 条校验（失败返回 422，逐条列出错误路径与中文原因），
发布时把原 `published` 版本归档为 `archived`，并记录 `published_by` / `published_at`；
两版本对比接口逐项列出产品单价、底价、免租天数与各折扣段的差异。

- 技术栈：Python 3.11+ · FastAPI · SQLAlchemy 2 · Alembic · PostgreSQL 16
- 交付物：接口代码、发布校验器、接口测试（HTTP 层 + 领域层）、OpenAPI 描述（`docs/openapi.json`）、README
- 本单未接的上游：S2-IAM（身份、角色与数据范围）——用请求头桩代替，见「对接点」

## 1. 目录

```
app/
  api.py            # 路由、身份依赖、状态码映射
  iam.py            # 网关签名身份（HMAC-SHA256）：验签、过期、角色；没有任何旁路模式
  limits.py         # 不可信 JSON 的硬上限：字节/嵌套深度/条目数/类型 + 有界拷贝
  middleware.py     # 路由前的 ASGI 守卫：请求体超限 413、JSON 嵌套过深 422
  main.py           # 应用工厂、异常处理器（422/409/403/404 统一响应体）
  models.py         # sales_price_rule_sets（UUID / org / site / 审计列 / 软删除）
  price_rules.py    # 6 条发布校验、状态迁移、版本号分配、版本对比
  schemas.py        # 请求/响应模型
  config.py         # 只从环境变量读配置（DATABASE_URL / APP_TIMEZONE）
  db.py             # engine / session 工厂
migrations/versions/0001_price_rule_sets.py   # 唯一的 schema 来源（含 downgrade）
tests/              # test_api.py(38) · test_price_rules.py(36) · test_adversarial.py(21) · test_iam.py(18)
                    # test_limits.py(11) · test_migrations.py(6) · test_disclosure.py(7) · test_offline_import.py(2)
SECURITY.md         # 披露与保密说明：仓库里有什么/没有什么、身份机制为何可公开、私有化选项
scripts/            # test.sh（本地闸门）· demo.py · export_openapi.py · pg_start/pg_stop · reset_schema
docs/               # openapi.json · qa-review.md · demo-output.txt · test-results.txt
                    # offline_soltest.py（`python docs/offline_soltest.py` → 7/7 checks passed，无数据库、无 pytest）
.github/workflows/ci.yml
```

## 2. 运行与测试

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

export DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:5432/<db>'
export IAM_SHARED_SECRET='<与身份网关共享的 32+ 字符密钥>'
export APP_TIMEZONE=Asia/Shanghai          # 可选，默认即 Asia/Shanghai
python -m alembic upgrade head             # schema 只由 Alembic 管理，不使用 create_all

uvicorn app.main:app --port 8000           # /docs 为交互式 API 文档
python -m pytest -v                        # 139 passed（需要真实 PostgreSQL 16）
python docs/offline_soltest.py             # 离线校验 6 条规则：7/7 checks passed，无需数据库、无需 pytest
python -m scripts.demo                     # 端到端演示：草稿→发布→新版本→422→对比（输出见 docs/demo-output.txt）
python -m scripts.export_openapi           # 重新生成 docs/openapi.json
```

本地一条命令的质检闸门（自带一次性 PostgreSQL 16.4 集群，跑完即停，见 §11）：

```sh
sh scripts/test.sh     # ruff → mypy → alembic up/down/up → pytest 139 passed
```

CI 使用 GitHub Actions 的 `postgres:16` 服务容器，步骤与本闸门一致，见 `.github/workflows/ci.yml`。

## 3. 接口

所有路径前缀 `/api/sales/price-rule-sets`。身份由网关签名（§4），文档默认要求 `X-Principal` + `X-IAM-Signature`。

| 方法 | 路径 | 说明 | 角色 | 成功 | 失败 |
| --- | --- | --- | --- | --- | --- |
| GET | `/api/sales/price-rule-sets` | 列表：状态、生效日期，可按 `site_id`/`status` 过滤并分页（`limit`≤200） | 四种角色 | 200 | 401/403/404/422 |
| POST | `/api/sales/price-rule-sets` | 新建草稿；`copy_from` 从同站点某版本复制明细 | `site_lead`/`sys_admin` | 201 | 401/403/404/422 |
| GET | `/api/sales/price-rule-sets/{id}` | 详情（含全部明细） | 四种角色 | 200 | 401/403/404 |
| PUT | `/api/sales/price-rule-sets/{id}` | 整组替换明细（产品单价与底价、租期折扣、付款周期调整、数量折扣、免租规则、押金月数） | `site_lead`/`sys_admin` | 200 | **409**（非 draft）/403/404/422 |
| POST | `/api/sales/price-rule-sets/{id}/publish` | 校验通过后发布；原 `published` 置 `archived` | `site_lead`/`sys_admin` | 200 | 409/422/403/404 |
| GET | `/api/sales/price-rule-sets/diff?from=&to=` | 逐项列出两个版本的差异 | 四种角色 | 200 | 404/422 |
| GET | `/api/sales/price-rule-sets/current?site_id=` | 当前生效（published）版本 | 四种角色 | 200 | 404 |
| DELETE | `/api/sales/price-rule-sets/{id}` | 删除草稿（软删除）；已发布版本被历史报价引用，不允许删除 | `site_lead`/`sys_admin` | 204 | **409**/403/404 |

路由顺序：`/diff`、`/current` 声明在 `/{rule_set_id}` 之前，否则会被 UUID 路径参数吞掉并返回 422
（`tests/test_api.py::test_diff_is_not_swallowed_by_the_id_route` 守住这一点）。

### 422 响应体（发布校验）

```json
{
  "detail": "价格规则校验失败，请逐条修正后重新发布",
  "errors": [
    {"path": "products.meeting_room.list_price_cents", "message": "规则 1：缺少 meeting_room（会议室）的单价，四种产品类型都必须有"},
    {"path": "products.workstation.floor_price_cents", "message": "规则 2：底价（999999）不能高于挂牌价（200000）"}
  ]
}
```

请求体本身不合法（缺字段、日期格式、UUID、未知 `status` 过滤值）也返回同一形状的 `errors[]`，
`path` 指向出错字段，方便前端定位。`409`/`403`/`404` 返回 `{"detail": "..."}`。

### diff 响应示例（节选 `docs/demo-output.txt`）

```json
{
  "from": {"id": "...", "version_no": 1, "status": "archived", "effective_from": "2026-12-11"},
  "to":   {"id": "...", "version_no": 2, "status": "published",  "effective_from": "2026-12-28"},
  "products": [
    {"product_type": "workstation", "change": "modified",
     "old_list_price_cents": 200000, "new_list_price_cents": 210000,
     "old_floor_price_cents": 180000, "new_floor_price_cents": 180000,
     "old_free_days": 0, "new_free_days": 0, "old_max_free_days": 7, "new_max_free_days": 7}
  ],
  "term_discounts": {"changed": false, "old": [...], "new": [...]},
  "payment_adjustments": {"changed": false, "old": [...], "new": [...]},
  "quantity_discounts": {"changed": false, "old": [...], "new": [...]},
  "deposit_months": {"changed": true, "old": 2, "new": 3},
  "effective_from": {"changed": true, "old": "2026-12-11", "new": "2026-12-28"},
  "note": {"changed": true, "old": "2027 年度基准价", "new": "工位涨价 5%"}
}
```

`products` 只列出发生变化的类型：`change` 为 `modified` / `added` / `removed`，
并同时给出挂牌价、底价、免租天数、最大免租天数的新旧值（`null` 表示该版本没有此产品）。

## 4. 身份与数据范围（S2-IAM 替身：网关签名）

默认 `AUTH_MODE=hmac`：服务**不信任**客户端自报的角色。每个请求必须携带由身份网关签发的：

```
X-Principal:     base64url(JSON)  {"org_id":"org-1","role":"site_lead","user":"u-1",
                                   "site_id":"site-1","iat":1765000000,"exp":1765000300}
X-IAM-Signature: hex(HMAC-SHA256(IAM_SHARED_SECRET, X-Principal))
```

- 签名用 `hmac.compare_digest` 校验；`exp` 必填，过期或有效期超过 1 小时拒绝；`role` 必须是下面四种之一。
- 校验失败 **401**，未知角色 **403**。服务**根本不读取** `X-Role`/`X-Org-Id`/`X-User`/`X-Site-Id`，
  所以客户端把 `X-Role` 写成 `sys_admin` 只会拿到 401（`test_plain_role_headers_are_not_auth`、
  `test_plain_headers_cannot_write_either`）；换掉已签名负载即验签失败（`test_tampered_payload_is_401`）。
- 数据范围：`org_id` 锁定组织，`site_id`（可选）锁定站点；跨组织/跨站点一律 404，不泄露存在性。
- **没有旁路模式**：`AUTH_MODE` 只接受 `hmac`。明文头模式已从代码中删除，传 `AUTH_MODE=stub`（或任何其它值）
  进程直接**拒绝启动**（`test_only_hmac_is_an_accepted_auth_mode`）；缺 `IAM_SHARED_SECRET` 或短于 16 字符
  同样拒绝启动（`test_missing_secret_does_not_start`、`test_short_secret_does_not_start`）。
  所以部署不可能「不小心」跑在弱身份上：没有默认密钥、没有回退密钥、没有可切换的弱模式。
- 接 S2-IAM 时：网关继续签发这个头即可；或把 `app/api.py::get_principal` 换成 IAM SDK 校验，
  路由与全部业务规则不变。

| 角色 | 读 | 写（新建/替换/发布/删除） |
| --- | --- | --- |
| `sales_rep`（招商顾问） | ✅ | ❌ 403 |
| `sales_supervisor`（主管） | ✅ | ❌ 403 |
| `site_lead`（会所负责人） | ✅ | ✅ |
| `sys_admin` | ✅ | ✅ |

## 5. 发布校验（6 条，规则编号与错误信息一致）

| # | 规则 | 错误路径示例 | 失败用例（HTTP 层） |
| --- | --- | --- | --- |
| 1 | 4 种产品类型（`workstation`/`private_office`/`meeting_room`/`event_space`）都必须有单价；类型重复/未知/条目不是对象同样拒绝 | `products.meeting_room.list_price_cents`、`products.4.product_type` | `test_each_publish_rule_has_a_failing_http_case[rule1_missing_product_type]` |
| 2 | `list_price_cents > 0` 且 `floor_price_cents ≤ list_price_cents`；底价不得为负；金额必须是整数「分」 | `products.workstation.floor_price_cents` | `…[rule2_floor_above_list]`、`test_rule2_zero_list_price`、`test_rule2_negative_floor_price_is_rejected` |
| 3 | 所有 `bps` 在 0–10000；付款周期调整在 -2000–2000；`cycle` 非空且不重复；`min_units`/`min_term_months` 为正整数 | `term_discounts.1.bps`、`payment_adjustments.1.bps` | `…[rule3_bps_out_of_range]`、`test_rule3_quantity_discount_bps_out_of_range` |
| 4 | 租期折扣随 `min_term_months` 增大单调不减（按 `min_term_months` 排序后比较，与数组顺序无关）；同一月数不得重复 | `term_discounts` | `…[rule4_term_discount_monotonic]`、`test_rule4_is_evaluated_by_min_term_months_not_array_order` |
| 5 | `effective_from` 不早于「今天」（`APP_TIMEZONE`，默认 Asia/Shanghai） | `effective_from` | `test_rule5_publish_with_past_effective_date_is_422` |
| 6 | `max_free_days ≥ free_days`，且都不得为负 | `products.private_office.max_free_days` | `…[rule6_max_free_days_below_free_days]` |

一次请求里的全部问题会一起返回，不止第一条：`tests/test_api.py::test_422_lists_every_problem_at_once`
一次触发规则 1·2·3·5，断言 4 条错误路径同时出现在 `errors[]` 中。

`details` 是 JSONB 文档，草稿阶段允许保存不完整数据（前端可以逐步编辑），
**只有发布（publish）时**才执行上述校验——与工单「发布前校验」一致。

## 6. 状态机与版本

```
draft ──publish(校验通过)──> published ──(发布新版本)──> archived
  │
  └──delete（软删除，deleted_at）
```

- 发布时在同一事务内把同 `org_id` + `site_id` 的原 `published` 行置为 `archived` 并写 `archived_at`；
  不同租户共用站点时互不影响（`test_publishing_one_tenant_does_not_archive_another_tenant`）。
- `PUT` / `DELETE` 只对 `draft` 生效：`published`、`archived` 返回 **409**（已发布版本被历史报价引用）。
- 版本号按 `(org_id, site_id)` 独立递增；分配前取 `pg_advisory_xact_lock`，4 个并发建草稿得到
  `[1,2,3,4]` 而不是唯一键冲突（`test_concurrent_drafts_get_distinct_versions`）。
- 发布/修改/删除都先 `SELECT … FOR UPDATE`，两个并发发布会恰好一个成功、一个 409
  （`test_concurrent_publish_of_one_draft_runs_once`）。
- 软删除的草稿仍占用版本号，防止历史版本号被重写（`test_deleted_version_still_reserves_its_number`）。

## 7. 数据模型

`sales_price_rule_sets`（`migrations/versions/0001_price_rule_sets.py`）

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | UUID | 主键 |
| `org_id` / `site_id` | varchar(64) | 租户与站点（数据范围） |
| `version_no` | int | 每 `(org, site)` 唯一（`uq_price_rule_version`） |
| `status` | varchar(20) | `draft` / `published` / `archived`（CHECK 约束） |
| `effective_from` | date | 生效日 |
| `details` | jsonb | 产品单价与底价、租期折扣、付款周期调整、数量折扣、免租规则、押金月数 |
| `note` | text | 版本备注 |
| `published_by` / `published_at` / `archived_at` | varchar / timestamptz | 发布与归档审计 |
| `created_at` / `created_by` / `updated_at` / `updated_by` | timestamptz / varchar | 平台统一审计列 |
| `deleted_at` | timestamptz | 软删除 |

索引：`ix_price_rule_sets_scope(org_id, site_id, status)` 供状态过滤列表；
`ix_price_rule_sets_live(org_id, site_id, version_no) WHERE deleted_at IS NULL` 供「当前版本/最新版本」查询。

金额一律以「分」为整数存放（`list_price_cents` / `floor_price_cents`），折扣与调整用 `bps`（万分之一）。

## 8. 验收标准 → 测试

| 验收标准 | 实现 | 测试（`python -m pytest -v` 可复现） |
| --- | --- | --- |
| 1. 6 条发布校验规则各有至少 1 个失败用例，422 逐条列出错误路径 | `app/price_rules.py::validate`（规则 1–6）+ `app/main.py::invalid_handler` | HTTP：`test_api.py::test_each_publish_rule_has_a_failing_http_case`（5 个参数化用例）+ `test_rule5_publish_with_past_effective_date_is_422` + `test_422_lists_every_problem_at_once`；领域：`test_price_rules.py::test_rule1…test_rule6…` 共 13 个 |
| 2. 发布新版本后原 published 版本变为 archived | `app/price_rules.py::publish` | `test_api.py::test_publish_archives_the_previous_published_version`（断言旧版本 `status=archived`、`archived_at` 非空、`/current` 指向新版本）；`test_price_rules.py::test_publish_archives_previous_version` |
| 3. 对 published 版本调用 PUT 返回 409 | `app/price_rules.py::update_draft` + `Conflict` → 409 | `test_api.py::test_put_on_published_is_409[site_lead]`、`[sys_admin]`（另有 `test_put_on_published_as_a_read_only_role_is_403`、`test_put_on_archived_is_also_refused`） |
| 4. diff 接口列出单价被修改的产品类型及新旧值 | `app/price_rules.py::diff` | `test_api.py::test_diff_lists_changed_products_with_old_and_new_values`（两个产品、四元组断言）；`test_price_rules.py::test_diff_reports_changed_unit_prices`、`…floor_price_changes`、`…added_and_removed_products`、`…section_details` |

## 9. 迁移与可复现

- 单一 head：`0001_price_rule_sets`；`tests/test_migrations.py::test_single_alembic_head`。
- ORM 与迁移零漂移：`compare_metadata` 断言 `[]`（`test_models_match_the_migrated_schema`）。
- 往返：`alembic upgrade head → downgrade base → upgrade head` 在**独立临时数据库**上真实执行
  （`test_upgrade_downgrade_upgrade_round_trip`，跑完即 `DROP DATABASE`）；本地闸门 `scripts/test.sh` 也做同样往返。
- 列类型、唯一键列顺序、部分索引谓词都有断言（`test_table_columns_follow_the_platform_conventions` 等）。
- 配置只从环境变量读取：`DATABASE_URL`、`APP_TIMEZONE`（`app/config.py`；缺 `DATABASE_URL` 时启动即报错，不会回退到硬编码连接串）。

## 10. 数据与安全

- **公开仓库的披露政策见 [SECURITY.md](SECURITY.md)**：仓库只有通用代码与虚构数据，没有客户名称、真实数据、
  生产地址或任何密钥；公开是因为本单交付渠道就是公开仓库链接（`repo_visibility: public`）。
  `tests/test_disclosure.py` 每次运行都会扫描邮箱、电话、令牌、私钥、DSN 口令与 OpenAPI 服务器地址。

- 仓库内全部为虚构数据（工位/独立办公室/会议室/活动空间、org-1、site-1），**不含客户名称、真实企业或个人信息**。
- 不含任何密钥、令牌、连接串口令；测试口令只出现在本地一次性集群脚本的默认值里，CI 用服务容器自带的临时口令。
- 不引入任何向境外发送数据的第三方 SDK；依赖只有 FastAPI / SQLAlchemy / Alembic / psycopg / Pydantic 与测试工具。
- 身份不可伪造：只接受网关 HMAC 签名的 `X-Principal`（含 `exp`），明文角色头不被读取，
  没有 stub/旁路模式，缺密钥即拒绝启动（§4）。
- 不可信输入的硬上限：请求体 ≤256 KiB（超限 **413**）、JSON 嵌套 ≤6 层（超限 **422**，在 `json` 解析之前
  按字节扫描，字符串内的括号不计）、每个数组段 ≤64 项、每个键/字符串 ≤64/512 字符；写入前用有界拷贝
  重建文档（只保留 JSON 类型）并据此替代对请求数据的 `copy.deepcopy`。
  见 `app/limits.py`、`app/middleware.py`、`tests/test_limits.py`（11 例）。
- 错误响应不回显 SQL、堆栈或内部路径；越权统一 404，避免枚举。
- 该接口只处理价格配置，不存个人信息；日志关掉 SQL echo。
- **统一技术约定落地**：业务表含 `id/org_id/site_id/created_at/created_by/updated_at/deleted_at`；
  金额存「分」；配置与密钥只读环境变量；上游未就绪的部分用桩并在本节写明对接点；工作台前端与小程序不在本单范围。

## 11. 本地闸门与 CI

`scripts/test.sh`：

```
一次性 PostgreSQL 16.4（127.0.0.1:55533，SCRAM 口令认证）
  → ruff check（app tests scripts）
  → mypy（app tests）
  → 重建 public schema → alembic upgrade head → downgrade base → upgrade head
  → pytest（139 passed）
  → 退出时 pg_ctl stop；实测残留 postgres 进程 0 个
```

实测（2026-12-09，本机）：

```
postgres: PostgreSQL 16.4 on x86_64-pc-linux-gnu ...
All checks passed!
Success: no issues found in 21 source files
139 passed in 100.68s
```

GitHub Actions（`.github/workflows/ci.yml`，`postgres:16` 服务容器）：依赖安装 → PostgreSQL 版本打印 →
ruff → mypy → `alembic upgrade head` / `downgrade base` / `upgrade head` → `alembic check` → pytest `-v`。

## 12. 已知限制与对接点

- **S2-IAM**：角色与数据范围来自网关签名的身份头（§4），签名密钥由 `IAM_SHARED_SECRET` 注入；
  接入 IAM 后网关继续签发，或替换 `get_principal` 为 IAM SDK 校验，路由与校验逻辑不变。
- **报价引用**：本单没有 `quotes` 表，`published`/`archived` 版本的删除一律 409；历史报价真正引用后，
  可在删除处加上 `EXISTS (SELECT 1 FROM quotes …)` 的细粒度校验（当前行为已满足「已发布版本不允许删除」）。
- **审批流**：发布没有二次审批，按工单「校验通过即发布」；如需审批，在 `publish()` 前插入审批状态即可。
- **数量折扣 / 押金月数**：本单只做维护与校验，不参与报价计算（属于其它工单）。
- **多站点**：`site_id` 由调用方给出，身份里的 `site_id` 只是数据范围约束；站点主数据由 S2 提供。
- **i18n**：错误信息为中文（工单要求），`path` 为英文点号路径，前端可直接映射到表单字段。
- **审计**：只记录操作者字符串（身份里的 `user`），不落 IP/UA；如需完整审计，接入平台统一的审计中间件。

## 13. 第三方蓝队加固记录

`docs/qa-review.md` 记录了 3 轮共 24 项对抗性发现的复现步骤与修复（跨租户归档、`int()` 500、
规则 4 用数组顺序而非月数、并发双发、软删除后可改、并发建草稿唯一键冲突、diff 漏底价/免租、
HTTP 层缺失导致 409/422 无法验收等），对应回归测试在 `tests/test_adversarial.py`（21 个用例）。
