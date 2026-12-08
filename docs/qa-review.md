# 对抗性 QA 记录 — S3-SALES-030 价格规则集

两轮第三方视角的审查：第一轮针对领域代码（2026-12-05/06），第二轮在补齐 HTTP 层时针对
「工单能否被真正验收」重新过了一遍（2026-12-08），第三轮按预检意见复核安全与可复现性（2026-12-09：
移除 stub 身份模式、给不可信输入加硬上限、离线脚本改为可直接执行的普通脚本）。
每条都给出复现方式、影响与回归测试；
所有修复都在 `tests/` 里有对应断言，闸门为 `sh scripts/test.sh`（PostgreSQL 16.4 + ruff + mypy + pytest）。

## 第一轮（领域层）

| # | 发现 | 复现/影响 | 修复 | 回归测试 |
| --- | --- | --- | --- | --- |
| 1 | `publish()` 归档了同站点**所有租户**的 published 版本 | 两个租户共用 `site-1`，B 发布后 A 的线上单价表变 archived，报价立即失效 | 归档查询加 `org_id` 过滤 | `test_publishing_one_tenant_does_not_archive_another_tenant` |
| 2 | 版本号按 `site_id` 分配，唯一键也只有 `(site_id, version_no)` | B 租户在同一站点连 version 1 都建不出来（IntegrityError 500） | 版本号与唯一键改为 `(org_id, site_id, version_no)` | `test_second_tenant_can_create_version_one_on_the_same_site`、`test_version_numbers_are_per_tenant` |
| 3 | `validate()` 直接 `int()` 未校验的 JSON | `list_price_cents: "abc"` 让 publish 抛 ValueError → 500，且不是 422 | `_as_int()`：bool/字符串/小数 → 字段错误；整数值 float（JS 客户端）接受 | `test_non_numeric_price_is_a_field_error_not_a_crash`、`test_integral_float_prices_are_accepted_like_javascript_sends_them`、`test_fractional_price_is_still_a_field_error` |
| 4 | `diff()` 只比较挂牌价 | 只改底价的版本对比结果为空，审核人看不到降价 | 逐字段比较挂牌价/底价/免租天数/最大免租天数 | `test_diff_reports_floor_price_changes` |
| 5 | 并发发布同一草稿两遍都能过 `status == "draft"` 检查 | 双发、`archived_at` 被覆盖 | `SELECT … FOR UPDATE` + 状态复读 | `test_concurrent_publish_of_one_draft_runs_once` |

## 第二轮（补齐 HTTP 层时）

