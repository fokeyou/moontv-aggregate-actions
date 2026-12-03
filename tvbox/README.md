# TVBox 视频 / 直播配置

本目录是独立的 TVBox 子系统，与仓库根目录的 MoonTV `full.txt`、`config.json` 和聚合流程分开运行。它只生成两份 TVBox JSON：

- `tvbox-video.json`：影视站点
- `tvbox-live.json`：直播站点及验证通过的直播列表

不会生成总仓、多仓订阅链接、音频仓或成人仓。工作流每周一 UTC 04:41 更新，也可在 GitHub Actions 中手动触发；发布前运行本目录的单元测试，并要求至少 10 个已验证站点，避免上游大面积失败时覆盖现有配置。

## 手动运行

从仓库根目录执行：

```bash
python -m unittest discover -s tvbox/tests -v
python tvbox/collect.py --min-sites 10
```

也可在 `tvbox/` 目录直接运行 `python collect.py --min-sites 10`。入口配置在 [`upstreams.json`](upstreams.json)，请先审阅来源并遵守各来源的条款。抓取使用系统默认 TLS 证书校验；若来源不可达，会记录在报告中而不会关闭 TLS 校验或转发给第三方代理。

成人来源依据入口及递归仓库的名称、URL、站点/直播元数据和直播频道名过滤。自动规则不能证明任意第三方内容绝对安全，请审查来源与生成结果。未达到站点数量门槛时，脚本不会替换 TVBox 输出文件。
