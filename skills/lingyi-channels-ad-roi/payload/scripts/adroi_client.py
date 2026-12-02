#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
视频号投放 ROI —— 服务端客户端

本技能的测算模型、行业基准、诊断逻辑与数据源全部在服务端；本地只负责
「收集参数 → 发请求 → 把结论讲给用户 → 把报告写成文件」。

设计约定（与其他付费 skill 一致）：
  · 所有 HTTP 集中在这一个脚本里，接口说明见 references/api.md
  · 凭证取技能目录 config.json 的 LY_API_KEY，回退环境变量
  · 鉴权头 `Authorization: <裸 key>`，不带 Bearer
  · stdout 只输出结构化标记与结果，进度一律走 stderr
  · 退出码表驱动，每个码对应一种处理话术（见下方 EXIT_* 常量）

纯 Python 3 标准库，无第三方依赖。

用法：
    python3 adroi_client.py doctor
    python3 adroi_client.py start --project "夏季防晒" [--benchmark --keyword 防晒霜]
    python3 adroi_client.py status --task-id T
    python3 adroi_client.py forecast --task-id T --params p.json [--html 预估.html]
    python3 adroi_client.py plan     --task-id T --params p.json --brief b.json
    python3 adroi_client.py review   --task-id T --data 投放明细.csv --target-roi 2.6
    python3 adroi_client.py experiment design  --task-id T --baseline-gmv 800000 --budget 120000
    python3 adroi_client.py experiment analyze --task-id T --data 实验.csv --spend 120000
    python3 adroi_client.py report   --task-id T --out 交付报告.html
