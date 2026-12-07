# 本机 Docker 部署

入口：http://localhost:8080（仅绑定本机）。首次访问 /install 创建管理员。

在本目录使用 PowerShell：

```powershell
.\local.ps1 build
.\local.ps1 up
.\local.ps1 status
.\local.ps1 logs
.\local.ps1 stop
```

使用当前 api 和 web 源码构建自定义镜像。API、worker、beat 共用后端镜像。
Compose 基于本地保存的 Dify 1.13.3 部署配置；本地后端版本号为 1.13.4。
独立项目名 sanhua-local，不接入远端服务器现有数据库。

运行配置保存在 docker/.env，其中数据库、Redis 和插件内部密钥已随机生成。
请保留该文件，不要提交或对外分享。动态请求头开关在 override 中为 true。
PostgreSQL 使用 Docker 命名卷，其余持久数据位于 docker/volumes。
停止容器不会删除数据；不要使用 down -v，除非确实要删除数据库。
首次启动会对这套独立数据库执行初始化迁移。

基础启动完成后仍需在界面安装模型插件、配置模型凭证，才能验证对话和知识库。
本机部署不等于 PDF 全功能验收；已知模型启停权限遗漏尚未在本次部署中修复。

## Agent365 本地测试版本

在 deploy 目录执行：

```powershell
.\local.ps1 build -Agent365
.\local.ps1 up -Agent365
.\local.ps1 status -Agent365
```

该模式追加 docker/docker-compose.agent365.yaml，API、worker、beat 使用
sanhua-dify-api:agent365-local，前端沿用已构建的 sanhua-dify-web:local。
入口仍为 http://localhost:8080，沿用原本地数据库及文件，不创建第二套业务数据。
构建从 uv.lock 下载升级依赖，旧版后端 :local 镜像保留。需要首次构建前端时，先执行普通 build。

将 docker/.env.agent365.example 复制为 docker/.env.agent365 后按需设置。
实际配置受 Git 忽略；默认关闭预览、Span 和微软导出。Compose 只读取 .env 中列出的
业务配置，不会自动透传任意新增变量，因此新增 Agent365 配置通过独立 env_file 注入三个后端服务。
真实微软绑定、凭据及启用顺序见 api/integrations/agent365/README.md。
页面运行成功不代表微软入库成功。

停止使用 .\local.ps1 stop -Agent365。回退旧后端可执行不带 -Agent365 的 up，
保留数据库及存储；存在不兼容迁移时还需恢复部署前备份。本轮没有新增业务数据库迁移。
