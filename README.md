# MoonTV 配置聚合器（GitHub Actions）

这个仓库会定时下载多个公开 MoonTV/LunaTV 订阅，解析 Base58 或 JSON 格式，按名称/API 中的规则剔除成人/18+ 来源，再按规范化后的 API URL 去重，生成可直接订阅的 `full.txt` 和可读的 `config.json`。

> “剔除 18+”是基于配置条目的 key、名称、描述、URL 等文本信号与人工黑名单做过滤，不能证明某个普通名称背后的站点绝对不提供成人内容。若需要更严格的结果，请人工维护来源白名单并定期检查输出。

## 使用

仓库发布内容包含来自公开第三方配置的来源条目。提交前应检查项目的用途、所在地法律与 GitHub 条款；如不需要某些来源，请先从 `sources.json` 移除。

1. 在 GitHub 新建一个空仓库。
2. 将本目录中的文件提交并推送至仓库默认分支。
3. 打开 **Actions**，允许此仓库的 GitHub Actions 执行工作流；如 GitHub 要求，启用 workflow 写入仓库的权限。
4. 到 Actions 运行 **Update MoonTV config**，选择 **Run workflow** 做首次聚合。
5. 之后每日 UTC 03:17 自动更新（北京时间 11:17）。工作流仅在生成文件发生变化时提交。
6. MoonTV 后台“配置订阅”填入 jsDelivr CDN 地址：

   ```text
   https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/full.txt
   ```

   可读 JSON：

   ```text
   https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/config.json
   ```

## 独立 TVBox 配置

`tvbox/` 是与 MoonTV 订阅分开的子系统，单独生成两份可直接用于 TVBox 的 JSON，不合并为总仓，也不生成成人配置：

- 影视配置（CDN 直连）：`https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/tvbox-video.json`
- 直播配置（CDN 直连）：`https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/tvbox-live.json`

GitHub Actions 中的 **Update TVBox configs** 每周运行一次，也支持手动触发；其 TLS 校验、成人源排除、测试和门槛说明见 [`tvbox/README.md`](tvbox/README.md)。MoonTV 的 `full.txt` / `config.json` 仍只由原有 MoonTV 工作流管理。

## 输入来源与优先级

`sources.json` 中 `sources` 数组的顺序就是优先级顺序：较前的来源胜出并保留其整条配置记录。默认配置依次拉取 hafrey1 的普通 `jin18`、heardic 的普通 `jin18`、smallmain 的完整 `full`、DaLongZhuaZi 的合并订阅。后两个虽然可能包含成人条目，但会经过过滤器。若地址失效，可以在 `sources.json` 删除或替换；建议让可信、已检查的普通源排在前面。

去重只认规范化后的 API URL：协议、路径、查询参数都保留；域名大小写、默认端口和 URL fragment 会规范化。`http` 和 `https`、路径尾斜线、查询参数不同均视作不同 API，避免错误合并。

## 管理过滤规则

编辑 `sources.json`：

- `exclude_patterns`：正则表达式，忽略大小写，并对 key、name、api、detail 等字符串做 Unicode NFKC 规范化后匹配。成人相关词条将整条来源排除。
- `exclude_keys`：精确排除某个 `api_site` key（忽略大小写）。
- `exclude_apis`：精确排除某个 API URL（忽略大小写；匹配会规范化协议主机大小写、默认端口和 fragment，但保留协议、路径及查询字符串）。
- `sources`：上游地址，按顺序决定重复 API 保留哪条。
- `min_sources_ok`（可选，默认 1）：要求至少成功拉取多少个来源。默认值 2，失败过多时工作流报错，不覆盖已有订阅结果。
- `min_entries`（可选，默认 1）：发布前要求至少保留多少个有效 API。默认值 30，避免上游异常时发布残缺结果。
- `timeout_seconds`、`max_download_bytes`：抓取超时和单个来源文件大小上限。

过滤规则会在去重前执行。请用 Actions 的手动运行验证改动；仓库带有本地测试：

```bash
python -m unittest discover -s tests -v
python aggregator.py
```

脚本仅负责配置文件处理，不调用每个视频源的 API，也不验证其内容可用性。远程配置请按不可信输入对待；输出会拒绝含 URL 用户信息或常见凭据查询参数（如 `token`、`key`、`password`）的 API 条目。仍请不要把账号、密码或私有 token 加入订阅文件。

## 生成文件

- `full.txt`：MoonTV Base58(JSON UTF-8) 编码订阅文本。
- `config.json`：相同结果的可读 JSON。
- 两个文件由同一串 JSON 字节生成，脚本会验证 Base58 解码后与 JSON 文件字节完全相同。

## 许可证与来源

输入来源属于各自公开仓库；请遵守其许可证、站点条款及所在地区的法律法规。本项目只自动处理公开的配置数据，不托管媒体内容，也不保证源的安全性、可用性或合法性。