"""

import argparse
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# --------------------------------------------------------------------------
# 退出码（表驱动：每个码对应一种处理话术，见 SKILL.md 第六章）
# --------------------------------------------------------------------------

EXIT_OK = 0                # 成功
EXIT_INPUT = 2             # 输入错误（文件缺失 / JSON 非法 / 参数越界）—— 不扣点
EXIT_AUTH = 3              # 缺 key 或鉴权失败 —— 不扣点
EXIT_DISPATCH = 4          # 发起失败，含点数不足 —— 不扣点
EXIT_TASK_FAILED = 5       # 服务端把任务判为失败 —— 不扣点
EXIT_UNAVAILABLE = 6       # 网络 / 限流 / 服务不可用
EXIT_EMPTY = 7             # 完成但结果为空 —— 已扣点
EXIT_TIMEOUT = 124         # 轮询超时 —— 已扣点，可用 --task-id 恢复

# biz_code 结构：1 SS DDD EEE —— DDD 段是业务大类，按大类翻译退出码，
# 不要逐个业务码硬编码，否则服务端每加一个码客户端就得跟着改一次。
BIZ_CATEGORY_VALIDATION = 1
BIZ_CATEGORY_AUTH = 2
BIZ_CATEGORY_NOT_FOUND = 3
BIZ_CATEGORY_CONFLICT = 4
BIZ_CATEGORY_QUOTA = 5
BIZ_CATEGORY_BUSINESS_RULE = 6
BIZ_CATEGORY_EXTERNAL = 7
BIZ_CATEGORY_CONSISTENCY = 8
BIZ_CATEGORY_SYSTEM = 99

_CATEGORY_EXIT = {
    BIZ_CATEGORY_VALIDATION: EXIT_INPUT,
    BIZ_CATEGORY_AUTH: EXIT_AUTH,
    BIZ_CATEGORY_NOT_FOUND: EXIT_INPUT,
    BIZ_CATEGORY_CONFLICT: EXIT_TASK_FAILED,
    BIZ_CATEGORY_QUOTA: EXIT_DISPATCH,
    # 领域规则拒绝：请求本身没写错，是服务端判定这一步做不了（如样本量不足）
    BIZ_CATEGORY_BUSINESS_RULE: EXIT_TASK_FAILED,
    BIZ_CATEGORY_EXTERNAL: EXIT_UNAVAILABLE,
    BIZ_CATEGORY_CONSISTENCY: EXIT_UNAVAILABLE,
    # 服务端内部错误必须显式列出来：它走的也是 HTTP 400，
    # 落到下面按状态码兜底的话会被报成「输入错误」，让人去改自己没写错的参数
    BIZ_CATEGORY_SYSTEM: EXIT_UNAVAILABLE,
}

# 生产服务地址：新网关挂根域下，接口全形如 https://service.lingyishuke.com/api/v1/influencer-ops/...
# 解析顺序：config.json 的 BASE_URL > 环境变量 LY_BASE_URL > 此默认值
DEFAULT_BASE_URL = "https://service.lingyishuke.com"

API_PREFIX = "/api/v1/influencer-ops"
HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(HERE)
CONFIG_PATH = os.path.join(SKILL_DIR, "config.json")

POLL_INTERVAL = 5
POLL_TIMEOUT = 900          # 基准采集要跑几十次上游请求，给足 15 分钟
HTTP_TIMEOUT = 180

# 授权与充值页。这是**付费**能力，新用户拿到包的第一步是注册并充值，
# 光说「去授权页取密钥」等于没说——用户不知道页面在哪，也不知道要先充值。
# 可被 config.json 的 PORTAL_URL 或环境变量 LY_PORTAL_URL 覆盖。
PORTAL_URL = "https://claw.lingyishuke.com/webapps/01claw-auth/index.html?source=workbuddy"

# 各动作的点数，用于首次引导时说清楚「充多少够用」
POINTS_HINT = (
    ("出一份交付报告", 80),
    ("采集赛道与达人基准", 120),
    ("投放计划 / ROI 预估 / 复盘 / 增量测试", 0),
)


def _portal(cfg=None):
    """取授权充值页地址：config.json > 环境变量 > 内置默认"""
    cfg = cfg or {}
    return (cfg.get("PORTAL_URL") or os.environ.get("LY_PORTAL_URL")
            or PORTAL_URL).strip().rstrip("/")


def _onboarding_text(cfg=None):
    """首次使用引导：告诉用户去哪、先做什么、要花多少"""
    portal = _portal(cfg)
    where = ("到 %s 注册并充值，在「我的密钥」里复制 API Key" % portal) if portal else (
        "向部署方索取授权充值页地址，注册并充值后取得 API Key")
    free = "，".join(n for n, c in POINTS_HINT if c == 0)
    paid = "；".join("%s %d 点" % (n, c) for n, c in POINTS_HINT if c)
    return (
        "还没配置 API Key，按下面三步来：\n"
        "  1. %s\n"
        "  2. 把它填进 %s 的 LY_API_KEY（也可以设环境变量 LY_API_KEY）\n"
        "  3. 再跑一次 doctor 确认\n"
        "\n"
        "这是按次计费的付费能力：%s 不扣点；%s。\n"
        "首次建议充够跑通一轮（报告 + 基准采集约 200 点）。"
        % (where, CONFIG_PATH, free, paid)
    )


class ClientError(Exception):
    """带退出码的失败"""

    def __init__(self, message, code=EXIT_UNAVAILABLE, biz_code=0, explained=False):
        super().__init__(message)
        self.code = code
        # 服务端真回过的业务码（没有就是 0）。退出码是**翻译结果**，会把不同来源
        # 的失败压到同一个值：「任务不存在」和「这个地址上压根没有本服务」都是 2。
        # 探活要分辨这两者，只能看有没有业务码 —— 活着的服务一定带，前端站不带。
        self.biz_code = biz_code
        # 这条消息已经说清根因和下一步，doctor 别再套通用话术盖掉它
        self.explained = explained


# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------

_INSECURE_WARNED = False


def _warn_insecure(base):
    """HTTP 地址只警告一次，免得刷屏把真正的进度盖掉"""
    global _INSECURE_WARNED
    if _INSECURE_WARNED:
        return
    _INSECURE_WARNED = True
    print(
        "⚠️  当前用 HTTP 连接 %s —— 你的 API Key 会在链路上明文传输。\n"
        "    这在内网联调阶段可以接受；对外提供服务前请换成 HTTPS 地址。" % base,
        file=sys.stderr,
    )


def load_config():
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg = json.load(f) or {}
        except (OSError, ValueError) as e:
            raise ClientError("config.json 读取失败：%s" % e, EXIT_INPUT)

    base = (cfg.get("BASE_URL") or os.environ.get("LY_BASE_URL") or DEFAULT_BASE_URL).strip().rstrip("/")
    # 旧网关地址（claw 域）整体迁移到新网关，老 config 不用改也能用
    if "claw.lingyishuke.com" in base:
        base = DEFAULT_BASE_URL
    key = (cfg.get("LY_API_KEY") or os.environ.get("LY_API_KEY") or "").strip()

    if not base:
        raise ClientError(
            "未配置服务地址。请把部署方提供的地址填进 %s 的 BASE_URL。" % CONFIG_PATH,
            EXIT_INPUT,
        )
    # 没写协议头时按 http 补全，避免 urllib 直接抛「unknown url type」
    if not base.startswith(("http://", "https://")):
        base = "http://" + base

    if not base.startswith("https://"):
        # 用户 api_key 走 Authorization 头明文传输，HTTP 链路上任何一跳都能看到它。
        # 当前阶段允许 HTTP（服务器还没配证书），但每次都要把这件事说出来——
        # 静默放行的话，等到有了 HTTPS 也不会有人想起来去换。
        if os.environ.get("LY_REQUIRE_HTTPS") == "1":
            raise ClientError(
                "已开启强制 HTTPS（LY_REQUIRE_HTTPS=1），但服务地址是 %s。" % base,
                EXIT_INPUT,
            )
        _warn_insecure(base)

    if not key:
        raise ClientError(_onboarding_text(cfg), EXIT_AUTH)
    return base, key


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

def _ssl_context():
    if os.environ.get("LY_SKIP_SSL_VERIFY") == "1":
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def request(method, path, payload=None, quiet=False):
    """调一次服务端；返回 data 段。失败抛 ClientError。"""
    base, key = load_config()
    url = base + API_PREFIX + path
    body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers={
            "Authorization": key,               # 裸 key，不带 Bearer
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    if not quiet:
        print("→ %s %s" % (method, path), file=sys.stderr)

    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT, context=_ssl_context()) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        return _parse_or_fail(raw, e.code)
    except urllib.error.URLError as e:
        raise ClientError("服务不可达：%s" % (getattr(e, "reason", e),), EXIT_UNAVAILABLE)
    except OSError as e:
        raise ClientError("网络错误：%s" % e, EXIT_UNAVAILABLE)

    return _parse_or_fail(raw, 200)


def _parse_or_fail(raw, http_status):
    try:
        env = json.loads(raw)
    except ValueError:
        # 拿到 HTML 几乎只有一个原因：BASE_URL 指到了网站而不是接口。
        # 本能力最容易犯的就是把生产地址末尾的 /services 漏掉 ——
        # 授权充值页和接口在同一个域名下，少一段就连到前端站。
        # 把 200 个字符的 <!DOCTYPE html> 甩给用户等于没说。
        head = raw.lstrip()[:60].lower()
        if head.startswith("<!doctype html") or head.startswith("<html"):
            raise ClientError(
                "这个地址返回的是网页不是接口，BASE_URL 填得不对。\n"
                "  常见原因：生产地址末尾少写了 /services —— 授权充值页和接口\n"
                "  在同一个域名下，只差这一段。正确形如 https://<域名>/services\n"
                "  拿不准就找部署方要，别从授权页地址推测。",
                EXIT_INPUT, explained=True)
        raise ClientError("服务端返回不是 JSON（HTTP %s）：%s" % (http_status, raw[:200]),
                          EXIT_UNAVAILABLE)

    code = int(env.get("code") or http_status)
    if code == 200:
        return env.get("data") or {}

    # 这套框架的约定：业务异常统一走 HTTP 400，语义由 biz_code 承载
    biz = int(env.get("biz_code") or 0)
    message = env.get("message") or "服务端返回失败（code=%s）" % code

    # 参数校验失败时，服务端在 detail[] 里逐字段说清了哪儿不对
    # （FastAPI/Pydantic 的标准结构：loc 路径 + msg 原因）。
    # 只报一句「Request validation failed」等于把这些全扔了 ——
    # 用户和技能都不知道该改哪个字段，只能挨个试。
    detail = env.get("detail")
    if isinstance(detail, list) and detail:
        lines = []
        for item in detail[:8]:
            if not isinstance(item, dict):
                continue
            # loc 形如 ["body","params","economics"]，去掉 body 前缀更好读
            loc = [str(x) for x in (item.get("loc") or []) if str(x) != "body"]
            why = item.get("msg") or item.get("type") or ""
            if loc:
                lines.append("  · %s：%s" % (".".join(loc), why))
            elif why:
                lines.append("  · %s" % why)
        if lines:
            message = "%s\n%s" % (message, "\n".join(lines))
            if len(detail) > 8:
                message += "\n  · …另有 %d 处" % (len(detail) - 8)

    exit_code = exit_code_of(biz, code)
    # 点数不足是**用户自己能解决**的问题，但只报「发起失败」等于把人卡在半路。
    # 直接把充值入口给出来——这条错误的唯一正确动作就是去充值。
    if exit_code == EXIT_DISPATCH and _portal():
        message = "%s\n去这里充值后重试：%s" % (message, _portal())
    raise ClientError(message, exit_code, biz)


def exit_code_of(biz_code, http_code=400):
    """biz_code → 退出码，按业务大类翻译

    拿不到可用 biz_code 时（网关改写了响应、或服务端的 biz_code 映射器没注册）
    退回按 HTTP 状态判断。这条兜底不能省：4xx 说明服务端**收到了并且拒绝了**这次请求，
    把它报成「服务不可用」会让人去查网络，而真正的问题是参数写错了。
    """
    if biz_code and biz_code > 10_000_000:
        category = (biz_code // 1000) % 1000
        if category in _CATEGORY_EXIT:
            return _CATEGORY_EXIT[category]
    if http_code in (401, 403):
        return EXIT_AUTH
    if http_code in (400, 404, 405, 409, 422):
        return EXIT_INPUT
    if http_code == 402:
        return EXIT_DISPATCH
    if http_code and 500 <= http_code < 600:
        return EXIT_UNAVAILABLE
    return EXIT_UNAVAILABLE


# --------------------------------------------------------------------------
# 输出helpers
# --------------------------------------------------------------------------

RESULT_BEGIN = "---ADROI-RESULT-BEGIN---"
RESULT_END = "---ADROI-RESULT-END---"


def emit(data, task_id=None, points=None, report_file=None):
    """结构化结果用分隔符包裹，标记单独成行，便于上层稳定截取"""
    if task_id:
        print("ADROI_TASK_ID=%s" % task_id)
    if points is not None:
        print("ADROI_POINTS_USED=%s" % points)
    if report_file:
        print("ADROI_REPORT_FILE=%s" % os.path.abspath(report_file))
    print(RESULT_BEGIN)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    print(RESULT_END)


def read_json_file(path, label):
    if not path:
        return None
    if not os.path.exists(path):
        raise ClientError("找不到%s：%s" % (label, path), EXIT_INPUT)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except ValueError as e:
        raise ClientError("%s 不是合法 JSON：%s" % (label, e), EXIT_INPUT)
    except OSError as e:
        raise ClientError("%s 读取失败：%s" % (label, e), EXIT_INPUT)


def read_text_file(path, label):
    if not os.path.exists(path):
        raise ClientError("找不到%s：%s" % (label, path), EXIT_INPUT)
    try:
        with open(path, encoding="utf-8-sig") as f:
            return f.read()
    except OSError as e:
        raise ClientError("%s 读取失败：%s" % (label, e), EXIT_INPUT)


def write_html(path, html):
    if not html:
        return None
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)
    except OSError as e:
        raise ClientError("报告写入失败：%s" % e, EXIT_INPUT)
    print("报告已写入：%s" % os.path.abspath(path), file=sys.stderr)
    return path


def quote_task(task_id):
    """任务 ID 进 URL 必须转义：用户粘进中文会抛 UnicodeEncodeError，
    把一次普通输入错误变成崩栈。"""
    if not task_id or not task_id.strip():
        raise ClientError("缺少 --task-id", EXIT_INPUT)
    return urllib.parse.quote(task_id.strip(), safe="")


# --------------------------------------------------------------------------
# 子命令
# --------------------------------------------------------------------------

def cmd_doctor(args):
    """检查配置与连通性；不建任务、不扣点"""
    try:
        base, key = load_config()
    except ClientError as e:
        print("配置    : ✗ %s" % e, file=sys.stderr)
        return e.code
    masked = key[:4] + "*" * max(0, len(key) - 8) + key[-4:] if len(key) > 8 else "****"
    print("服务地址: %s" % base, file=sys.stderr)
    print("API Key : %s" % masked, file=sys.stderr)
    print("连通性测试中…", file=sys.stderr)
    try:
        # 用一个必然不存在的任务 ID 探活：能返回业务错误就说明路由与鉴权都通了
        request("GET", "/adplan-tasks/%s" % quote_task("__probe__"), quiet=True)
    except ClientError as e:
        # **必须连业务码一起认**：光看退出码分不出这两种情况 ——
        #   · 服务活着、探针任务不存在 → 业务异常，退出码 2
        #   · 地址填错／服务没部署     → 框架 404 或一整页 HTML，退出码也是 2
        # 只认退出码的话，地址填错时 doctor 会说「✓ 正常」，
        # 而这比报错更糟：用户会拿着一个连不通的配置往下走。
        if e.code in (EXIT_INPUT, EXIT_TASK_FAILED) and e.biz_code:
            print("连通性  : ✓ 正常（鉴权通过，路由已注册）", file=sys.stderr)
            return EXIT_OK
        if getattr(e, "explained", False):
            print("连通性  : ✗ %s" % e, file=sys.stderr)
            return e.code
        if e.code in (EXIT_INPUT, EXIT_TASK_FAILED) and not e.biz_code:
            print("连通性  : ✗ 地址通，但这上面没有本技能的接口（没有业务码）。\n"
                  "          多半是 BASE_URL 填错，或服务没部署／加载失败。",
                  file=sys.stderr)
            return EXIT_UNAVAILABLE
        print("连通性  : ✗ %s" % e, file=sys.stderr)
        return e.code
    print("连通性  : ✓ 正常", file=sys.stderr)
    return EXIT_OK


def cmd_start(args):
    """建会话。选了基准就异步采集，需要轮询；没选就立刻可用。"""
    payload = {
        "project": args.project,
        "use_benchmark": bool(args.benchmark),
        "benchmark_keyword": args.keyword or "",
        "benchmark_platforms": [p.strip() for p in (args.platforms or "").split(",") if p.strip()],
        "kol_keyword": args.kol_keyword or "",
        "kol_budget": args.kol_budget or 0.0,
    }
    if args.pages:
        payload["benchmark_pages"] = args.pages

    data = request("POST", "/adplan-tasks", payload)
    task_id = data.get("task_id", "")

    if args.benchmark and args.wait:
        data = _poll(task_id, args.timeout)

    emit(data, task_id=task_id, points=data.get("points_charged"))
    return EXIT_OK


def cmd_status(args):
    data = request("GET", "/adplan-tasks/%s" % quote_task(args.task_id))
    emit(data, task_id=data.get("task_id"), points=data.get("points_charged"))
    return EXIT_OK


def _poll(task_id, timeout):
    """轮询到基准采集结束

    超时不代表任务失败：结果仍在服务端跑，用 `status --task-id` 随时接着看，
    也不会重复扣点。
    """
    deadline = time.time() + (timeout or POLL_TIMEOUT)
    while True:
        data = request("GET", "/adplan-tasks/%s" % quote_task(task_id), quiet=True)
        status = data.get("status", "")
        if status == "failed":
            raise ClientError(
                data.get("error_message") or "基准采集失败", EXIT_TASK_FAILED
            )
        if status in ("ready", "reported"):
            return data
        if time.time() > deadline:
            raise ClientError(
                "轮询超时（任务仍在服务端运行）。稍后用 `status --task-id %s` 继续查看，"
                "不会重复扣点。" % task_id,
                EXIT_TIMEOUT,
            )
        print("  基准采集中…（%s）" % status, file=sys.stderr)
        time.sleep(POLL_INTERVAL)


def cmd_forecast(args):
    params = read_json_file(args.params, "参数文件")
    if not params:
        raise ClientError("forecast 需要 --params 参数文件", EXIT_INPUT)
    payload = {"params": params, "include_html": bool(args.html)}
    data = request("POST", "/adplan-tasks/%s/forecasts" % quote_task(args.task_id), payload)
    html = data.pop("html", None)
    report = write_html(args.html, html) if args.html else None
    emit(data, task_id=args.task_id, report_file=report)
    return EXIT_OK


def cmd_plan(args):
    params = read_json_file(args.params, "参数文件")
    if not params:
        raise ClientError("plan 需要 --params 参数文件", EXIT_INPUT)
    payload = {
        "params": params,
        "brief": read_json_file(args.brief, "计划书语境文件") or {},
        "include_html": bool(args.html),
    }
    data = request("POST", "/adplan-tasks/%s/launch-plans" % quote_task(args.task_id), payload)
    html = data.pop("html", None)
    report = write_html(args.html, html) if args.html else None
    emit(data, task_id=args.task_id, report_file=report)
    return EXIT_OK


def cmd_review(args):
    payload = {
        "data_text": read_text_file(args.data, "投放明细"),
        "project": args.project,
        "include_html": bool(args.html),
    }
    if args.target_roi:
        payload["target_roi"] = args.target_roi
    if args.aov:
        payload["aov"] = args.aov
    if args.margin:
        payload["net_margin"] = args.margin
    targets = read_json_file(args.targets, "分项目标文件")
    if targets:
        payload["target_metrics"] = targets

    data = request("POST", "/adplan-tasks/%s/reviews" % quote_task(args.task_id), payload)
    if data.get("row_count", 0) <= 0:
        emit(data, task_id=args.task_id)
        return EXIT_EMPTY
    html = data.pop("html", None)
    report = write_html(args.html, html) if args.html else None
    emit(data, task_id=args.task_id, report_file=report)
    return EXIT_OK


def cmd_experiment(args):
    payload = {"include_html": bool(args.html)}
    if args.mode == "design":
        payload["design"] = {
            "kind": args.kind,
            "baseline_gmv": args.baseline_gmv,
            "budget": args.budget,
            "cv": args.cv,
            "mde": args.mde,
            "alpha": args.alpha,
            "power": args.power,
            "regions": args.regions,
        }
    else:
        payload["analyze"] = {
            "data_text": read_text_file(args.data, "实验数据"),
            "spend": args.spend,
        }
        if args.pre_days:
            payload["analyze"]["pre_days"] = args.pre_days
        if args.platform_roi:
            payload["analyze"]["platform_roi"] = args.platform_roi

    data = request("POST", "/adplan-tasks/%s/experiments" % quote_task(args.task_id), payload)
    html = data.pop("design_html", None) or data.pop("analysis_html", None)
    data.pop("design_html", None)
    data.pop("analysis_html", None)
    report = write_html(args.html, html) if args.html else None
    emit(data, task_id=args.task_id, report_file=report)
    return EXIT_OK


def cmd_report(args):
    payload = {
        "include": [s.strip() for s in (args.include or "").split(",") if s.strip()],
        "title": args.title or "",
        "subtitle": args.subtitle or "",
        "upload": not args.no_upload,
        "include_html": True,          # 主交付路径是本地文件，OSS 那份只是归档副本
    }
    data = request("POST", "/adplan-tasks/%s/reports" % quote_task(args.task_id), payload)
    html = data.pop("html", None)
    if not html:
        emit(data, task_id=args.task_id, points=data.get("points_charged"))
        return EXIT_EMPTY
    report = write_html(args.out, html)
    emit(data, task_id=args.task_id, points=data.get("points_charged"), report_file=report)
    return EXIT_OK


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser():
    ap = argparse.ArgumentParser(description="视频号投放 ROI 客户端")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("doctor", help="检查配置与连通性")

    p = sub.add_parser("start", help="建会话")
    p.add_argument("--project", default="视频号投放", help="项目名，用于报告封面")
    p.add_argument("--benchmark", action="store_true", help="同时采集赛道与达人基准（会扣点）")
    p.add_argument("--keyword", help="赛道关键词，选基准时必填")
    p.add_argument("--platforms", help="采集平台，逗号分隔")
    p.add_argument("--pages", type=int, help="每平台翻页数")
    p.add_argument("--kol-keyword", help="达人搜索词，留空复用赛道关键词")
    p.add_argument("--kol-budget", type=float,
                   help="达人投放预算（元）。也是达人采集的开关：不给只采内容基准"
                        "（60 点），给了才采达人报价（120 点）")
    p.add_argument("--wait", action="store_true", help="等基准采集完成再返回")
    p.add_argument("--timeout", type=int, help="轮询超时秒数")

    p = sub.add_parser("status", help="查询任务状态")
    p.add_argument("--task-id", required=True)

    p = sub.add_parser("forecast", help="ROI 预估")
    p.add_argument("--task-id", required=True)
    p.add_argument("--params", required=True, help="参数 JSON 文件")
    p.add_argument("--html", help="把渲染好的 HTML 写到该路径")

    p = sub.add_parser("plan", help="投放计划书")
    p.add_argument("--task-id", required=True)
    p.add_argument("--params", required=True, help="参数 JSON 文件（与预估同一份）")
    p.add_argument("--brief", help="计划书语境 JSON 文件")
    p.add_argument("--html", help="把渲染好的 HTML 写到该路径")

    p = sub.add_parser("review", help="投后复盘")
    p.add_argument("--task-id", required=True)
    p.add_argument("--data", required=True, help="投放明细 CSV / TSV")
    p.add_argument("--project", default="投放复盘")
    p.add_argument("--target-roi", type=float)
    p.add_argument("--aov", type=float)
    p.add_argument("--margin", type=float, help="净毛利率，如 0.44")
    p.add_argument("--targets", help="分项目标 JSON 文件")
    p.add_argument("--html", help="把渲染好的 HTML 写到该路径")

    p = sub.add_parser("experiment", help="增量测试")
    p.add_argument("mode", choices=["design", "analyze"])
    p.add_argument("--task-id", required=True)
    p.add_argument("--kind", default="geo", choices=["geo", "onoff", "holdout"])
    p.add_argument("--baseline-gmv", type=float)
    p.add_argument("--budget", type=float)
    p.add_argument("--cv", type=float, default=0.25)
    p.add_argument("--mde", type=float, default=0.08)
    p.add_argument("--alpha", type=float, default=0.05)
    p.add_argument("--power", type=float, default=0.80)
    p.add_argument("--regions", type=int, default=20)
    p.add_argument("--data", help="实验数据 CSV（analyze 用）")
    p.add_argument("--spend", type=float, help="实验组花费（analyze 用）")
    p.add_argument("--pre-days", type=int)
    p.add_argument("--platform-roi", type=float)
    p.add_argument("--html", help="把渲染好的 HTML 写到该路径")

    p = sub.add_parser("report", help="生成交付报告")
    p.add_argument("--task-id", required=True)
    p.add_argument("--out", required=True, help="HTML 输出路径")
    p.add_argument("--include", help="只出这几节，逗号分隔：plan,forecast,review,"
                                     "experiment_design,experiment_analysis")
    p.add_argument("--title")
    p.add_argument("--subtitle")
    p.add_argument("--no-upload", action="store_true", help="不上传对象存储归档")
    return ap


HANDLERS = {
    "doctor": cmd_doctor,
    "start": cmd_start,
    "status": cmd_status,
    "forecast": cmd_forecast,
    "plan": cmd_plan,
    "review": cmd_review,
    "experiment": cmd_experiment,
    "report": cmd_report,
}


def main():
    ap = build_parser()
    args = ap.parse_args()
    handler = HANDLERS.get(args.cmd)
    if handler is None:
        ap.print_help()
        return EXIT_OK

    # experiment 的两种模式必填项不同，argparse 表达不了，在这儿补一道
    if args.cmd == "experiment":
        if args.mode == "design" and (args.baseline_gmv is None or args.budget is None):
            print("design 需要 --baseline-gmv 与 --budget", file=sys.stderr)
            return EXIT_INPUT
        if args.mode == "analyze" and (not args.data or args.spend is None):
            print("analyze 需要 --data 与 --spend", file=sys.stderr)
            return EXIT_INPUT

    try:
        return handler(args)
    except ClientError as e:
        print("失败：%s" % e, file=sys.stderr)
        return e.code
    except KeyboardInterrupt:
        print("已取消", file=sys.stderr)
        return EXIT_UNAVAILABLE


if __name__ == "__main__":
    sys.exit(main())
