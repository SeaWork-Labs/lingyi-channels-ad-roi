# 视频号投放策略（服务端版）

为微信视频号 / 抖音 / 小红书 / 快手 / B站 制定多平台投放计划、测算 ROI 与保本线、
做投后复盘归因，并把结论渲染成可直接打印成 PDF 的交付级 HTML。

**测算模型、行业基准、诊断逻辑与数据源都在服务端。** 本地只剩：
收集参数、发请求、把结论讲给用户、把报告写成文件。

---

## 安装

1. 把整个 `channels-ad-roi/` 目录放进技能目录
2. 服务地址已内置默认值 `https://service.lingyishuke.com`，**只需配密钥**（也可以不建 config.json，走环境变量 `LY_API_KEY`）
3. 如需自定义，创建 `config.json`（与 SKILL.md 同级）：

```json
{
  "BASE_URL": "https://service.lingyishuke.com",
  "LY_API_KEY": "<到充值页复制的密钥>"
}
```

- `BASE_URL` **可省略**——脚本已内置生产地址 `https://service.lingyishuke.com`
  （已验证：14 条路由齐、鉴权链路正常、走 HTTPS）；填了则以填的为准，
  旧的 `claw.lingyishuke.com`（含 `/services` 后缀写法）会自动迁移到新地址。

  > ⚠ **注意末尾的 `/services`。** 授权充值页也在 `claw.lingyishuke.com` 上，
  > 但那是网页，不是接口。少写 `/services` 会连到前端站，拿回一整页 HTML
  > 而不是接口响应。这两个地址长得像，是最容易填错的一处。

  换环境（内网联调、私有化部署）以**部署方发放的地址**为准，不要从别的地址推测。
  连 HTTP 地址时客户端每次会提示一次「密钥明文传输」——密钥随 `Authorization`
  头走，HTTP 链路上任何一跳都能看到。想强制只走 HTTPS 设 `LY_REQUIRE_HTTPS=1`。
- `LY_API_KEY` 每个用户自行获取：到 **https://claw.lingyishuke.com/webapps/01claw-auth/index.html?source=SeaWork**
  注册并充值，在「我的密钥」里复制。这是按次计费的付费能力——出报告 80 点、
  采集基准 60 点（只含内容）或 120 点（含达人报价，需给 `--kol-budget`），
  计划/预估/复盘/增量测试不扣点。交付包里这两个值必须为空。

也可以改用环境变量 `LY_BASE_URL` / `LY_API_KEY`。

验证：

```bash
python3 scripts/adroi_client.py doctor
```

不建任务、不扣点。看到 `连通性: ✓ 正常` 就可以用了。

---

## 五分钟跑通

```bash
# 1. 建会话
python3 scripts/adroi_client.py start --project "夏季防晒霜"
# → ADROI_TASK_ID=xxxx

# 2. 写参数（用户给不出的字段直接不写，服务端用行业基准填并标注为假设）
cat > p.json <<'JSON'
{
  "budget": 120000,
  "days": 30,
  "goal": "商品下单",
  "aov": 199,
  "economics": {"gross_margin": 0.62, "return_rate": 0.08},
  "channels": [
    {"name": "视频号信息流", "budget_share": 0.65},
    {"name": "小红书聚光", "budget_share": 0.35}
  ]
}
JSON

# 3. 测算并出报告
python3 scripts/adroi_client.py forecast --task-id xxxx --params p.json --html 预估.html
python3 scripts/adroi_client.py report   --task-id xxxx --out 交付报告.html
```

参数字段与各子命令的完整说明见 `references/api.md`。

---

## 目录

```
channels-ad-roi/
├── SKILL.md                  触发描述 + 工作流编排 + 结论怎么讲
├── README.md                 本文件
├── config.json.example       配置模板（交付包里两个值必须为空）
├── references/
│   ├── api.md                接口与参数说明
│   └── interview.md          可直接照着说的访谈话术
└── scripts/
    └── adroi_client.py       唯一的 HTTP 脚本，纯标准库
```

---

## 扣点

| 动作 | 扣点 |
|---|---|
| 建会话（不采集基准） | 不扣 |
| 基准采集成功 · 只含内容 | **60 点** |
| 基准采集成功 · 含达人报价 | **120 点** |
| 基准采集失败 | **不扣** |
| 预估 / 计划 / 复盘 / 增量测试 | 不单独扣 |
| 出交付报告 | 80 点；同一会话重复出报告**不重复扣** |

**达人报价默认不采**，要它得给 `--kol-budget`（这个数还用来筛掉买不起的和一个人
吃掉整个预算的达人）。达人数据只有小红书蒲公英一个来源，所以 `--platforms` 里
没有 `xiaohongshu` 时也不会采，会在 `warnings` 里说明原因。

**分档按实际采到什么算，不按你勾了什么**：达人部分被跳过、检索失败或数据源配额
用尽时，都只收 60 点。

改参数重跑同一个 `--task-id` 不会重复扣点，放心让用户反复调。

---

## 退出码

| 码 | 含义 | 扣点 |
|---|---|---|
| 0 | 成功 | — |
| 2 | 输入错误（文件缺失 / JSON 非法 / 参数越界） | 不扣 |
| 3 | 缺 key 或鉴权失败 | 不扣 |
| 4 | 发起失败，含点数不足 | 不扣 |
| 5 | 服务端把任务判为失败 | 不扣 |
| 6 | 网络 / 限流 / 服务不可用 | 视情况 |
| 7 | 完成但结果为空 | 已扣 |
| 124 | 轮询超时（可用 `--task-id` 恢复） | 已扣 |

---

## 排障

| 现象 | 原因与处理 |
|---|---|
| `未配置服务地址` | `config.json` 的 `BASE_URL` 为空，向部署方索取 |
| 提示「当前用 HTTP 连接」 | 正常，当前阶段允许。上线对外前换 HTTPS；想强制拦截设 `LY_REQUIRE_HTTPS=1` |
| 退出码 3 | 密钥无效或已失效，到 [授权充值页](https://claw.lingyishuke.com/webapps/01claw-auth/index.html?source=SeaWork) 重新获取 |
| 退出码 4 | 点数不足，到 [授权充值页](https://claw.lingyishuke.com/webapps/01claw-auth/index.html?source=SeaWork) 充值后重跑；参数文件不用重写 |
| 退出码 6 + SSL 报错 | 证书链问题，临时设 `LY_SKIP_SSL_VERIFY=1` 验证，之后请修证书 |
| 基准采集一直不结束 | 用 `status --task-id` 查；超时不扣二次点，任务仍在服务端跑 |

---

## 边界

- 不代替广告平台后台操作，不提供账户代投、代运营、破解或绕过平台风控的方法
- 基准采集抓的是**第三方公开内容的统计数据**，用于做赛道基准与竞品分析；
  **不下载、不转存任何他人视频作品文件**
- 预估为模型测算，不构成收益承诺，实际以投放后真实数据为准
