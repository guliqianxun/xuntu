# 官网（moxunzhi.com）

`public/` 里是什么，线上就是什么：没有构建步骤，没有第三方脚本，不统计访客。由 Cloudflare Workers 静态资源托管。

## 本地看

```bash
cd apps/site
npx wrangler dev
```

标题用的是裁剪过的思源宋体（`public/fonts/`，OFL）。改了标题文字后重新裁剪，命令在 `scripts/build_site_font.py` 开头。

## 部署

```bash
npx wrangler login     # 第一次，浏览器里授权
npx wrangler deploy
```

域名写在 `wrangler.jsonc` 的 `routes` 里，部署即生效。

### 域名原来给 ISBE 用

2026-12-15 ISBE 暂时下线，`moxunzhi.com` 改由这里接管，旧链接会看到 `404.html` 的说明。

接管用的是 Workers 路由（`moxunzhi.com/*`），挡在原来的 DNS 记录前面。那条记录属于 ISBE 的 Cloudflare 隧道 `isbe`，**不要删**：在隧道里删掉 `moxunzhi.com` 这个 Public hostname，DNS 记录会一起消失，官网和桌面版更新都会打不开。停掉服务器上的 `cloudflared` 没有影响。

以后想彻底脱开隧道：先在隧道里删掉这个主机名，马上把 `routes` 改成 `{ "pattern": "moxunzhi.com", "custom_domain": true }` 再部署，中间会断几分钟。

要恢复 ISBE，给它换一个子域名：在隧道里加一条 Public hostname，把 `ISBE_PUBLIC_URL` 改成新地址。`moxunzhi.com` 不能还回去，桌面版从这里取更新。

Cloudflare 会自动往页面里加访客统计脚本，被 `public/_headers` 的安全策略拦下了，放宽策略时留意。

## 发布一个新版本

桌面版每天读一次 `https://moxunzhi.com/updates/latest*.yml`。这个文件写什么版本，所有已安装的客户端就会被提示更新到什么版本，所以它单独发布：

1. 把 `CHANGELOG.md` 的 `## [未发布]` 改成 `## [<版本>] - <日期>`，再打标签，等 GitHub Release `v<版本>` 里的安装包齐全。这一节就是客户端里显示的更新说明和 Release 正文；没有这一节，发布和下面第 4 步都会停下。
2. 把 Release 的文件下载到一个空文件夹，**不要**用本地另外打的包（校验值会对不上）：
   `gh release download v<版本> -R guliqianxun/xuntu -D <文件夹>`
3. 装一次 Windows 安装包，确认能打开。
4. `uv run python scripts/publish_update_feed.py <版本> <文件夹>`：生成 `public/updates/`，并逐个确认线上文件能下载、大小一致。
5. 提交，`npx wrangler deploy`。

撤回：把 `public/updates/` 恢复到上一版再部署。已经更新的客户端不会自动降级。

安装包本身放在 GitHub Releases，`/updates/download/*` 只是跳转（`public/_redirects`）。以后换到 R2 或别处，只改这一行，已安装的客户端不受影响。**`/updates/` 这个地址写进了每个客户端，不能改也不能停。**
