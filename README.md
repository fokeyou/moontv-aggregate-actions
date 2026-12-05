# TVBox 多分类配置聚合

本仓库以 TVBox 配置聚合为主：递归展开公开上游仓库，在采集阶段排除成人源，逐个验证其余站点和直播源，排除网盘类资源，再生成影视、直播、听书音频三个普通分类仓、多仓入口和单文件全量备选仓。MoonTV 聚合器作为附加模块保留，订阅与工作流独立。

## TVBox 订阅

所有发布链接使用本仓库的 jsDelivr CDN。

**主入口：多仓格式**

```text
https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/tvbox-multi-repo.json
```

支持 `urls` 多仓订阅的 TVBox 客户端填入此链接，即可加载分类仓。

**备选入口：单文件全量仓**

```text
https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/tvbox-all.json
```

客户端不支持多仓订阅时使用。站点和直播源都在单个标准 TVBox JSON 中。

**单个分类仓**

| 分类 | CDN 订阅地址 |
|---|---|
| 影视 | `https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/tvbox-video.json` |
| 直播 | `https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/tvbox-live.json` |
| 听书 / 音频 | `https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/tvbox-audio.json` |

只发布影视、直播、听书音频三个普通分类仓；全量备选仓仅汇总通过过滤的普通站点与直播源，也不收录成人源。旧成人/黄色仓不再发布。直播仓的 `sites` 为空，`lives` 引用按 `分组,#genre#` 模板生成的中国中文电视台 TXT；全量备选仓使用同一列表。M3U 文件继续作为兼容输出保留。

**中文 IPTV 输出**

- Guovin/iptv-api `#genre#` 分组格式：`https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/iptv-cn.txt`
- 兼容 M3U 播放列表：`https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/iptv-cn.m3u`
- 频道与来源证据：`https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/iptv-cn.json`

提交并发布到 `main` 后，新增分组 TXT 可通过 CDN 使用；本地生成的文件不会自动更新远端。采集先检查原始直播列表，发现成人信号即整源排除，再按台名、地区、语言和分组等可读证据筛选中国中文频道；明确非中国、非中文或证据不足的频道，以及显式网络电台/广播、非中文民族语言频道、单场赛事或回放条目均排除，不按服务器 IP 所在国判断。来源文件须有最近一个日历月内的可核验更新时间：GitHub 文件使用指定路径和版本的提交记录，其他 HTTP 来源使用 `Last-Modified`；按实际探测时刻核验，发布前再复核 UTC 一日历月截止线，未知、过期或核验失败均拒绝，不用抓取时间充当更新时间。

候选频道规范化已知安全台名别名后按台合并，同一台保留多个不同地址；同一精确 URL 若仍跨不同台号或城市，则剔除歧义路线及变空台，不以 URL 强行并台。JSON 的 `sources` 保存最终有地址贡献的来源及更新时间证据，`channels[].urls` 保存各台地址，并分别记录台号与 URL 的组合数、全局唯一 URL 数和歧义剔除统计。整轮通过最低站点数及发布前校验后，即使没有合格频道也写出空直播产物、移除直播引用，清除旧列表。列表验证不代表每条流已实测播放或长期在线，详见 [TVBox 说明](tvbox/README.md)。

成人源在采集阶段整源排除：采集入口、递归子仓、站点元数据、接口分类和样本、可读远程规则或直播频道名中发现成人、黄色、色情、情色、福利等信号，即排除对应整源；含普通与成人分类的混合接口也整体排除，不只隐藏分类。为防已识别成人源重新引入，[拒绝指纹表](tvbox/excluded-adult-fingerprints.json)仅保存 SHA-256 拒绝指纹，不保存资源 URL 或名称，也不是可订阅仓。网盘搜索、网盘播放和云盘分享类条目会在递归收集和发布前检查中排除。

发布前对所有输出（含多仓入口、三个分类仓、全量备选仓及三个 IPTV 文件）再次校验成人和网盘排除结果；校验失败则停止发布并保留旧输出。检测仅能覆盖可读取的配置、接口响应及规则；封闭 JAR、无法读取的规则和上游后续变化存在检测边界，不能保证绝对安全。

订阅状态及本轮统计：

```text
https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/report.md
```

## 更新与维护

GitHub Actions 中的 **Update TVBox configs** 每周运行，也可手动触发。发布前先运行 TVBox 单元测试；采集器要求达到最低有效站点数量才会覆盖旧结果。入口列表位于 [`tvbox/upstreams.json`](tvbox/upstreams.json)，分类和过滤逻辑见 [`tvbox/README.md`](tvbox/README.md)。抓取使用系统证书链和主机名校验。

从仓库根目录手动运行：

```bash
python -m unittest discover -s tvbox/tests -v
python tvbox/collect.py --min-sites 10
```

## MoonTV 附加模块

MoonTV 聚合器独立生成 Base58(JSON UTF-8) 订阅和可读 JSON，不影响 TVBox 订阅。

- Base58 订阅：`https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/full.txt`
- JSON 配置：`https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/config.json`
- 来源列表：[`sources.json`](sources.json)
- 工作流：**Update MoonTV config**，每日 UTC 03:17 运行

MoonTV 模块由原有 `aggregator.py` 和 `.github/workflows/update.yml` 管理；TVBox 使用独立的采集器、来源列表和工作流。

`full.txt` 是 JSON UTF-8 内容的 Base58 编码，`config.json` 是相同配置的可读版本。编辑 [`sources.json`](sources.json) 可调整上游顺序和过滤规则；其中 `exclude_patterns` 匹配成人标记，`exclude_keys` 与 `exclude_apis` 用于精确排除条目。MoonTV 工作流每日 UTC 03:17 自动更新，也可手动运行。根目录手动命令：

```bash
python -m unittest discover -s tests -v
python aggregator.py
```