| # | 发现 | 复现/影响 | 修复 | 回归测试 |
| --- | --- | --- | --- | --- |
| 6 | 交付里**没有任何 HTTP 接口**：只有领域函数，工单要求的 409/422/403 行为无法验收，验收标准 3（PUT published 返回 409）只是 Python 异常 | `app/api.py` 不存在，`pyproject.toml` 的 per-file-ignore 指向空气；审核人无法调用 | 新增 FastAPI 路由、状态码映射、S2-IAM 桩与 38 个 HTTP 用例 | `tests/test_api.py` 全量 |
| 7 | 规则 4 按**数组顺序**比较 bps | `[36m:1000, 12m:0, 24m:500]`（月数乱序但业务正确）被 422 拒绝；反过来数组顺序恰好递增的错误数据被放过 | 按 `min_term_months` 排序后比较 | `test_rule4_is_evaluated_by_min_term_months_not_array_order` |
| 8 | 规则 4 对缺失 `min_term_months` 的条目静默跳过 | 客户端把字段写成 `months` 时，整段折扣不参与单调校验 | `min_term_months` 必须是正整数，否则 422；重复月数也拒绝 | `test_rule4_duplicate_min_term_months_is_rejected`、`test_malformed_documents_raise_422_instead_of_500` |
| 9 | `copy_from` 只按 id 取行 | 可以复制**另一个租户**的价格文档，跨租户数据泄露 | 必须同 `org_id` + `site_id`，否则 404（不泄露存在性）；`deepcopy` 防止共享嵌套对象 | `test_copy_from_another_tenant_is_not_found`、`test_create_from_another_tenant_copy_is_404`、`test_copy_from_is_a_deep_copy` |
| 10 | `products` 用 dict 按类型归并，重复类型被静默覆盖 | 同一类型写两条只校验最后一条，前一条的违规价格照样入库 | 重复类型按 `products.<index>.product_type` 报错 | `test_rule1_duplicate_product_type_is_rejected` |
| 11 | 负底价通过校验（`-1 ≤ 挂牌价`） | 负金额被存储，后续报价计算可能出错 | 规则 2 增加底价 ≥ 0 | `test_rule2_negative_floor_price_is_rejected` |
| 12 | 负的 `free_days` / `max_free_days` 通过 | 免租天数为负，规则 6 失去意义 | 规则 6 增加非负检查 | `test_rule6_max_free_days_below_free_days` |
| 13 | `products` 不是数组、条目不是对象、`term_discounts` 是字符串时抛 AttributeError | 500 而不是 422，前端拿不到路径 | 所有段做类型守卫，返回 `{path, message}` | `test_malformed_documents_raise_422_instead_of_500`（6 组参数） |
| 14 | DELETE 是物理删除，且已删除行仍能被读取/发布 | 违反平台「软删除」约定；删除后仍可 publish | `deleted_at` 软删除，get/list/diff/publish/update/delete 全部过滤 | `test_delete_draft_soft_deletes_and_hides_the_row`、`test_deleted_draft_cannot_be_updated_or_published` |
| 15 | 并发建草稿 `max(version)+1` 竞态 | 两位负责人同时保存 → 唯一键冲突 500 | 事务内 `pg_advisory_xact_lock(hashtext(org:site))` 后再取 max | `test_concurrent_drafts_get_distinct_versions`（4 线程 → [1,2,3,4]） |
| 16 | PUT/DELETE 先查状态再写，无行锁 | PUT 与 publish 并发时，published 版本可能被改写 | `update_draft`/`delete_draft` 使用 `FOR UPDATE` 并复读状态 | `test_put_on_published_is_409`、`test_publish_of_archived_version_is_409` |
| 17 | 没有站点数据范围 | 同组织任一用户可读写任意站点 | `X-Site-Id` 范围：跨站点 404（含列表与创建） | `test_site_scope_header_blocks_other_sites` |
| 18 | 规则 5 用服务器本地日期 | 服务器 UTC 时，上海时间 07:59 会被判成「昨天」，正确数据被 422 | 用 `APP_TIMEZONE`（默认 Asia/Shanghai）的今天 | `test_publish_checks_effective_date_against_the_business_timezone` |
| 19 | 列表无分页、无状态过滤，且包含已删除草稿 | 数据量上来后响应无界；删除的草稿仍出现在列表 | `limit`(≤200)/`offset`/`total` + `status`/`site_id` 过滤 | `test_list_filters_by_status_and_paginates`、`test_list_rejects_an_unknown_status_filter` |
| 20 | 422 有两种形状（Pydantic 的 `detail[]` 与业务错误） | 前端需要为两种格式写两套解析 | 统一 `{detail, errors:[{path,message}]}`，Pydantic 错误也翻译成中文原因 | `test_malformed_uuid_is_422_with_a_path`、`test_list_rejects_an_unknown_status_filter`、`test_422_lists_every_problem_at_once` |
| 21 | `/diff` 若声明在 `/{rule_set_id}` 之后会被 UUID 解析吞掉 | 对比接口 422「不是 UUID」 | `/diff`、`/current` 先声明；测试守住 | `test_diff_is_not_swallowed_by_the_id_route` |
| 22 | 没有 OpenAPI 描述，也没有审计列 | 交付物缺一项；平台约定要求 `created_by/updated_by` | `docs/openapi.json`（6 路径）+ `scripts/export_openapi.py`；补齐审计列 | `test_openapi_documents_every_endpoint`、`test_table_columns_follow_the_platform_conventions` |
| 23 | 发布 422 后会话仍持有行锁/未回滚 | 同一个请求作用域内继续使用会话时报 `InFailedSqlTransaction` | 请求级会话（异常关闭即回滚）；测试断言拒绝后仍是 draft | `test_publish_with_errors_lists_every_path`、`test_publish_without_a_full_document_is_422_and_stays_draft` |
| 24 | 身份来自明文的 `X-Role`/`X-Org-Id` 请求头（安全审查 blocked by `safety`：客户端可自报 `sys_admin` 提权） | 任何能访问端口的人都能把自己写成会所负责人去发布价格表 | 只接受网关 HMAC 签名的 `X-Principal` + `X-IAM-Signature`，校验签名与 `exp`；缺 `IAM_SHARED_SECRET` 拒绝启动 | `test_plain_role_headers_are_not_auth`、`test_tampered_payload_is_401`、`test_expired_principal_is_401`、`test_missing_secret_does_not_start` |
| 25 | 预检复核：即使加了 HMAC，仍保留 `AUTH_MODE=stub` 明文模式（只在 `APP_ENV=production` 时拒绝）——部署漏设 `APP_ENV` 就退化成可伪造身份 | 一次配置疏忽即可绕过整套签名 | **把 `stub` 模式从代码中删除**：`AUTH_MODE` 只接受 `hmac`，其它值拒绝启动；`get_principal` 不再声明也不读取 `X-Role`/`X-Org-Id`/`X-User`/`X-Site-Id`；无默认/回退密钥 | `test_only_hmac_is_an_accepted_auth_mode`、`test_plain_role_headers_are_not_auth`、`test_plain_headers_cannot_write_either`、`test_short_secret_does_not_start`（`tests/test_iam.py`，18 例） |
| 26 | 预检复核：对不可信 JSON 直接 `copy.deepcopy` / `json.loads`，没有字节数、嵌套深度与条目数上限 | 10 MB 请求体、上万层嵌套数组或超大列表即可长期占用一个 worker（性能 DoS） | `app/limits.py` + `app/middleware.py`：请求体 ≤256 KiB（413）、JSON 嵌套 ≤6 层（422，在 `json` 解析前按字节扫描）、每段 ≤64 项、键/字符串 ≤64/512 字符；写入前用有界拷贝（只保留 JSON 类型）重建文档，删掉对请求数据的 `copy.deepcopy` | `test_oversized_body_is_413`、`test_deeply_nested_json_is_422_before_parsing`、`test_too_many_entries_in_one_section_is_422`、`test_sanitized_copy_*`（`tests/test_limits.py`，10 例） |
| 27 | 预检复核：离线复现代码依赖 pytest 的收集机制与仓库内模块，`import` 到 `assert` 不自洽 | 评审按提交文本逐行执行时报 `NameError`/收集失败，复现失败 | `docs/offline_soltest.py` 改为**普通脚本**：`python docs/offline_soltest.py` 即打印 `7/7 checks passed`，不依赖 pytest、不连数据库、不读环境变量，`sys.path` 自行定位仓库根 | `test_offline_check_runs_as_a_plain_script`（子进程 `cwd=/` 运行）、`test_import_and_validate_without_database_or_secret` |

## 未修复（有意保留）

- 报价表尚不存在，因此「被历史报价引用」用状态（`published`/`archived` 一律 409）表达，而不是 `EXISTS(quotes)`。
  真正接入报价后应在同一处补细粒度判断（README §12）。
- 数量折扣只校验范围与键，不做「随 min_units 单调」的强制：工单只对租期折扣给出单调要求，
  多加工规则会拒绝客户可能合法的输入。
- 没有审批流与前端表单：属于其它工单与本单范围之外。
