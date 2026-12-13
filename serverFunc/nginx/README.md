# 警长站点传输策略

本目录供本地生成与复核。它不连接服务器，不重载 Nginx，不修改发布页或公告。正式应用须等用户复测并确认。不要把两个片段分别追加到旧站点。旧 API 的 `limit_rate $jx3bla_send_rate` 会覆盖站点设置。

## 生成候选

在仓库根目录运行。目标文件必须尚不存在。

```powershell
python -m serverFunc.nginx.BuildConfig tests/fixtures/nginx/jx3bla.20261212.conf build/jx3bla.candidate.conf
git diff --no-index -- tests/fixtures/nginx/jx3bla.20261212.conf build/jx3bla.candidate.conf
```

[基线](../../tests/fixtures/nginx/jx3bla.20261212.conf) 由项目本地发布记录、掉落研究页授权配置和 2026-12-12 共享主机限速记录复原。LF 版本共 5,017 字节，SHA-256 为 `e43e25a6c6535061485eee925f3bb0649a7e30e2b2d67f03e260e8eaf440d88f`，与当次重载后的校验结果一致。本轮未读取生产站点。生成器兼容 Windows 检出的 CRLF，其他差异会停止生成。候选包含完整的站点配置，仍依赖原站点的 TLS、ACME 和证书文件。

## 生效范围

| 入口 | 候选设置 |
| --- | --- |
| `jx3bla.moeheart.cn` 的 HTTP、HTTPS | 每个响应 512 KiB/s，覆盖 API、下载、主页、`/release/`、历史版本页、`/assets/`、`/static/`、`/loot/`、研究报告和 `/boxApi/equip/`。忽略上游 `X-Accel-Limit-Rate` 和 `X-Accel-Buffering`。不对共享端口、其他站点或网卡设置规则。 |
| `/downloads/` | 所有版本、IP 和工作进程共享 3 个 GET 传输名额。GET 启动频率合计 3 次/秒，空闲时最多 3 个立即通过，再有 3 个可短暂排队，超量或没有空闲传输名额时返回 429 并提示 30 秒后重试。Range 占用同一份配额，HEAD 可独立检查。缺失文件返回 404。 |
| 24 个主 API 和 5 个掉落 API | HTTP/1.1 直传请求正文。响应保留内存缓冲，禁用代理响应临时文件。保留 200 MiB、掉落 2 MiB 请求上限和原有转发头，掉落仍要求 HTTPS 并关闭其 API 访问日志。研究报告的鉴权和内部路由保持原样。 |
| 公开复盘、战斗、角色、地图、榜单与资源 | 按 `Accept-Encoding` 为 JSON 和资源中的 JS、CSS、SVG 开启 gzip，最小长度 1 KiB。已压缩内容原样转发。百分位由应用独立协商编码，保留对应 ETag。 |

三个长期下载合计约 1.5 MiB/s。Nginx 按请求调度，可有短时突发。启动频率限制能约束连续小分段造成的突发；它不保证任意时间窗口的总带宽。下载目录外的并发响应仍可叠加。代理关闭请求缓冲后，应用慢读才能逐步影响上游，TCP 和代理仍有少量在途数据。响应限速本身不能限制已经到达服务器的请求正文。直连 8009、第三方历史网盘和独立地址查询服务不经过这个虚拟主机。

## 计数和兼容观察

新增 `/var/log/nginx/jx3bla-download.log`，每行 JSON 仅含时间、白名单安装包名、方法、状态、字节、长度、完成标志和耗时。仅计 `j3jz.exe` 或 `j3jz-主.次.补丁.exe`。专用日志不含 IP、账号、查询参数、Cookie 或请求头。原有 combined 日志独立保留，仍需按既有权限和轮转规则保护。下载日志不对外提供。

```powershell
python -m serverFunc.DownloadStats jx3bla-download.log jx3bla-download.log.1 jx3bla-download.log.2.gz
```

输入使用互不重叠的本地日志。按安装包返回 `complete`（GET 200、请求完成、发出字节数等于正的 Content-Length）、`incomplete`（其他 GET 200）、`rangeResponses`（GET 206 次数）、`busy`（GET 429 次数）。HEAD、304 和错误页均不计入完整下载。格式损坏的行计入 `malformed`。这衡量服务端完整发送次数。自动校验、重复下载也可能计入，分段不合并，不代表独立用户数、成功安装数或页面点击量。

`jx3bla-transfer.log` 保留原有三类，增加 `api` 和 `legacy` 字段。后者仅给 `uploadActorData`、`uploadReplayPro`、`getAttribute`、`getGroupAttribute`、`getMultiPlayer`、`userLvlup` 写入接口名，便于评估旧版调用，其他请求填 `-`。本次保留这六个接口。上线后应结合轮转周期、直连请求和外部调用方复核需求，再决定下线范围。

## 隔离验证

指定带 `auth_request`、`gzip`、`limit_req`、`limit_conn` 的本地 Nginx 可执行文件。未指定时跳过真实网关测试，其他四项单测仍运行。

```powershell
$env:JX3BLA_NGINX = (Resolve-Path .local/loot-study/auth-qa/nginx-1.28.0/nginx.exe).Path
python -m unittest discover -s tests -p "test_nginx*.py" -v
```

2026-12-12 本地 Windows Nginx 1.28.0，5 项通过。测试在临时目录运行 `nginx -t` 和单进程 Nginx，用回环服务代替 API 与第三方上游，去掉外部 TLS 和 ACME 依赖。三个 2 MiB 文件并发传输用时 4.219 秒，每路约 485.4 KiB/s。第四个请求下载另一版本的分段，返回 429 和 `Retry-After: 30`，同时 HEAD 仍返回 200。随后六次连续 64 字节分段均返回 206，共 1.011 秒。模拟装备上游试图通过响应头关闭限速和缓冲，2 MiB 仍耗时 4.218 秒。另验了上传前半段提前抵达上游、gzip 与原样响应、ETag、掉落 HTTP 限制、下载日志与轮转汇总。

单独隔离限速层很重要。两向都关闭代理缓冲时，应用端限速会掩盖网关问题。实测不限速的模拟百分位上游返回 2 MiB 仅耗时 0.035 秒，日志显示 `rate=0`。最终配置只关闭请求缓冲，保留响应缓冲，禁用响应临时文件，复测同一请求为 3.938 秒，日志显示 `rate=524288`。回归同时检查耗时和日志。

9.0.7 部署时已核对站点副本并备份原文件。正式配置 SHA-256 为 `b4a773448935e1b575702bc38733265adc5d6088f6c29d5c86ff8aa13e6f9c7a`，生产验收见[发布记录](../../docs/9.0/9.0.7发布记录.md#正式包与线上验证)。生成器输入仍为调整前的基线，不能再次套在已更新的配置上。后续改动要先复核线上差异。上述本地测试不衡量玩家延迟。
