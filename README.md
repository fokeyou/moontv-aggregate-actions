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

直播仓包含通过检测的 `lives` 列表。只发布影视、直播、听书音频三个普通分类仓；全量备选仓仅汇总通过过滤的普通站点与直播源，也不收录成人源。旧成人/黄色仓不再发布。

成人源在采集阶段整源排除：采集入口、递归子仓、站点元数据、接口分类和样本、可读远程规则或直播频道名中发现成人、黄色、色情、情色、福利等信号，即排除对应整源；含普通与成人分类的混合接口也整体排除，不只隐藏分类。为防已识别成人源重新引入，[拒绝指纹表](tvbox/excluded-adult-fingerprints.json)仅保存 SHA-256 拒绝指纹，不保存资源 URL 或名称，也不是可订阅仓。网盘搜索、网盘播放和云盘分享类条目会在递归收集和发布前检查中排除。

发布前对所有输出（含多仓入口、三个分类仓及全量备选仓）再次校验成人和网盘排除结果；校验失败则停止发布并保留旧输出。检测仅能覆盖可读取的配置、接口响应及规则；封闭 JAR、无法读取的规则和上游后续变化存在检测边界，不能保证绝对安全。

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
