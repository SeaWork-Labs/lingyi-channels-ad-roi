# 接口与参数说明

所有请求由 `scripts/adroi_client.py` 发出，你不需要自己拼 HTTP。
本文只说明**参数怎么填**，以及**返回里哪些字段要讲给用户**。

- 鉴权：`Authorization: <裸 key>`（不带 `Bearer`），key 取自技能目录 `config.json` 的 `LY_API_KEY`
- 服务地址：`config.json` 的 `BASE_URL`。当前阶段允许 HTTP（会提示一次），上线对外前应换成 HTTPS；设 `LY_REQUIRE_HTTPS=1` 可强制拦截非 HTTPS 地址
- 响应信封：`{api_version, result, code, biz_code, message, timestamp, data}`；
  `code=200` 为成功，业务失败统一走 HTTP 400，语义由 `biz_code` 承载

---

## 一、会话

### `start` —— 建会话

| 参数 | 说明 |
|---|---|
| `--project` | 项目名，出现在报告封面 |
| `--benchmark` | 是否采集赛道与达人基准（**会扣点**，跑前必须告知用户） |
| `--keyword` | 赛道关键词，选基准时必填 |
| `--platforms` | 采集平台，逗号分隔：`channels,douyin,xiaohongshu,kuaishou,bilibili`；不填用服务端默认集 |
| `--pages` | 每平台翻页数（1-4），不填用服务端默认 |
| `--kol-keyword` | 达人搜索词，留空复用赛道关键词 |
| `--kol-budget` | 达人投放预算（元）。**同时是达人采集的开关**：不给就只采内容基准（60 点），给了才采达人报价（120 点）。这个数还用于粗筛，把买不起的和一个人吃掉整个预算的达人排除掉。另外达人只有小红书蒲公英一个来源，`--platforms` 里没有 `xiaohongshu` 时不会采，原因写在返回的 `warnings` 里 |
| `--wait` | 等基准采集完成再返回（内部轮询） |

返回：`task_id`、`status`、`estimated_points`（**先告知用户再继续**）。

### `status` —— 轮询

`status` 取值：`benchmarking` 采集中 / `ready` 可测算 / `reported` 已出报告 / `failed` 采集失败。

返回里的 `benchmark` 是**摘要**（样本量、达人条数、是否够格当基准、告警），不是明细。
`benchmark.warnings` 非空时**必须转述给用户**——那是"这份数据不能当基准用"的提示。

---

## 二、参数文件（`--params`）

`forecast` 与 `plan` 共用同一份，**必须是同一个文件**，否则两份报告里的预算会对不上。

```json
{
  "project": "夏季防晒霜 · 视频号+小红书投放",
  "budget": 120000,
  "days": 30,
  "goal": "商品下单",
  "platform": "视频号信息流",
  "aov": {"min": 180, "mode": 199, "max": 235},
  "target_roi": 2.6,
  "target_gmv": 400000,
  "repurchase_coef": 0.75,
  "economics": {
    "gross_margin": 0.62,
    "fulfillment_rate": 0.06,
    "platform_fee_rate": 0.02,
    "influencer_commission_rate": 0.0,
    "return_rate": 0.08,
    "return_recovery": 0.7,
    "other_variable_rate": 0.0
  },
  "channels": [
    {"name": "视频号信息流", "budget_share": 0.65, "plans": 2},
    {"name": "小红书聚光", "budget_share": 0.35, "plans": 2}
  ],
  "learning": {"plans": 4, "premium": 0.4},
  "simulations": 10000,
  "seed": 42,
  "assumptions": ["客单价与毛利率由用户提供（实测）"]
}
```

### 字段说明

| 字段 | 必填 | 说明 |
|---|---|---|
| `budget` | ✅ | 总预算（元） |
| `days` | | 投放周期（天），默认 30 |
| `goal` | | 转化目标：`商品下单` / `表单留资` / `加企微` / `公众号涨粉` / `进直播间` / `直播间成交` |
| `platform` | | 未给 `channels` 时的默认平台 |
| `aov` | | 客单价。支持 `199`、`[180,199,235]`、`{"min":..,"mode":..,"max":..}` 三种写法 |
| `target_roi` | | 目标 ROI；不填则服务端取保本线 ×1.2 |
| `target_gmv` | | 给了就额外做**反向测算**（要达成这个 GMV 得花多少钱、CVR 要多高、可不可行） |
| `repurchase_coef` | | 90 天复购系数；>0 时报告会多出「双口径 ROI」一节 |
| `economics` | ✅ | `net_margin` / `gross_margin` / `cogs_rate` **至少给一个**，否则算不出保本 ROI |
| `channels` | | 渠道列表；`budget_share` 会被归一化，不用凑成 1 |
| `learning.plans` | | 计划总条数，影响学习期成本与"日预算最多支撑几条计划" |
| `simulations` | | 蒙特卡洛次数，1000-50000，默认 10000 |
| `seed` | | 随机种子；**同一份输入 + 同一个种子结果完全可复现** |

