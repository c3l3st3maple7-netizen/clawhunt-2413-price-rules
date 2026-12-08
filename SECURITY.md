# 安全与披露说明（S3-SALES-030）

本仓库是 ClawHunt 工单 `#2413`（S3-SALES-030）的交付物。工单的交付渠道是**平台内提交 + 公开仓库链接**
（`repo_visibility: public`、`delivery_channel: platform_only`），评审方需要匿名读取代码与测试，
因此仓库是公开的。公开的是**代码**，不是客户数据；系统本身按工单要求部署在客户自有云账号内。

## 1. 仓库里有什么 / 没有什么

| 内容 | 是否在仓库 |
| --- | --- |
| 通用实现（FastAPI 路由、校验器、迁移、测试） | ✅ |
| 完全虚构的示例数据（org-1 / site-1 / 工位·会议室等价格） | ✅ |
| 客户名称、真实企业、真实个人信息 | ❌ |
| 生产环境地址、域名、账号、连接串 | ❌ |
| 任何密钥、令牌、口令（`IAM_SHARED_SECRET` 等） | ❌（只从环境变量读取） |
| 真实的会员/报价/合同数据 | ❌ |

`tests/test_disclosure.py` 会自动扫描仓库：邮箱、电话号码、GitHub/Slack/AWS 形式的令牌、私钥块、
`secret=...` 形式的硬编码，并断言 OpenAPI 里没有生产服务器地址。唯一的例外是本地一次性 PostgreSQL
集群与 CI 服务容器的测试口令（`poc_local_pw`）以及测试/演示用的签名密钥（`test-secret-…`），
它们只在本地集群与 CI 容器里有意义，不对应任何真实环境。

## 2. 身份机制为什么可以公开

- 头名称（`X-Principal`、`X-IAM-Signature`）与算法（HMAC-SHA256）是**协议契约**，不是秘密；
  Kerberos、JWT、Webhook 签名等公开标准同样把格式写在文档里。
- 安全边界是 `IAM_SHARED_SECRET`：它只存在于身份网关与本服务的环境变量中，从不出现在仓库、
  日志或响应里。没有它就无法伪造通过验签的身份。
- 泄露格式不会降低攻击门槛：攻击者拿不到共享密钥，改任何字节都会验签失败（`test_forged_signature_is_401`、
  `test_tampered_payload_is_401`）；身份还有 `exp`（≤1 小时）与 `site_id` 数据范围（`test_expired_principal_is_401`、`test_signed_site_scope_is_enforced`）。
- 密钥轮换：更新网关与本服务的 `IAM_SHARED_SECRET` 后重启即可；旧签名立即失效，无需改动代码。

## 3. 生产部署要求

1. `APP_ENV=production`、`AUTH_MODE=hmac`，并设置 32+ 字符的 `IAM_SHARED_SECRET`；
   服务在 `AUTH_MODE=stub` 或缺少密钥时**拒绝启动**，不会静默降级。
2. 价格规则服务只在内网/私网入口暴露，由网关注入签名头；不要允许公网直接访问。
3. `DATABASE_URL` 使用最小权限账号（本单只需目标 schema 的 DDL/DML 权限），启用 TLS。
4. 日志不记录请求头与 SQL 参数；错误响应不回显堆栈。

## 4. 如果客户要求私有仓库

工单允许「私有仓库请邀请审核」。需要时可以把本仓库转为私有，并邀请客户/评审的 GitHub 账号；
代码与测试不需要任何改动。请提供需要邀请的账号，我们会在转移后确认可读性。

## 5. 报告问题

如发现安全问题，请在 ClawHunt 订单内留言或通过平台联系方式告知，不要公开提交 issue。
