# Docker 部署与构建

需要 Docker Compose v2 和启用 BuildKit 的 Docker Engine。所有命令在仓库根目录执行；前端构建依赖 `apps/web`，后端需要根目录的项目清单、锁文件与 `src`。

## 首次启动与更新

```bash
mkdir -p library
cp .env.example .env
```

已有 `.env` 时保留并编辑它。局域网试用将 `XUNTU_BIND_HOST` 设为服务器的局域网 IPv4 地址（服务端会自动信任该 Host；若通过自定义局域网主机名访问，可在 `XUNTU_ALLOWED_HOSTS` 中以逗号分隔列出允许的主机名），`XUNTU_PORT` 是宿主机端口。`XUNTU_LIBRARY` 是提前创建的只读文献目录；不使用目录导入时可以保留空的 `./library`。使用已有数据时，按[备份与恢复](backup-and-restore.md#迁移到-docker-服务器)在首次启动前导入。

两台寻途之间按分类同步（「设置 → 数据迁移 → 从另一台同步」）：两边设同一个 `XUNTU_SYNC_TOKEN`（足够长的随机串），并在发起同步的一边用 `XUNTU_SYNC_PEERS` 列出对方的地址（逗号分隔，如 `http://192.168.1.50:8010`）。对方的 `XUNTU_ALLOWED_HOSTS` 要包含你用来访问它的主机名。没设口令时同步接口一律返回 401；不在名单里的地址不会被访问，重定向不跟随。同步只拉对方有差别的记录和缺的 PDF，不同步删除、设置与 API Key；要两边一致，在两边各拉一次。

```bash
docker compose build xuntu
docker compose up --no-build --pull never -d
docker compose ps
docker compose logs --tail=100 xuntu
```

访问 `http://服务器IP:端口`，健康接口为 `/api/health`。更新时拉取所用部署分支的新提交，再执行相同的构建与启动命令。阅读数据在 Compose 项目的 `xuntu-data` 命名卷中；保持 Compose 项目名，停止服务使用 `docker compose stop` 或不带 `-v` 的 `docker compose down`。

`XUNTU_IMAGE_TAG` 控制构建产物标签，默认 `local`。需要保留旧镜像时，每次更新设置新的标签。当前没有默认可拉取的已发布应用镜像；换服务器需重新构建，或用 `docker save` / `docker load` 传递已有应用镜像。

## 选择基础镜像

在 `.env` 中填写完整镜像引用，可以使用官方源、可信镜像站或已有的本地标签。默认值如下：

| Compose 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `XUNTU_NODE_IMAGE` | `node:22-alpine` | 前端构建；需 Node 22.18+（22.x）或 24+ |
| `XUNTU_PYTHON_IMAGE` | `python:3.12-slim` | 默认运行环境的 Python 基础镜像 |
| `XUNTU_UV_IMAGE` | `ghcr.io/astral-sh/uv:latest` | 默认提供 `/uv` 二进制的镜像 |
| `XUNTU_RUNTIME_IMAGE` | `python_with_uv` | Dockerfile 内部阶段，组合以上 Python 与 uv |

若已有预装 uv 的 Python 镜像，将 `XUNTU_RUNTIME_IMAGE` 设为该完整镜像引用。镜像需为 Debian 系 Python 3.12+ 环境，提供 `sh`、`useradd` 和 PATH 中可执行的 `uv`，并允许构建阶段以 root 创建用户与安装应用。例如，官方 uv 的 Python 3.12 派生镜像：

```dotenv
XUNTU_RUNTIME_IMAGE=ghcr.io/astral-sh/uv:python3.12-bookworm-slim
```

此时 BuildKit 跳过默认的 `python_with_uv` 与 `uv_source` 阶段，`XUNTU_PYTHON_IMAGE` 和 `XUNTU_UV_IMAGE` 不参与构建。uv 版本由运行镜像决定；如需强可复现性，可自行指定固定版本号或 digest。原有应用依赖、源码和启动命令仍由同一份 Dockerfile 管理。

公共镜像加速是可选项。例如 [DaoCloud](https://github.com/DaoCloud/public-image-mirror) 支持给完整上游镜像引用增加 `m.daocloud.io/` 前缀。镜像站可能限流或延迟同步，需在部署环境验证实际标签与平台。镜像变量只影响容器镜像，不改变 npm 或 Python 包源。

直接运行 `docker build` 不会读取 `.env`。此时用 `--build-arg NODE_IMAGE=...`、`--build-arg PYTHON_IMAGE=...`、`--build-arg UV_IMAGE=...` 或 `--build-arg RUNTIME_IMAGE=...` 传入对应值。

## 复用本地缓存

先用 `docker image ls` 查看当前 Docker context 中已有的完整标签，并在 `.env` 中配置对应镜像。缓存必须与构建使用同一 Docker daemon，且包含目标平台；单独的 `docker-container` 或远程构建器不会自动共享宿主机的镜像存储。

```bash
docker context show
docker buildx ls
docker compose build --builder default --pull=false xuntu
docker compose up --no-build --pull never -d
```

上例使用当前默认 Docker context 的 `default` 构建器，需确认其 driver 为 `docker`。使用其他 context 时选用与镜像列表相同 daemon 的 Docker driver。`--pull=false` 表示不强制更新基础镜像；标签或平台不匹配仍可能需要拉取。npm 和 Python 依赖缺少缓存时仍需网络，因此这不是完整离线构建。

此前通过替换命令生成的 `Dockerfile.local` 只属于临时部署文件。把其中的镜像选择迁入上述 `.env` 参数后，后续使用根目录 `Dockerfile`；临时文件已加入 Git 和 Docker 忽略规则。

## 缓存层级与产物

前端先复制 npm 清单并安装依赖，再复制源码进行构建。Python 先复制 `pyproject.toml`、`uv.lock` 安装第三方依赖，再复制应用源码完成安装。修改业务源码可复用第三方依赖层；依赖清单、锁文件、基础镜像或缓存状态变化可能触发重建。npm 与 uv 下载缓存使用 BuildKit cache mount。

Dockerfile 使用 BuildKit 内置前端，避免额外下载 `docker/dockerfile:1`。最终镜像包含 Python、应用源码和前端构建产物，以 UID 10001 运行；不包含前端 Node.js 工具链、`node_modules` 或论文数据。默认数据目录固定为 `/app/data`，由命名卷持久化。

## 排查拉取问题

查看构建日志中实际使用的镜像地址，对该完整地址运行 `docker pull`。使用了自定义源时，不要用另一个源的成功结果推断构建链路可用。

- `TLS handshake timeout` 或连接超时：查看失败的是 registry 还是 token 地址，再检查部署主机或构建器到该地址的网络、DNS、代理。
- `401 Unauthorized`：初始 401 可能是正常匿名 token 挑战；最终仍失败时，比较直接拉取和构建结果，并检查 Docker、Buildx 与所用 builder。不能仅凭 401 判定需要登录。
- 镜像成功拉取后在 `npm ci` 或 `uv sync` 失败：按包下载日志排查 npm/Python 包源，与容器镜像源分开处理。

Docker daemon 的代理独立于终端环境，配置方式见 [Docker 官方说明](https://docs.docker.com/engine/daemon/proxy/)。服务启动成功后仍需客户端能到达绑定地址；Compose 监听配置不会修改客户端 VPN 路由。共享范围见[安全边界](../SECURITY.md)。