**三点估计怎么填**：用户给了区间就填三点；只给一个数就填单值
（服务端会按效果广告的常见波动幅度把它展开成区间——单点数字在这套模型里没有意义）；
一个数都给不出就**整个字段不写**，服务端用行业基准填并标注为假设值。

`channels[].cpm / ctr / cvr / aov` 同理——用户有自己的历史数据才填，没有就留空。
**用户的历史数据永远优先于任何基准。**

---

## 三、计划书语境（`--brief`，可选）

```json
{
  "selling_points": ["清爽不假白", "防水防汗", "敏感肌可用"],
  "formats": ["信息流广告", "达人种草"],
  "landing": ["微信小店", "企微私域"],
  "cold_start": true,
  "existing_creatives": 8,
  "weekly_creative_capacity": 4,
  "constraints": ["不投未成年人群"],
  "priority": "保 ROI",
  "campaign_nodes": ["6·18 大促", "月底发薪日"]
}
```

| 字段 | 影响什么 |
|---|---|
| `selling_points` | 素材测试矩阵的「卖点 × 钩子」组合 |
| `landing` | 承接链路检查清单只列用得到的项：`微信小店` / `小程序` / `企微私域` / `站外电商` / `表单` / `直播间` |
| `existing_creatives` + `weekly_creative_capacity` | 算**素材储备率**；<1.0 会在风险里点名（放大期一定卡住） |
| `cold_start` | 是否预留学习期预算与"别调价"提示 |
| `priority` | 目标排序：`要 GMV` / `要量` / `保 ROI`，三者不可兼得 |

---

## 四、复盘（`review`）

`--data` 直接给用户从后台导出的 CSV / TSV **原文**，列名不用整理——服务端认这些写法：

- 消耗：消耗 / 花费 / 成本 / cost / spend / 消费 / 广告消耗
- 曝光：曝光 / 展示 / 曝光量 / impressions / show / 展现量
- 其余：日期、平台、计划名、素材ID、点击、转化数、GMV 同理

**至少要有「消耗」和「曝光」两列**，否则退出码 2。
有「计划名」才能做计划四象限；有「素材ID + 日期」才能做素材衰退预警——
给不出明细时也能做，但只能定位到平台层。

| 参数 | 说明 |
|---|---|
| `--target-roi` | 目标 ROI |
| `--aov` | 客单价；不给就用实际数据推算 |
| `--margin` | 净毛利率，**不给就没有盈亏判定**（只有"达没达标"，没有"赚没赚"） |
| `--targets` | 分项目标 JSON（`{"cpm":..,"ctr":..,"cvr":..,"aov":..}`）；给了它归因基线就用用户自己的历史目标，比行业基准准得多 |

---

## 五、增量测试（`experiment`）

### `design` —— 设计实验

| 参数 | 说明 |
|---|---|
| `--kind` | `geo` 地域对照（推荐）/ `onoff` 开关测试 / `holdout` 人群对照 |
| `--baseline-gmv` | 当前月 GMV（元），必填 |
| `--budget` | 月广告预算（元），必填 |
| `--cv` | 日 GMV 变异系数，默认 0.25；业务波动越大需要的样本越多 |
| `--mde` | 最小可检测提升，默认 0.08 |
| `--regions` | 可用地区总数，默认 20 |

返回里的 `implied_iroas_at_mde` 是最该讲的一个数：
**只有真实增量 ROI 高于它，这个实验才有把握测出来。**

### `analyze` —— 分析结果

`--data` 给 CSV：`日期 / 分组 / GMV [/ 地区]`，分组取值 `treat` 与 `control`（中文「实验组/对照组」也认）。
`--spend` 是实验期实验组的广告花费。
`--platform-roi` 给了同期后台 ROI 就会多算一个**归因折扣系数**——这是最有长期价值的产物。

---

## 六、交付报告（`report`）

| 参数 | 说明 |
|---|---|
| `--out` | HTML 输出路径（必填）——**这是主交付路径** |
| `--include` | 只出这几节，逗号分隔：`plan,forecast,review,experiment_design,experiment_analysis`；留空表示这次会话做过的都出 |
| `--no-upload` | 不上传对象存储归档 |

归档地址带 `Content-Disposition: attachment`，**分享出去是下载不是渲染**——
所以要给用户的是本地 HTML 文件路径，不是那个 URL。

---

## 七、返回里必须转述的字段

| 字段 | 出现在 | 怎么用 |
|---|---|---|
| `verdict` + `recommended_action` | forecast | 一句话总判定，放最前面 |
| `talking_points` | 全部 | 逐条讲，这是结论主体 |
| `risk_flags` | 全部 | **一条都不能省** |
| `next_steps` | review | 讲完结论后的下一步建议 |
| `benchmark.warnings` | status | 这份基准不能当基准用的提示 |
| `ops.max_plans_supported` | forecast / plan | 小预算方案里最硬的一条约束 |
| `reserve_ratio` | plan | <1.0 时放大期一定卡住 |
