# TVBox 多分类聚合器

TVBox 是本仓库的主要项目。本目录负责采集并验证 TVBox 站点，按影视、直播、听书音频、黄色资源、成人资源分类输出。每类单独提供 JSON 仓；另提供多仓入口和单文件全量备选仓。发布地址均使用项目自己的 jsDelivr CDN。采集、验证和订阅入口的组织方式参考 [ShanguiL/tvbox-multi](https://github.com/ShanguiL/tvbox-multi)，并扩展黄色资源分类和网盘排除规则。

## 输出文件

- `tvbox-video.json`：普通影视仓。
- `tvbox-live.json`：普通直播仓及验证通过的直播列表。
- `tvbox-audio.json`：听书和音频仓。
- `tvbox-yellow.json`：黄色资源仓。
- `tvbox-adult.json`：成人资源仓。
- `tvbox-multi-repo.json`：TVBox `urls` 多仓入口，引用以上分类仓。
- `tvbox-all.json`：不支持多仓格式时使用的单文件全量备选仓，合并站点和直播列表。

访问链接见仓库根目录 [`README.md`](../README.md)。`report.md` 和 `state.json` 记录最近一次采集统计。

## 分类与过滤

显式成人标记优先归入成人仓；黄色、福利、情色等较宽泛标记归入黄色资源仓；听书/音乐标记归入音频仓；直播标记归入直播仓；其余归入影视仓。分类信号取站点名称、key、API 和其上游仓名称。全量备选仓中，若站点名称本身没有分类字样，会加上“黄色·”或“成人·”前缀。

网盘资源依据中文网盘/云盘标记、明确的 CSP 网盘 provider 名和常见网盘服务域名排除。检测覆盖入口、多仓子入口、站点和直播地址；常规“分享”字样、`type=4` 或 `csp_` 前缀本身不会触发排除。

上游来源的名称可能不完整，因此分类和网盘规则是基于配置文本的筛选。采集结果写入前会再次扫描发布配置中的站点和直播地址；检测到网盘候选时将停止发布，避免将其放入分类仓或全量备选仓。

## 自动与手动更新

GitHub Actions 中的 **Update TVBox configs** 每周一 UTC 04:41 运行，也支持手动触发。它先运行单元测试，再执行采集器；有效站点不足 10 个时不会覆盖已有订阅文件。递归默认最多抓取 1,500 个唯一配置，并优先保留成人和黄色分类上下文，避免某些多仓入口的海量子仓拖住更新；需要完整递归时可传 `--max-configs 0`。单配置请求超时默认为 8 秒，可用 `--fetch-timeout` 调整。抓取采用系统 TLS 证书和主机名校验。

从仓库根目录运行：

```bash
python -m unittest discover -s tvbox/tests -v
python tvbox/collect.py --min-sites 10
```

入口及探测设置位于 [`upstreams.json`](upstreams.json)。
