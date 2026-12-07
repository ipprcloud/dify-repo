# Dify Agent365 遥测适配

已锁定 OTel 1.45.2 / instrumentation 0.66b2 / Microsoft Distro 1.5.0，实现进程内适配。五类应用均已在本地 Docker 验证真实模型调用及微软接收响应，原两个 Agent 另有门户会话统计及 Defender 明细证据；新增四类逐条入库和三花线上部署仍待验收。

## 结构与边界

- identity.py：工作区、应用 UUID → 微软租户、Blueprint、Agent 实例；同工作区不同应用分别绑定实例，没有默认身份兜底。
- ext_agent365：先查数据库验证应用归属，再由 ext_otel 统一配置 Provider。
- observation.py / spans.py：五类应用 runner 实际执行时创建 invoke_agent；真实模型回调创建 chat；ToolEngine._invoke 创建 execute_tool。
- callbacks.py：模型开始、首分片、结束、错误及 Token 用量；仅 full 策略复制消息文本，始终忽略模型凭据。
- content.py：按显式字段复制业务文本与原始输入/输出，限制大小，排除凭据字段、附件二进制和工具内部日志。
- pipeline.py：统一 Provider，协调原出口与微软出口，复用 SDK 有界后台队列。
- token_resolver.py：Blueprint secret → FMI 中间令牌 → 实例 Observability 令牌；按租户及实例隔离缓存和刷新锁，提前 60 秒刷新，失败冷却 5 秒。
- 锁定的 MSAL 1.35.1 通过 data={"fmi_path": instance_id} 传递 FMI 表单字段；直接传同名关键字会落入 HTTP 客户端并触发 TypeError。每次刷新为实例新建 MSAL 客户端，避免其按 scope 缓存串用身份；测试覆盖真实 MSAL 的离线 HTTP 表单契约。
- events.py / runtime.py / hooks.py：保留有限元数据日志预览；不从预览日志重建调用链，不执行追踪任务。

原租户授权、模型凭据选择、用户透传、工作流调度和对话持久化沿用原代码。业务函数调用一次，原异常继续传播；工具生成器不预消费，保留 send/throw/close 和返回值。租户身份放在本次执行上下文，不放进共享 Resource。

## 配置

全部由 configs.dify_config 读取，变更需重启 API/Worker。三个开关默认均为 false。

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| AGENT365_ENABLED | false | 适配总开关及日志预览 |
| AGENT365_SPANS_ENABLED | false | 根调用、模型和工具 Span；未导出时仅本地控制台 |
| AGENT365_EXPORT_ENABLED | false | 三个开关同时开启才请求微软 S2S 导出 |
| AGENT365_CONTENT_POLICY | metadata | metadata 仅本地；微软导出显式选择 redacted 或 full |
| AGENT365_BINDINGS_JSON | [] | 应用及实例绑定，见 bindings.example.json |
| AGENT365_CREDENTIALS_JSON | []，SecretStr | 租户及 Blueprint secret，见 credentials.example.json |
| AGENT365_TOKEN_TIMEOUT_SECONDS | 10 | 单次 MSAL 网络超时，1～30 秒 |
| AGENT365_MAX_ACTIVE_OPERATIONS | 256 | 每次执行活动模型/工具操作上限 |
| AGENT365_EXPORT_QUEUE_SIZE | 256 | SDK 等待 Span 数上限 |
| AGENT365_EXPORT_BATCH_SIZE | 64 | 每批上限，不能大于队列 |
| AGENT365_EXPORT_DELAY_MS | 5000 | 批量导出间隔 |
| AGENT365_EXPORT_TIMEOUT_MS | 10000 | SDK 导出/关闭等待参数，非业务请求硬截止时间 |
| AGENT365_QUEUE_SIZE | 256 | 仅预览队列容量 |
| AGENT365_MAX_EVENT_BYTES | 8192 | 仅预览单事件最大字节数 |
| AGENT365_MAX_EVENT_AGE_SECONDS | 60 | 仅预览积压年龄 |

先关闭全部开关完成镜像及业务回归，再配置两个真实测试应用的绑定，开启总开关和 SPANS，保持 EXPORT=false 检查本地数据。Dify 应用与工作区归属验证不通过时关闭观察，不阻断原服务。

随后在客户微软租户注册 Blueprint 和实例。agent_app_id 必须是实例的应用 ID，不是 Blueprint 或工作区 ID。一个 Blueprint 可以派生多个实例；每个启用绑定都须有同租户同 Blueprint 凭据。通过部署密钥管理注入真实 secret，不写入 Git 或文档。最后显式选择 CONTENT_POLICY，开启 EXPORT，并到微软侧对账。每条绑定可选 content_policy（metadata/redacted/full）覆盖全局策略；未配置时继承全局。微软导出时所有启用绑定均须选择 redacted 或 full。

令牌仅使用绑定白名单，补充检查 tid、appid/azp、audience、expiry；来自 MSAL 可信 authority 的响应，补充检查不替代 JWT 签名验证。注册状态由真实微软服务验证。

