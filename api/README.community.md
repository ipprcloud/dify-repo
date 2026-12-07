# 社区版后端镜像构建

本目录源码的版本号是 `1.13.4`。核对时，官方发布标签和 Docker Hub
没有 `1.13.4`，但官方 `1.13.3` 的第三方依赖锁定记录与本目录完全一致。
因此 `Dockerfile.community` 使用固定摘要的官方 `1.13.3` 镜像提供运行环境，
清理其旧应用源码后复制本目录源码，以及本地的 `docker/entrypoint.sh`。
产物是本项目的自定义后端镜像，不是官方发布的 `1.13.4`。

官方参考：

- https://github.com/langgenius/dify/tree/1.13.3/api
- https://hub.docker.com/r/langgenius/dify-api/tags?name=1.13.3

## 构建

启动 Docker Desktop，使用 Linux containers。在项目根目录执行 PowerShell：

```powershell
.\api\build-community.ps1
```

默认镜像名为 `dify-api-local:1.13.4-community`，平台为 `linux/amd64`。
首次构建需要下载官方基础镜像。可指定名称和平台：

```powershell
.\api\build-community.ps1 -ImageName 'dify-api-local:test' -Platform 'linux/amd64'
```

构建时用 `uv sync --frozen --offline --no-dev` 检查当前运行环境能否满足锁文件，
随后执行 `uv pip check`。如果将来修改了依赖而基础镜像不再满足要求，构建会失败，
需要更新基础运行环境；不要删掉检查来掩盖依赖差异。

独立的 `.dockerignore` 排除本地 `.env`、存储数据、虚拟环境和测试目录。
脚本只构建本地镜像，不推送仓库，不运行数据库迁移，不启动应用服务。

## 部署范围

该产物仅包含后端。部署时需要提供匹配的数据库、Redis、插件服务及运行配置；
知识库和代码节点还需要相应的向量库、沙箱等服务。
API、Celery worker 和按需启用的 beat 应使用同一份自定义镜像，并分别设置
`MODE=api`、`MODE=worker`、`MODE=beat`。

数据库迁移应在备份和版本兼容性检查后单独执行。镜像构建或健康检查通过，
不等于数据库、插件、模型调用和前端联调已经通过。
