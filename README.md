# MoviePilot 插件库

## 猫眼榜单订阅 Plus（MaoyanRankPlus）

基于 MoviePilot 官方仓库的猫眼榜单订阅插件（原作者：逗猫）。保留电影票房、网络电影、电视剧、网剧、综艺及各平台热度榜单、榜单数量、周期执行、立即执行、历史记录、重复订阅检查及原有剧集季号识别逻辑，新增**题材 / 风格过滤**。

| MoviePilot | 插件版本 | 安装目录 |
|---|---|---|
| V2 ≥ 2.12.0 | 3.7.0 | `plugins.v2/maoyanrankplus/` |
| V3 ≥ 3.0.0 | 4.2.0 | `plugins.v3/maoyanrankplus/` |

### 安装

在 MoviePilot 中打开设置 → 插件市场，添加以下 GitHub 仓库地址：

```text
https://github.com/shanyan-wcx/MoviePilot-Plugins
```

刷新插件市场并安装「猫眼榜单订阅 Plus」。如原版猫眼榜单订阅仍在运行，建议先停用原版，避免它不经过题材过滤就添加订阅。Plus 使用独立的插件 ID、配置和历史记录，不覆盖原版设置或历史，也不会删除已添加的订阅。

市场索引按 V2/V3 分开维护，采用源码文件方式安装（无需 Release 压缩包）。

### 筛选规则

1. 先按照各平台配置获取猫眼热度榜单前 N 名，保留原有排名和数量设置。
2. 由 MoviePilot 识别媒体，读取标准风格以及已返回的豆瓣、TMDB 明确题材数据。
3. 未命中时，若启用了「豆瓣补充题材」，使用宿主的豆瓣接口补充：优先使用已知豆瓣 ID，否则根据标题、IMDb ID、年份、类型和季号匹配；缺少用于消歧的年份或 IMDb ID 时不执行名称补查。
4. 多选题材为**或（OR）**关系，命中任意一个即可；为空时不限制，且不新增豆瓣请求。自定义题材输入后按回车确认。
5. 支持中文、常见英文、TMDB 类型 ID、部分同义词。按完整题材名称匹配，不扫描剧情简介、标题或媒体库分类，避免把剧情中的关键词误认为题材。
6. 找不到匹配题材、豆瓣补查失败且原有元数据未命中时，跳过该作品，不写入订阅历史；下次运行仍可重新匹配。只筛选榜单原有排名范围，不从第 N 名之后补足数量。

筛选对所有启用的榜单类型生效。默认留空，维持原版的不限制行为。

### 推荐设置：近期热门女频剧

| 配置 | 建议 |
|---|---|
| 订阅类型 | 电视剧热度榜单、网剧热度榜单 |
| 全网热门订阅 | 开启 |
| 榜单条数 | 10 |
| 题材 / 风格 | 爱情 |
| 豆瓣补充题材 | 开启 |
| 执行周期 | `0 */6 * * *` |

如希望把古装、奇幻等其他题材也纳入，可自行加选，但因多选为 OR，会扩大范围。**女频不是统一的 TMDB/豆瓣题材标签**；爱情可以近似筛选，但不能保证所有命中都是女频，也可能遗漏未标注爱情的女频剧。TMDB 电视分类本身没有独立爱情类型，因此建议开启豆瓣补充。榜单热度表示近期热度，不保证作品首播时间一定是最近；此版本未添加额外首播日期限制。

### 测试

```sh
python -m unittest discover -s tests -v
python -m compileall -q plugins.v2 plugins.v3
```

测试以实际插件方法配合模拟宿主验证题材匹配、过滤发生在订阅之前、豆瓣补查与异常处理、空配置兼容性、历史去重及市场索引。尚未在真实 MoviePilot 容器内进行在线榜单与端到端订阅测试。

### 来源与许可

- 原版：[MoviePilot-Plugins](https://github.com/jxxghp/MoviePilot-Plugins)（V2 3.6 / V3 4.1.4，逗猫）。
- [原作者](https://github.com/baozaodetudou)。
- [MoviePilot V3 插件开发指南](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/Plugin_Development.md)；[仓库与发布指南](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/Repository_Guide.md)。
- 改动日期：2026-12-10。保留原项目 GPL-3.0 许可，完整许可证见 [LICENSE](LICENSE)。