使用固定版 Distro 默认公共云 Agent365 地址及 S2S 路由，其他云未验证。原 ENABLE_OTEL / OTLP_* 继续控制原目的地。启用微软导出时拒绝额外 OTEL_EXPORTER_OTLP_*_ENDPOINT，防止 Distro 隐式新增目的地。外部工具已安装 Provider 时跳过重复初始化，需统一部署入口。

## 内容、采样与可靠性

metadata 不采集内容；redacted 的消息和工具内容都是固定 [redacted] 占位；full 显式采集应用问题/输入、最终回答/工作流输出、模型提示词/回答和工具参数/文本或 JSON 结果。full 只复制业务数据，不序列化整个请求、生成实体、模型配置或工具对象；API Key、Token 等凭据字段、附件二进制、推理思维链、工具日志和异常正文仍不采集。用户邮箱与微软用户身份映射不在此次接入范围。

full 内容按字段限制为最多 8 KiB，文本流最多保留 4096 字符，消息最多 16 条，容器深度最多 4 层、每层最多 32 项；超长内容会截断。含 full 绑定时导出批次上限自动降为 8，以控制微软 1 MB 请求限制。这是用于排查的有界内容副本，不是完整对话归档。原 Dify 保存与业务调用不受此限制影响。

微软已接收不代表每个字段都能在各页面直接查询。当前官方属性参考指出，模型名称、Token、输入/输出消息等未全部暴露于 CloudAppEvents；不能承诺上传原文后在 Defender 表格中自动出现问答全文或 Token 图表。

导出前再次限定属性，清除事件、链接和状态描述，防止原有异常日志污染微软数据；原出口副本不变。禁止微软自动插桩、根日志和指标采集，避免重复或扩采。新业务 Span 独立采样，即使 HTTP 父级未采样仍记录；不会因此打开原有普通埋点采样。原出口过滤新增 dify.agent365 Span，微软出口只接受绑定应用的适配 Span。

联网与换 Token 在 SDK 后台执行，业务请求不 force_flush。队列按条数有界，尚无总字节/最大年龄保证。禁用 Distro 离线磁盘存储与重放，启动时通过官方 MICROSOFT_OTEL_SDKSTATS_DISABLED=true 禁用 SDK 用量遥测；不新增直接环境变量读取。Token 刷新失败不复用过期令牌。网络故障、队列满、进程退出可能丢数据，不保证持久化、重放或 exactly-once。fork 后按各组件机制重置，本地 Linux Worker 正常执行已验证，进程强杀等故障路径待验收。

## 覆盖与诊断

已接入 Chat（聊天助手）、Completion（文本生成）、Agent、Workflow（工作流）、Chatflow 的现有 runner。五类各一个测试应用已分别验证真实 HTTP、模型调用链、原文内容与微软接收响应。工作流另验证阻塞调用、双任务并发、主动失败及原有节点持久化；不代表内部并行分支或迭代已验收。根 Span 计量 runner 执行，不等于客户端收齐数据或持久化完成。每次模型重试单独创建 Span，工具有独立随机调用 ID。不新增逐节点 Span、插件内部模型调用或 output_messages Span。

API→Celery 的完整父链依赖既有传播机制；实际执行进程重新建立根上下文，不假定 traceparent 携带租户身份。断流、暂停/恢复、进程终止、gevent 均待真实运行验证。

app.extensions["agent365_span_status"] 的 microsoft_export_requested 只表示请求配置导出，customer_ingestion_verified 固定 false。Distro 可能内部捕获初始化错误，此状态不证明 exporter 就绪或微软收到数据。预览 snapshot() 的 delivered 也只表示日志 sink 返回成功。当前没有统一 SDK 队列丢弃/拒收统计接口，需结合 SDK 诊断及微软对账。

## 验证与回退

在锁定依赖的测试后端环境，从 apps 目录使用 PowerShell 执行：

```powershell
uv run --project api python -m pytest -c api/tests/unit_tests/integrations/agent365/pytest.ini --confcutdir api/tests/unit_tests/integrations/agent365 api/tests/unit_tests/integrations/agent365
```

测试不连接真实模型、数据库或微软。test_pipeline.py 在子进程运行真实微软 Distro，仅模拟 MSAL 与 HTTP，验证双实例分组、身份、序列化、原出口隔离及禁采内容。test_wiring.py 使用实际 Dify 路由与初始化，mock 数据库和队列边界；缺依赖导致的跳过或收集失败不能计入通过项。

功能回退：关闭 AGENT365_ENABLED 并重启；仅关闭 EXPORT 则退回本地 Span。依赖回退须恢复升级前镜像及配套配置，开关不能降级 OTel。没有业务数据库迁移，未推送 GitHub或修改线上配置。

鉴权参考用户提供的 CandyBI agent365-observability 分支，提交 3dc3c5a900d7bac61096224f709e0f031a95a1ae，并核对微软当前文档；参考源码在仓库外 references/CandyBI，不照搬旧版初始化或凭据配置。

- https://learn.microsoft.com/en-us/microsoft-agent-365/developer/observability-authentication-setup
- https://learn.microsoft.com/en-us/microsoft-agent-365/developer/microsoft-opentelemetry
