# Dify Frontend

This is a [Next.js] project, but you can dev with [vinext].

## 本项目的后端适配

前端基于社区版 `1.13.3`（commit `59639ca9b2ba2ba4b32b5feff5149cfc1ad0ba74`），保留原有页面、样式和组件。现有 `../api` 后端代码不需要修改。

- 设置页读取后端 `restricted_settings_tabs`，按当前工作区角色控制入口及页面加载。
- 普通成员的应用列表固定查询本人创建的应用；管理员保留原有筛选。
- 管理员可以在成员页调用现有重置密码接口，沿用社区版按钮、确认弹窗、输入框和提示组件。
- Next.js 转发 `/console/api`、`/api` 和 `/files` 到 `DIFY_API_URL`，保留 Cookie、上传及流式响应。

使用 Node.js 22.22.1 或兼容的 22.x 版本，PowerShell 启动方式如下：

```powershell
Set-Location web
# 当前工作区已下载对应版本的 Node，也可以使用已安装的兼容版本。
$env:PATH = (Resolve-Path '../.tools/node-v22.22.1-win-x64').Path + ';' + $env:PATH
if (!(Test-Path .env.local)) { Copy-Item .env.example .env.local }
$env:DIFY_API_URL = 'http://127.0.0.1:5001' # 改成现有后端的实际地址
$env:NEXT_PUBLIC_DEPLOY_ENV = 'PRODUCTION'
corepack pnpm install --frozen-lockfile
corepack pnpm build
corepack pnpm start
```

浏览器打开 `http://localhost:3000`。`DIFY_API_URL` 是服务端配置，可在启动时修改；默认前端 API 地址为同域的 `/console/api` 和 `/api`。Docker 构建使用本目录 `Dockerfile`，启动时将 `DIFY_API_URL` 设置为已有后端的容器服务地址或主机地址。保持现有后端的 Cookie 域及 HTTP/HTTPS 部署配置匹配；若后端已要求独立 API 域名，可通过 `NEXT_PUBLIC_API_PREFIX`、`NEXT_PUBLIC_PUBLIC_API_PREFIX` 和 `NEXT_PUBLIC_COOKIE_DOMAIN` 沿用该部署方式。

此目录只提供前端；数据库、Redis、插件服务和工作进程仍由现有后端部署提供。

## Getting Started

### Run by source code

Before starting the web frontend service, please make sure the following environment is ready.

- [Node.js]
- [pnpm]

You can also use [Vite+] with the corresponding `vp` commands.
For example, use `vp install` instead of `pnpm install` and `vp test` instead of `pnpm run test`.

> [!TIP]
> It is recommended to install and enable Corepack to manage package manager versions automatically:
>
> ```bash
> npm install -g corepack
> corepack enable
> ```
>
> Learn more: [Corepack]

First, install the dependencies:

```bash
pnpm install
```

Then, configure the environment variables.
Create a file named `.env.local` in the current directory and copy the contents from `.env.example`.
Modify the values of these environment variables according to your requirements:

```bash
cp .env.example .env.local
```

> [!IMPORTANT]
>
> 1. When the frontend and backend run on different subdomains, set NEXT_PUBLIC_COOKIE_DOMAIN=1. The frontend and backend must be under the same top-level domain in order to share authentication cookies.
> 1. It's necessary to set NEXT_PUBLIC_API_PREFIX and NEXT_PUBLIC_PUBLIC_API_PREFIX to the correct backend API URL.

Finally, run the development server:

```bash
pnpm run dev
# or if you are using vinext which provides a better development experience
pnpm run dev:vinext
# (optional) start the dev proxy server so that you can use online API in development
pnpm run dev:proxy
```

Open <http://localhost:3000> with your browser to see the result.

You can start editing the file under folder `app`.
The page auto-updates as you edit the file.

## Deploy

### Deploy on server

First, build the app for production:

```bash
pnpm run build
```

Then, start the server:

```bash
pnpm run start
```

If you want to customize the host and port:

```bash
pnpm run start --port=3001 --host=0.0.0.0
```

## Storybook

This project uses [Storybook] for UI component development.

To start the storybook server, run:

```bash
pnpm storybook
```

Open <http://localhost:6006> with your browser to see the result.

## Lint Code

If your IDE is VSCode, rename `web/.vscode/settings.example.json` to `web/.vscode/settings.json` for lint code setting.

Then follow the [Lint Documentation] to lint the code.

## Test

We use [Vitest] and [React Testing Library] for Unit Testing.

**📖 Complete Testing Guide**: See [web/docs/test.md] for detailed testing specifications, best practices, and examples.

> [!IMPORTANT]
> As we are using Vite+, the `vitest` command is not available.
> Please make sure to run tests with `vp` commands.
> For example, use `npx vp test` instead of `npx vitest`.

Run test:

```bash
pnpm test
```

> [!NOTE]
> Our test is not fully stable yet, and we are actively working on improving it.
> If you encounter test failures only in CI but not locally, please feel free to ignore them and report the issue to us.
> You can try to re-run the test in CI, and it may pass successfully.

### Example Code

If you are not familiar with writing tests, refer to:

- [classnames.spec.ts] - Utility function test example
- [index.spec.tsx] - Component test example

### Analyze Component Complexity

Before writing tests, use the script to analyze component complexity:

```bash
pnpm analyze-component app/components/your-component/index.tsx
```

This will help you determine the testing strategy. See [web/testing/testing.md] for details.

## Documentation

Visit <https://docs.dify.ai> to view the full documentation.

## Community

The Dify community can be found on [Discord community], where you can ask questions, voice ideas, and share your projects.

[Corepack]: https://github.com/nodejs/corepack#readme
[Discord community]: https://discord.gg/5AEfbxcd9k
[Lint Documentation]: ./docs/lint.md
[Next.js]: https://nextjs.org
[Node.js]: https://nodejs.org
[React Testing Library]: https://testing-library.com/docs/react-testing-library/intro
[Storybook]: https://storybook.js.org
[Vite+]: https://viteplus.dev
[Vitest]: https://vitest.dev
[classnames.spec.ts]: ./utils/classnames.spec.ts
[index.spec.tsx]: ./app/components/base/button/index.spec.tsx
[pnpm]: https://pnpm.io
[vinext]: https://github.com/cloudflare/vinext
[web/docs/test.md]: ./docs/test.md
