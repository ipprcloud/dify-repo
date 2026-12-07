# Azure 三花 Dify 部署

目标：20.187.88.11；入口：https://20.187.88.11/sanhua
服务器目录：/opt/sanhua-dify；Compose 项目名：sanhua。

前端按 NEXT_PUBLIC_BASE_PATH=/sanhua 构建；后端使用当前项目 api 源码。
现有 HTTPS 网关保留 443 和证书，仅追加 /sanhua 路由。
Dify 网关通过 insightbi_app 网络别名 sanhua-dify-gateway 接入，不另占宿主机端口。
原有 InsightBI、Gilead、飞书路由保持不变。

runtime/.env 是服务器配置的本地副本，包含随机内部密钥，不提交版本库。
管理员登录信息保存在旁边的“管理员登录信息.txt”，不提交版本库。
服务器使用独立 PostgreSQL 命名卷 sanhua_postgres_data；其他数据保存在 volumes 下。
API、worker、beat 共用后端镜像。仅 API 执行数据库迁移。

服务器运维命令：

```text
sudo docker compose -p sanhua --project-directory /opt/sanhua-dify ps
sudo docker compose -p sanhua --project-directory /opt/sanhua-dify logs --tail 100
sudo docker compose -p sanhua --project-directory /opt/sanhua-dify stop
sudo docker compose -p sanhua --project-directory /opt/sanhua-dify up -d
```

停止不会删除数据。不要执行 down -v，除非明确要清除数据库。
模型插件和模型服务凭证需另行配置；基础部署不等于 PDF 功能验收。

验证：2026-11-02，登录页面、静态资源、setup 和管理员登录均通过 HTTPS 检查，原有 InsightBI/Gilead 页面返回 200。
API 在本机型的 gevent worker 启动阶段阻塞，部署配置改用 gthread；worker/beat 保持原配置。模型调用和高并发流式请求尚未验收。
HTTPS 配置备份：/opt/insightbi/deploy/https/nginx.conf.before-sanhua。

多租户前端适配（2026-11-02）：顶部显示租户/工作空间、当前选中状态和当前角色；切换时取消旧请求并清空缓存，保留 /sanhua 前缀回到应用列表。当前数据库只有一个工作空间，尚未在真实双租户环境验收。旧前端镜像保留为 sanhua-dify-web:before-workspace-ui。
