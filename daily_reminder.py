# -*- coding: utf-8 -*-
"""每日早报/晚报推送：北京时间每天早7点与晚8点，一条消息包含
  0) 春节倒计时（置顶，自动滚到下一个春节）
  1) 纳指 + 标普500 + 道指 涨跌（新浪财经，免费无 Key）
  2) 开封天气（Open-Meteo，免费无 Key）
结果经 PushPlus 推送到微信。

环境变量：
  PUSHPLUS_TOKEN  推送加 token（必填）
  CITY            城市名（默认 开封）
  CUSTOM_REMINDERS 自定义待办，用 | 分隔（可选，默认关闭）

设计：每条提醒是一个函数，返回 (小节标题, HTML正文, 一句话摘要)。
      在 REMINDERS 列表里增删即可开关，无需改推送逻辑。
"""
import os
import re
import time
import json
import html as html_mod
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

# 强制实时抓取：所有行情/天气/基金/额度请求都带 no-cache 头，
# 避免云端共享出口的 CDN / 代理返回旧缓存。脚本本身不做任何数据缓存，
# 每次运行都向数据源重新请求（GitHub Actions 每次也是全新容器）。
NO_CACHE = {"Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache", "Expires": "0"}

CITY = os.environ.get("CITY", "开封").strip() or "开封"
TOKEN = os.environ.get("PUSHPLUS_TOKEN", "").strip()
TOPIC = os.environ.get("PUSHPLUS_TOPIC", "").strip()   # 群组编码；留空=一对一推送给自己
CUSTOM = os.environ.get("CUSTOM_REMINDERS", "").strip()

if not TOKEN:
    raise SystemExit("请设置环境变量 PUSHPLUS_TOKEN")


def get_json(url, retries=3):
    """带重试的 GET：云端共享 IP 偶发被限流/超时，重试 3 次。"""
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=dict(NO_CACHE))
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            last = e
            if i < retries - 1:
                time.sleep(2 + i * 2)
    raise last


def get_sina(codes):
    """一次请求抓多个新浪代码，返回 {code: 字段列表}。"""
    url = "https://hq.sinajs.cn/list=" + ",".join(codes)
    req = urllib.request.Request(url, headers=dict(NO_CACHE, **{
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://finance.sina.com.cn",
    }))
    with urllib.request.urlopen(req, timeout=20) as r:
        text = r.read().decode("gbk", errors="replace")
    out = {}
    for line in text.strip().split("\n"):
        m = re.search(r'var hq_str_(\S+?)="([^"]*)"', line.strip())
        if m and m.group(2):
            out[m.group(1)] = m.group(2).split(",")
    return out


# ---------- 公共：城市坐标（天气需要） ----------
# 常用城市写死坐标，避免每次运行都调地理编码接口（海外服务器上易被限流）
CITY_COORDS = {
    "开封": (34.7971, 114.3074),
    "北京": (39.9042, 116.4074),
    "郑州": (34.7466, 113.6254),
    "上海": (31.2304, 121.4737),
    "广州": (23.1291, 113.2644),
    "深圳": (22.5431, 114.0579),
    "杭州": (30.2741, 120.1551),
    "成都": (30.5728, 104.0668),
}
LAT = LON = None
if CITY in CITY_COORDS:
    LAT, LON = CITY_COORDS[CITY]
elif CITY:
    geo_url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(
        {"name": CITY, "count": 1, "language": "zh", "format": "json"}
    )
    geo = get_json(geo_url)
    if geo.get("results"):
        loc = geo["results"][0]
        LAT, LON = loc["latitude"], loc["longitude"]

# 天气城市列表：主城市（开封）+ 唐河（河南南阳）。主城市排第一。
# 唐河坐标取县城约 32.747°N, 112.979°E，写死以避免海外服务器地理编码被限流。
WEATHER_CITIES_RAW = [(CITY, LAT, LON), ("唐河", 32.747, 112.979)]
WEATHER_CITIES = []
_seen_weather = set()
for _n, _la, _lo in WEATHER_CITIES_RAW:
    if _n and _la is not None and _n not in _seen_weather:
        _seen_weather.add(_n)
        WEATHER_CITIES.append((_n, _la, _lo))


# ---------- 提醒 1：三大美股指数（一次请求全抓） ----------
def reminder_us_indices():
    data = get_sina(["gb_ixic", "gb_inx", "gb_dji"])
    targets = [("gb_ixic", "纳斯达克综合指数", "IXIC"),
               ("gb_inx", "标普500指数", "INX"),
               ("gb_dji", "道琼斯工业指数", "DJI")]
    rows, briefs = [], []
    for code, label, short in targets:
        p = data.get(code)
        if not p or len(p) < 5:
            continue
        price, pct, change = float(p[1]), float(p[2]), float(p[4])
        color = "#e0322d" if pct >= 0 else "#2da44e"   # 中国惯例：红涨绿跌
        arrow = "▲" if pct >= 0 else "▼"               # 涨跌箭头图标
        rows.append("<p>" + label + "（" + short + "）：<span style=\"color:" + color
                    + "\">" + ("%.2f" % price) + "　" + arrow + " " + ("%+.2f" % change)
                    + "（%+.2f%%）" % pct + "</span></p>")
        icon = "📈" if pct >= 0 else "📉"
        briefs.append(icon + short + " " + ("%+.2f%%" % pct))
    if not rows:
        return None
    ts = data.get("gb_ixic", ["", "", "", "-"])[3]
    body = "".join(rows) + "<p>数据时间：" + ts + "（美东）</p>"
    return "美股指数", body, " / ".join(briefs)


# ---------- 提醒 2：天气（气象台播报格式 + 穿衣建议） ----------
WMO_DESC = {
    0: "晴", 1: "晴间多云", 2: "多云", 3: "阴",
    45: "雾", 48: "雾凇", 51: "毛毛雨", 53: "毛毛雨", 55: "强毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 71: "小雪", 73: "中雪", 75: "大雪",
    80: "阵雨", 81: "中阵雨", 82: "大阵雨", 95: "雷阵雨",
    96: "雷阵雨伴冰雹", 99: "强雷阵雨伴冰雹",
}


def wx_desc(code):
    return WMO_DESC.get(code, "晴")


def wx_icon(code):
    """天气代码 -> emoji 图标。"""
    if code in (0, 1):
        return "☀️"
    if code == 2:
        return "⛅"
    if code == 3:
        return "☁️"
    if code in (45, 48):
        return "🌫️"
    if code in (51, 53, 55, 80, 81, 82):
        return "🌦️"
    if code in (61, 63, 65):
        return "🌧️"
    if code in (71, 73, 75):
        return "❄️"
    if code in (95, 96, 99):
        return "⛈️"
    return "🌤️"


def wx_dir(deg):
    """风向度数 -> 中文方位（8 方位）。"""
    names = ["北", "东北", "东", "东南", "南", "西南", "西", "西北"]
    return names[int((deg + 22.5) % 360 // 45)]


def wx_level(speed_kmh):
    """风速(km/h) -> 蒲福风级。"""
    for lvl, upper in enumerate([1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118]):
        if speed_kmh < upper:
            return lvl
    return 12


def wx_clothing(low):
    """按最低气温给穿衣建议。"""
    if low < 0:
        return "严寒，建议羽绒服、厚毛衣、保暖裤，注意防寒防冻"
    if low < 5:
        return "寒冷，建议厚外套或羽绒服、毛衣"
    if low < 10:
        return "较冷，建议外套加毛衣或卫衣"
    if low < 15:
        return "微凉，建议薄外套或长袖"
    if low < 20:
        return "舒适，建议长袖或薄衫"
    if low < 25:
        return "温暖，建议短袖或薄长袖"
    return "炎热，建议短袖、透气衣物，注意防晒补水"


def wx_period(hourly, date, start_h, end_h):
    """取某日指定时段的天气代码众数、最大风速及其风向。"""
    from collections import Counter
    codes, speeds, dirs = [], [], []
    for t, c, s, wd in zip(hourly["time"], hourly["weather_code"],
                           hourly["wind_speed_10m"], hourly["wind_direction_10m"]):
        if t.startswith(date):
            hh = int(t[11:13])
            if start_h <= hh <= end_h:
                codes.append(c)
                speeds.append(s)
                dirs.append(wd)
    code = Counter(codes).most_common(1)[0][0] if codes else None
    if speeds:
        i = speeds.index(max(speeds))
        return code, speeds[i], dirs[i]
    return code, 0, 0


def wx_wind_text(speed, deg):
    lvl = wx_level(speed)
    if lvl <= 0:
        return "微风"
    if lvl == 1:
        return wx_dir(deg) + "风 1级"
    return wx_dir(deg) + "风 " + str(lvl - 1) + "～" + str(lvl) + "级"


def _weather_cells_for_city(name, lat, lon):
    """抓单城市天气，返回 (城市名, 今天描述, 明天描述, 后天描述, 今日温度, 穿衣建议, 摘要)。"""
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode({
        "latitude": lat, "longitude": lon,
        "daily": "weather_code,temperature_2m_max,temperature_2m_min",
        "hourly": "weather_code,wind_speed_10m,wind_direction_10m",
        "timezone": "Asia/Shanghai", "forecast_days": 3,
    })
    data = get_json(url)
    d, h = data["daily"], data["hourly"]
    dates = d["time"]

    low0, high0 = d["temperature_2m_min"][0], d["temperature_2m_max"][0]

    # 今天：白天到夜里（可能转天）
    dc, _, _ = wx_period(h, dates[0], 8, 18)
    nc, _, _ = wx_period(h, dates[0], 19, 23)
    if nc is None and len(dates) > 1:
        nc, _, _ = wx_period(h, dates[1], 0, 6)
    day_desc = wx_desc(dc) if dc is not None else wx_desc(d["weather_code"][0])
    icon = wx_icon(dc) if dc is not None else wx_icon(d["weather_code"][0])
    if nc is not None and wx_desc(nc) != day_desc:
        day_desc += "转" + wx_desc(nc)
        icon += wx_icon(nc)
    today_text = icon + " " + day_desc

    # 明天、后天
    future = []
    for i in (1, 2):
        code = d["weather_code"][i]
        future.append(wx_icon(code) + " " + wx_desc(code))

    brief = (name + " " + wx_icon(d["weather_code"][0]) + wx_desc(d["weather_code"][0])
             + " %d~%d℃" % (low0, high0))
    return (name, today_text, future[0], future[1],
            "%d~%d℃" % (low0, high0), wx_clothing(low0), brief)


def reminder_weather():
    if not WEATHER_CITIES:
        return None
    now = datetime.now(timezone(timedelta(hours=8)))
    pub = "%d月%d日%d时" % (now.month, now.day, now.hour)

    rows, briefs, clothes = [], [], []
    for name, lat, lon in WEATHER_CITIES:
        try:
            r = _weather_cells_for_city(name, lat, lon)
        except Exception as e:
            r = (name, "获取失败", "-", "-", "-", "-", name + " 获取失败：" + str(e))
        rows.append(r)
        briefs.append(r[6])
        if r[5] and r[5] != "-":
            clothes.append(name + "：" + r[5])

    th = "<th style=\"border:1px solid #ddd;padding:4px 6px;text-align:center;\">%s</th>"
    td = "<td style=\"border:1px solid #ddd;padding:4px 6px;text-align:center;\">%s</td>"
    head = "<tr>" + "".join(th % t for t in ["城市", "今天", "明天", "后天", "今日温度"]) + "</tr>"
    trs = []
    for name, today_text, t1, t2, temp, _clothing, _brief in rows:
        cells = [name, today_text, t1, t2, temp]
        trs.append("<tr>" + "".join(td % c for c in cells) + "</tr>")
    table = ("<table style=\"border-collapse:collapse;width:100%;font-size:13px;\">"
             "<thead>" + head + "</thead><tbody>" + "".join(trs) + "</tbody></table>")

    body = "🌤️ 【气象台】" + pub + "发布<br/>" + table
    if clothes:
        body += "<br/>👕 穿衣：" + "；".join(clothes) + "。"
    return "📍 开封·唐河天气", body, " / ".join(briefs)


# ---------- 提醒：可打新债（未来一周，东方财富可转债发行数据） ----------
NEW_BOND_API = "https://datacenter-web.eastmoney.com/api/data/v1/get"
BOND_LOOKAHEAD_DAYS = 7   # 查询今天起未来 N 天内进入网上申购窗口的可转债


def _fetch_week_new_bonds():
    """按北京时间查询今天起未来一周内进入网上申购窗口的可转债。"""
    now = datetime.now(timezone(timedelta(hours=8))).date()
    today, end = now, now + timedelta(days=BOND_LOOKAHEAD_DAYS)
    params = {
        "reportName": "RPT_BOND_CB_LIST",
        "columns": "ALL",
        "filter": "(PUBLIC_START_DATE>='" + today.strftime("%Y-%m-%d") + "')"
                  "(PUBLIC_START_DATE<='" + end.strftime("%Y-%m-%d") + "')",
        "sortColumns": "PUBLIC_START_DATE,SECURITY_CODE",
        "sortTypes": "1,1",
        "pageNumber": "1",
        "pageSize": "100",
        "source": "WEB",
        "client": "WEB",
    }
    url = NEW_BOND_API + "?" + urllib.parse.urlencode(params)
    last = None
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers=dict(NO_CACHE, **{
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Referer": "https://data.eastmoney.com/kzz/default.html",
            }))
            with urllib.request.urlopen(req, timeout=30) as r:
                payload = json.loads(r.read().decode("utf-8"))
            if payload.get("success"):
                return today, (payload.get("result") or {}).get("data") or []
            # 东方财富用 code=9201 / “返回数据为空” 表示区间内无符合记录，属正常情况，按“无”处理
            if payload.get("code") == 9201 or "返回数据为空" in str(payload.get("message") or ""):
                return today, []
            last = RuntimeError(payload.get("message") or "可转债数据接口返回异常")
        except Exception as e:
            last = e
        if i < 2:
            time.sleep(2 + i * 2)
    raise last


def _bond_pub_date(r):
    """从记录里取申购日期部分的日期对象；解析失败返回 None。"""
    s = str(r.get("PUBLIC_START_DATE") or "")
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()
    except ValueError:
        return None


def reminder_new_bonds():
    """未来一周可打新债：当天申购=红色（需立即行动），未来申购=绿色。"""
    try:
        today, rows = _fetch_week_new_bonds()
    except Exception:
        body = ("<p><b>获取失败</b>，请以交易所发行公告为准。</p>"
                "<span style=\"color:#999;font-size:11px;\">数据来源：东方财富可转债发行数据</span>")
        return "💸 可打新债", body, "可打新债：获取失败"

    now_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    source = ("<br/><span style=\"color:#999;font-size:11px;\">来源：东方财富可转债发行数据；"
              "查询范围：今天起未来 " + str(BOND_LOOKAHEAD_DAYS) + " 天；"
              "查询时间：" + now_str + "（北京时间）</span>")

    # 按申购日期分组
    groups = {}
    for r in rows:
        pd = _bond_pub_date(r)
        if pd is None:
            continue
        groups.setdefault(pd, []).append(r)
    if not groups:
        return "💸 可打新债", "<p><b>无</b></p>" + source, "可打新债：无"

    week = "一二三四五六日"
    blocks = []
    today_cnt = 0
    for pd in sorted(groups):
        is_today = (pd == today)
        days_away = (pd - today).days
        if is_today:
            day_label = "今日申购"
            color = "#d32f2f"       # 当天：红色，醒目提醒立即行动
            today_cnt += len(groups[pd])
        else:
            day_label = "%d月%d日（周%s）· %d天后" % (pd.month, pd.day, week[pd.weekday()], days_away)
            color = "#2e8b57"       # 未来：绿色
        lines = []
        for r in groups[pd]:
            name = html_mod.escape(str(r.get("SECURITY_NAME_ABBR") or "—"))
            bond_code = html_mod.escape(str(r.get("SECURITY_CODE") or "—"))
            lines.append("<b>" + name + "</b>（" + bond_code + "）")
        blocks.append(
            "<p style=\"margin:8px 0 4px;color:" + color + ";font-weight:600;\">▍" + day_label + "</p>"
            + "<ul style=\"margin:0 0 6px 18px;padding:0;\">"
            + "".join("<li>" + x + "</li>" for x in lines) + "</ul>"
        )

    total = sum(len(v) for v in groups.values())
    head = "<p>未来 " + str(BOND_LOOKAHEAD_DAYS) + " 天共 <b>" + str(total) + "</b> 只"
    if today_cnt:
        head += "，其中 <b style=\"color:#d32f2f;\">今日 " + str(today_cnt) + " 只</b>"
    head += "：</p>"
    body = head + "".join(blocks) + source
    brief = "可打新债 未来一周 " + str(total) + " 只"
    if today_cnt:
        brief += "（今日 " + str(today_cnt) + " 只）"
    return "💸 可打新债", body, brief


# ---------- 可选扩展 AQI（默认关闭，加入 REMINDERS 即启用） ----------
def reminder_aqi():
    if LAT is None:
        return None
    url = "https://air-quality-api.open-meteo.com/v1/air-quality?" + urllib.parse.urlencode({
        "latitude": LAT, "longitude": LON,
        "current": "us_aqi,pm2_5", "timezone": "Asia/Shanghai",
    })
    cur = get_json(url)["current"]
    aqi, pm25 = cur.get("us_aqi"), cur.get("pm2_5")
    if aqi is None:
        return None
    level = "优" if aqi <= 50 else "良" if aqi <= 100 else "轻度污染" if aqi <= 150 else "污染较重"
    body = "<p>US AQI：" + str(aqi) + "（" + level + "）</p><p>PM2.5：" + str(pm25) + " μg/m³</p>"
    return "空气质量 · " + CITY, body, "AQI " + str(aqi) + " " + level


# ---------- 可选扩展：自定义待办（默认关闭） ----------
def reminder_custom():
    if not CUSTOM:
        return None
    items = [x.strip() for x in CUSTOM.split("|") if x.strip()]
    if not items:
        return None
    body = "<ul>" + "".join("<li>" + x + "</li>" for x in items) + "</ul>"
    return "今日待办", body, str(len(items)) + " 条待办"


# ---------- 提醒：基金表格（天天基金，免费无 Key） ----------
FUND_CODES = ["008163", "018043", "007721", "020712"]
FUND_NAMES = {"008163": "南方红利50", "018043": "天弘纳指", "007721": "天弘标普",
              "020712": "华安日经225"}  # 表格显示简称；未配置的用全名

# 回撤预警：基金代码 -> 触发阈值(%)。从近一年最高复权净值回落达到阈值时，表格内基金名称变红。
# 复权口径用日增长率(equityReturn)累乘，规避分红除权造成的净值跳空。
FUND_DROP_ALERT = {"008163": 10.0}
DROP_RED = "#d32f2f"

def _fund_row(code):
    """抓单只基金：名称 / 昨日涨幅 / 近一周 / 近一年(官方) / 近3年(官方,不足3年回退累计收益)。"""
    req = urllib.request.Request(
        "https://fund.eastmoney.com/pingzhongdata/" + code + ".js", headers=dict(NO_CACHE, **{
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": "https://fund.eastmoney.com/" + code + ".html",
        }))
    raw = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", errors="replace")
    name = re.search(r'var fS_name = "([^"]+)"', raw)
    name = FUND_NAMES.get(code) or (name.group(1) if name else code)
    nw = json.loads(re.search(r"Data_netWorthTrend\s*=\s*(\[.*?\]);", raw).group(1))

    # 近一年涨幅：天天基金官方阶段涨幅接口（复权口径，与 APP 显示一致）
    api_url = ("https://fundmobapi.eastmoney.com/FundMNewApi/FundMNPeriodIncrease"
               "?FCODE=" + code + "&deviceid=Wap&plat=Wap&product=EFund&version=6.2.8")
    api_req = urllib.request.Request(api_url, headers=dict(NO_CACHE, **{
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0)",
        "Referer": "https://fund.eastmoney.com/",
    }))
    periods = json.loads(urllib.request.urlopen(api_req, timeout=20).read().decode("utf-8"))["Datas"]
    growth = next(float(p["syl"]) for p in periods if p["title"] == "1N")
    g3 = [p for p in periods if p["title"] == "3N"]
    growth3 = float(g3[0]["syl"]) if g3 and g3[0]["syl"] else None
    # 成立不足3年（3N 为空）时，回退用累计收益/成立以来（title=LN）
    growth3_is_cum = False
    if growth3 is None:
        ln = [p for p in periods if p["title"] == "LN"]
        if ln and ln[0]["syl"]:
            growth3 = float(ln[0]["syl"])
            growth3_is_cum = True
    gw = [p for p in periods if p["title"] == "Z"]       # 近一周（东方财富 title=Z）
    growth_week = float(gw[0]["syl"]) if gw and gw[0]["syl"] else None

    fmt = lambda ms: datetime.fromtimestamp(ms / 1000, tz=timezone(timedelta(hours=8))).strftime("%m-%d")
    one_year_ago = nw[-1]["x"] - 365 * 86400 * 1000
    past = [p for p in nw if p["x"] >= one_year_ago]

    # 昨日涨幅（最新净值日的涨跌幅）
    chg = float(past[-1].get("equityReturn") or 0)

    # 近一年最大回撤：用日增长率(equityReturn)累乘得复权净值，规避分红除权跳空。
    # 取近一年最高点到最新净值的跌幅（负值），用于"连续下跌达阈值则名称变红"。
    eq = [p for p in nw if p["x"] >= one_year_ago]
    curve = []
    v = 1.0
    for p in eq:
        er = p.get("equityReturn")
        v *= (1.0 + float(er) / 100.0)
        curve.append(v)
    peak = max(curve) if curve else None
    drop = (curve[-1] / peak - 1) * 100 if peak else None  # 负值=自高点回撤

    return {"code": code, "name": name, "chg": chg, "growth_week": growth_week,
            "growth": growth, "growth3": growth3, "growth3_is_cum": growth3_is_cum,
            "drop": drop, "date": fmt(past[-1]["x"])}


def _fund_cell(v):
    color = "#e0322d" if v >= 0 else "#2da44e"
    return "<span style=\"color:" + color + "\">" + ("%+.2f%%" % v) + "</span>"

def _gold_row():
    """黄金（伦敦金现）：无分红，涨幅用日线收盘价直接计算。"""
    req = urllib.request.Request(
        "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20t=/"
        "GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=XAU", headers=dict(NO_CACHE, **{
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://finance.sina.com.cn",
        }))
    raw = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", errors="replace")
    data = json.loads(re.search(r"\((\[.*\])\)", raw).group(1))
    closes = [(d["date"], float(d["close"])) for d in data if d.get("close")]

    last_date, last = closes[-1]
    chg = (last / closes[-2][1] - 1) * 100

    def growth_since(days):
        from datetime import date as _date
        y, m, dd = map(int, last_date.split("-"))
        end = _date(y, m, dd)
        past = [c for c in closes
                if (end - _date(*map(int, c[0].split("-")))).days <= days]
        return (last / past[0][1] - 1) * 100, past

    growth, past = growth_since(365)
    growth3, _ = growth_since(365 * 3)
    low = min(past, key=lambda c: c[1])
    off = (last / low[1] - 1) * 100
    return {"code": "XAU", "name": "黄金", "chg": chg, "growth": growth, "growth3": growth3,
            "date": last_date[5:], "off": off}


def reminder_fund():
    rows = []
    for code in FUND_CODES:
        try:
            r = _fund_row(code)
            rows.append(r)
        except Exception as e:
            rows.append({"code": code, "name": code + "（获取失败）", "err": str(e)})

    th = "<th style=\"border:1px solid #ddd;padding:4px 6px;text-align:center;\">%s</th>"
    td = "<td style=\"border:1px solid #ddd;padding:4px 6px;text-align:center;\">%s</td>"
    small = "<span style=\"color:#999;font-size:11px;\">%s</span>"
    head = "<tr>" + "".join(th % t for t in ["基金", "昨日", "近一周", "近一年", "近3年"]) + "</tr>"
    trs = []
    for r in rows:
        if "err" in r:
            trs.append("<tr>" + "".join(td % x for x in [r["name"], "-", "-", "-", "-"]) + "</tr>")
            continue
        g3cell = _fund_cell(r["growth3"]) if r["growth3"] is not None else "-"
        if r.get("growth3_is_cum"):
            g3cell += "<br/>" + small % "累计"
        # 回撤达阈值：基金名称变红（如南方红利50 自近一年高点回落≥10%）
        name_html = r["name"]
        thr = FUND_DROP_ALERT.get(r["code"])
        if thr is not None and r.get("drop") is not None and r["drop"] <= -thr:
            name_html = ("<span style=\"color:" + DROP_RED + ";font-weight:600;\">"
                         + name_html + "</span>")
        cells = [
            name_html + "<br/>" + small % (r["code"] + " · " + r["date"]),
            _fund_cell(r["chg"]),
            _fund_cell(r["growth_week"]) if r["growth_week"] is not None else "-",
            _fund_cell(r["growth"]),
            g3cell,
        ]
        trs.append("<tr>" + "".join(td % c for c in cells) + "</tr>")
    table = ("<table style=\"border-collapse:collapse;width:100%;font-size:13px;\">"
             "<thead>" + head + "</thead><tbody>" + "".join(trs) + "</tbody></table>")
    return "基金", table, str(len(rows)) + " 只基金"


# ---------- 提醒：金价（新浪财经，免费无 Key） ----------
def _gold_stamp(arr):
    """从新浪行情字段提取数据日期时间：索引12=日期 YYYY-MM-DD，索引6=时间 HH:MM:SS。"""
    if not arr or len(arr) <= 12:
        return ""
    d = arr[12].strip()
    t = arr[6].strip() if len(arr) > 6 else ""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
        return ""
    stamp = d[5:]                       # MM-DD
    if re.fullmatch(r"\d{2}:\d{2}:\d{2}", t):
        stamp += " " + t                # HH:MM:SS（精确到秒，体现实时）
    return stamp


def reminder_gold():
    data = get_sina(["gds_AUTD", "hf_XAU"])
    lines, briefs = [], []
    small = "<span style=\"color:#999;font-size:11px;\">%s</span>"

    au = data.get("gds_AUTD")          # 上海黄金交易所 Au(T+D)，元/克
    if au and len(au) > 8 and float(au[0] or 0) > 0:
        price, prev = float(au[0]), float(au[7])
        pct = (price / prev - 1) * 100 if prev else 0
        color = "#e0322d" if pct >= 0 else "#2da44e"
        arrow = "▲" if pct >= 0 else "▼"
        stamp = _gold_stamp(au)
        stamp_html = ("<br/>" + small % ("实时 " + stamp)) if stamp else ""
        lines.append("<p>上海金 Au(T+D)：<span style=\"color:" + color + "\">"
                     + ("%.2f" % price) + " 元/克　" + arrow + " " + ("%+.2f%%" % pct)
                     + "</span>" + stamp_html + "</p>")
        briefs.append(("%+.2f%%" % pct) + "（元/克）")

    xau = data.get("hf_XAU")           # 伦敦金现，美元/盎司
    if xau and len(xau) > 8 and float(xau[0] or 0) > 0:
        price, prev = float(xau[0]), float(xau[7])
        pct = (price / prev - 1) * 100 if prev else 0
        color = "#e0322d" if pct >= 0 else "#2da44e"
        arrow = "▲" if pct >= 0 else "▼"
        stamp = _gold_stamp(xau)
        stamp_html = ("<br/>" + small % ("实时 " + stamp)) if stamp else ""
        lines.append("<p>伦敦金现：<span style=\"color:" + color + "\">"
                     + ("%.2f" % price) + " 美元/盎司　" + arrow + " " + ("%+.2f%%" % pct)
                     + "</span>" + stamp_html + "</p>")
        briefs.append(("%+.2f%%" % pct) + "（美元/盎司）")

    if not lines:
        return None
    body = "".join(lines)
    return "💰 金价", body, "金价 " + " / ".join(briefs)


# ---------- 提醒：标普500场外基金申购额度（QDII额度监测表，免费无 Key） ----------
# 数据源：qdiilimit.com 的「场外标普500」表，程序每日从基金公司公告整理。
# 仅列出「有额度（可申购）」的基金：代销或直销限额为纯数字（如 100、10）即视为有额度；
# 「暂停 / 无直销 / 无代销 / 见公告」等一律不计入。
QUOTA_URL = "https://qdiilimit.com/"
# 实时校验：天天基金官方接口，返回该平台此刻能否申购（BUY / SGZT / SGZTMARK）。
# qdiilimit 是每日整理的公告表（非逐秒行情），用此接口校验"当前是否真的能买"。
EM_INFO_URL = ("https://fundmobapi.eastmoney.com/FundMNewApi/FundMNBasicInformation"
               "?FCODE={code}&deviceid=Wap&plat=Wap&product=EFund&version=6.2.8")
# 额度变化检测：把上一次抓取的快照存到本地 JSON，本次对比后写回。
# GitHub Actions 每次运行是全新容器，默认无状态；如需真正对比「较上次变化」，
# 需在 workflow 中把 quota_snapshot.json 提交回仓库（见交付的 workflow）。
QUOTA_SNAPSHOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quota_snapshot.json")

# 指定渠道映射：QDII 额度紧张时，基金公司常把额度只开放给个别代销渠道。
# 数据源 qdiilimit.com 的备注只写「仅代销·无直销」，不含具体渠道名，故在此维护。
# 依据：QDII额度日报 2026-11-20 用户实查确认（022523 腾讯理财通/腾安，截至 12-05 未变）。
# 注意：渠道为临时安排，可能随公告变化，以销售平台实时显示为准。
SPECIFIC_CHANNELS = {
    "022523": "腾讯理财通",
    "022525": "京东金融、腾讯理财通",   # 天弘纳指D，备用
}


def _fetch_quota_html():
    """带重试抓取额度页面；用移动端 UA 降低被拦截概率。"""
    last = None
    for i in range(3):
        try:
            req = urllib.request.Request(QUOTA_URL, headers=dict(NO_CACHE, **{
                "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15",
                "Accept-Language": "zh-CN,zh;q=0.9",
            }))
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:
            last = e
            if i < 2:
                time.sleep(2 + i * 2)
    raise last


def _fetch_em_realtime(code):
    """天天基金官方实时申购状态：返回 dict(BUY, SGZT, SGZTMARK, MAXSG, MINSG) 或 None。
    失败返回 None（容错，不影响主表）。"""
    last = None
    for i in range(2):
        try:
            req = urllib.request.Request(EM_INFO_URL.format(code=code), headers=dict(NO_CACHE, **{
                "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0)",
                "Referer": "https://fund.eastmoney.com/",
            }))
            raw = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", errors="replace")
            d = json.loads(raw).get("Datas") or {}
            return {"BUY": bool(d.get("BUY")), "SGZT": str(d.get("SGZT") or ""),
                    "SGZTMARK": str(d.get("SGZTMARK") or ""),
                    "MAXSG": str(d.get("MAXSG") or ""), "MINSG": str(d.get("MINSG") or "")}
        except Exception as e:
            last = e
            if i == 0:
                time.sleep(1)
    return None


def _parse_quota_table(raw, title):
    """解析场外指数额度表（「场外标普500」/「场外纳斯达克100」），返回 [(code, name, 代销, 直销, 备注)]。"""
    m = re.search(re.escape(title) + r".*?<tbody>(.*?)</tbody>", raw, re.S)
    if not m:
        return []
    clean = lambda s: html_mod.unescape(re.sub(r"<[^>]+>", "", s)).strip()
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        if len(tds) < 6:
            continue
        code = clean(tds[2])
        name = clean(tds[3])
        daixiao = clean(tds[4])
        zhixiao = clean(tds[5])
        fee = clean(tds[6]) if len(tds) > 6 else ""   # 综合年费率(管理费+托管费，部分含销售服务费)
        if fee in ("", "—", "-", "--"):
            fee = ""
        remark = clean(tds[8]) if len(tds) > 8 else ""
        if re.fullmatch(r"\d{6}", code):
            out.append((code, name, daixiao, zhixiao, fee, remark))
    return out


def _limit_text(v):
    """限额单元格 -> 可申购文案；不可申购返回 None。"""
    if re.fullmatch(r"\d+", v):
        return v + "元"
    return None


def _short_quota_name(name):
    """基金全名简写为「公司+标普[等权]+份额」，如 天弘标普500发起(QDII-FOF)D -> 天弘标普D。"""
    m = re.match(r"^([^标]{1,4})标普", name)
    company = m.group(1) if m else name[:2]
    eq = "等权" if "等权重" in name else ""
    share = ""
    for p in (r"([ACDEI])人民币$", r"人民币([ACDEI])$", r"([ACDEI])$"):
        sm = re.search(p, name)
        if sm:
            share = sm.group(1)
            break
    return company + "标普" + eq + share


def _short_ndx_name(name):
    """纳斯达克100基金全名简写，如 天弘纳斯达克100指数发起(QDII)D -> 天弘纳指D。"""
    m = re.match(r"^(.{2,4}?)(?:纳斯达克|纳指)", name)
    company = m.group(1) if m else name[:2]
    share = ""
    for p in (r"([ACDEIF])人民币$", r"人民币([ACDEIF])$", r"([ACDEIF])\(人民币\)$", r"([ACDEIF])$"):
        sm = re.search(p, name)
        if sm:
            share = sm.group(1)
            break
    return company + "纳指" + share


def _load_quota_snapshot():
    try:
        with open(QUOTA_SNAPSHOT, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _save_quota_snapshot(snap):
    """合并写入快照：标普(quota)与纳指(quota_ndx)等各自维护键，互不覆盖。"""
    cur = _load_quota_snapshot()
    if not isinstance(cur, dict):
        cur = {}
    cur.update(snap or {})
    try:
        with open(QUOTA_SNAPSHOT, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False)
    except Exception:
        pass


def _quota_section(title, heading, brief_label, short_fn, snap_key, min_limit=0):
    """通用：场外指数额度表。title=页面表标题，snap_key=快照键(quota/quota_ndx)。
    min_limit>0 时只保留代销/直销额度较大者 >= min_limit 的基金（如纳指只看≥20元）。"""
    raw = _fetch_quota_html()
    rows = _parse_quota_table(raw, title)
    if not rows:
        return None

    # available: (code, 简称, 代销文案, 直销文案, 是否仅指定渠道, 额度生效日期, 综合年费率)
    available = []
    for code, name, dx, zx, fee, remark in rows:
        dx_ok, zx_ok = _limit_text(dx), _limit_text(zx)
        if not dx_ok and not zx_ok:
            continue
        # 额度门槛：代销/直销取较大者，低于 min_limit 的过滤掉（如纳指只看≥20元）
        if min_limit > 0:
            caps = [int(x.replace("元", "")) for x in (dx_ok, zx_ok) if x]
            if not caps or max(caps) < min_limit:
                continue
        short = short_fn(name)
        only = ("仅代销" in remark or "无直销" in remark)
        # 额度生效日期：取备注里最新的公告日期（MM-DD 展示）
        dates = re.findall(r"\d{4}-\d{2}-\d{2}", remark)
        src_date = dates[-1][5:] if dates else ""
        available.append((code, short, dx_ok, zx_ok, only, src_date, fee))

    if not available:
        return None

    # 实时校验：逐只查天天基金官方接口，判断"此刻能否真的买"。
    # 注意：专属渠道额度（如天弘D-腾讯理财通）在天天基金查不到，BUY=False 属正常，
    # 不能据此判为关闭——用 only 标记区分。
    rt_map = {}
    for code, *_ in available:
        rt_map[code] = _fetch_em_realtime(code)

    # 过滤：实时状态为"暂停申购"的基金不进入额度表。
    # 保留：🟢可买 / 🟡渠道专属（他平台可买）/ 🔴限大额（小额仍可买）/ ⚪未知（接口无返回）。
    kept = []
    for code, short, dx, zx, only, src_date, fee in available:
        rt = rt_map.get(code)
        if rt and not only and not rt["BUY"] and "暂停" in (rt["SGZT"] or ""):
            continue
        kept.append((code, short, dx, zx, only, src_date, fee))
    available = kept
    if not available:
        return None

    # 与上次快照对比，标注变化（新开放）
    prev = _load_quota_snapshot()
    cur_map = {c: (d or "") + "|" + (z or "") for c, _s, d, z, _o, _dt, _fee in available}
    prev_map = prev.get(snap_key) if isinstance(prev, dict) else None
    new_codes = []
    if isinstance(prev_map, dict):
        new_codes = [c for c in cur_map if c not in prev_map]
    _save_quota_snapshot({snap_key: cur_map,
                          "date": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")})

    now_str = datetime.now(timezone(timedelta(hours=8))).strftime("%m-%d %H:%M:%S")

    th = "<th style=\"border:1px solid #ddd;padding:4px 6px;text-align:center;\">%s</th>"
    td = "<td style=\"border:1px solid #ddd;padding:4px 6px;text-align:center;\">%s</td>"
    small = "<span style=\"color:#999;font-size:11px;\">%s</span>"
    head = "<tr>" + "".join(th % t for t in ["基金", "费率", "代销", "直销", "备注", "实时"]) + "</tr>"
    trs = []
    for code, short, dx, zx, only, src_date, fee in available:
        tag = " 🆕" if code in new_codes else ""
        note = SPECIFIC_CHANNELS.get(code, "仅指定渠道") if only else "—"
        code_line = code
        rt = rt_map.get(code)
        if rt is None:
            realtime = "⚪未知"
        elif only:
            # 专属渠道额度：天天基金 BUY=False 不代表关闭，标注为渠道专属
            realtime = "🟡渠道专属"
        elif rt["BUY"]:
            # 实时可买：优先用接口给出的每单上限文案
            cap = re.search(r"上限\s*(\d+)", rt["SGZTMARK"])
            realtime = "🟢可买" + ((" " + cap.group(1) + "元") if cap else "")
        else:
            realtime = "🔴" + (rt["SGZT"] or "暂停")
        # 费率着色：≤0.70% 视为低费率（绿），>1.10% 偏高（橙），其余默认
        fee_cell = "—"
        if fee:
            try:
                fv = float(fee.replace("%", ""))
                color = "#2e8b57" if fv <= 0.70 else ("#d2691e" if fv > 1.10 else "#333")
                fee_cell = "<span style=\"color:%s;font-weight:600;\">%s</span>" % (color, fee)
            except ValueError:
                fee_cell = fee
        cells = [
            short + tag + "<br/>" + small % code_line,
            fee_cell,
            dx if dx else "—",
            zx if zx else "—",
            note,
            realtime,
        ]
        trs.append("<tr>" + "".join(td % c for c in cells) + "</tr>")
    table = ("<table style=\"border-collapse:collapse;width:100%;font-size:13px;\">"
             "<thead>" + head + "</thead><tbody>" + "".join(trs) + "</tbody></table>")

    scope = ("额度≥" + str(min_limit) + "元、" if min_limit > 0 else "")
    lines = ["✅ 当前" + scope + "可申购 " + str(len(available)) + " 只（单位：元/日）：", table]
    if not isinstance(prev_map, dict):
        lines.append("<span style=\"color:#999;font-size:11px;\">首次记录，下次起显示额度变化</span>")
    lines.append("<span style=\"color:#999;font-size:11px;\">费率为管理费+托管费（部分含销售服务费），"
                 "<span style=\"color:#2e8b57;\">绿色≤0.70%较低</span>、<span style=\"color:#d2691e;\">橙色>1.10%偏高</span>；"
                 "实时状态抓取时刻：" + now_str
                 + "（天天基金官方接口）；额度表按基金公司公告每日整理，🟡渠道专属以销售平台实时显示为准</span>")
    body = "<br/>".join(lines)
    brief = brief_label + " " + str(len(available)) + " 只可申购"
    if new_codes:
        brief += "，新增" + str(len(new_codes))
    return heading, body, brief


def reminder_sp500_quota():
    """以表格列出当前有额度的标普500场外基金（简称+渠道+限额），并标注较上次的变化。"""
    return _quota_section("场外标普500", "📊 标普500额度", "标普500",
                          _short_quota_name, "quota")


def reminder_ndx_quota():
    """以表格列出当前额度≥20元/日、可申购的纳斯达克100场外基金（简称+渠道+限额+费率）。"""
    return _quota_section("场外纳斯达克100", "📊 纳斯达克100额度", "纳指100(≥20元)",
                          _short_ndx_name, "quota_ndx", min_limit=20)


# ---------- 提醒：春节（过年）倒计时 ----------
# 春节日期表：公历正月初一。每年只需在此追加一行，脚本自动选用"下一个未到的春节"。
# 已核实：2027 春节=2027-02-06（星期六，丁未羊年）；除夕 2027-02-05（腊月二十九）。
# 数据依据：便民查询网万年历 / 天气网万年历（2026-12-18 核实）。
SPRING_FESTIVALS = [
    ("2027-02-06", "丁未羊年"),
    ("2028-01-26", "戊申猴年"),
    ("2029-02-13", "己酉鸡年"),
    ("2030-02-03", "庚戌狗年"),
    ("2031-01-23", "辛亥猪年"),
]


def _spring_target():
    """返回 (date对象, 农历年名)：今天之后的下一个春节；当天返回当天。"""
    from datetime import date as _date
    today = datetime.now(timezone(timedelta(hours=8))).date()
    for ds, zn in SPRING_FESTIVALS:
        y, m, d = map(int, ds.split("-"))
        dt = _date(y, m, d)
        if dt >= today:
            return dt, zn
    # 全部过期（表未及时更新）时，退回最后一个避免报错
    y, m, d = map(int, SPRING_FESTIVALS[-1][0].split("-"))
    return _date(y, m, d), SPRING_FESTIVALS[-1][1]


def reminder_countdown():
    """置顶显示：距过年还有 N 天 / 今天是除夕 / 春节快乐。"""
    from datetime import date as _date
    target, zn = _spring_target()
    today = datetime.now(timezone(timedelta(hours=8))).date()
    days = (target - today).days
    week = "一二三四五六日"[target.weekday()]
    date_cn = "%d月%d日（星期%s）" % (target.month, target.day, week)

    if days > 1:
        head = "🧧 距过年还有 <b style=\"color:#c0392b;font-size:16px;\">" + str(days) + "</b> 天"
        sub = "春节：" + date_cn + " · " + zn
        brief = "距过年还有 " + str(days) + " 天"
    elif days == 1:
        head = "🧧 <b style=\"color:#c0392b;font-size:16px;\">今天是除夕</b>，年夜饭备齐了吗？"
        sub = "明天春节：" + date_cn + " · " + zn
        brief = "今天除夕"
    elif days == 0:
        head = "🧧 <b style=\"color:#c0392b;font-size:16px;\">新春快乐，过年好！</b>"
        sub = "今天是正月初一 · " + zn
        brief = "新春快乐"
    else:  # 春节已过但表未更新，理论上不会走到
        return None

    body = ("<p style=\"background:#fff7f0;border:1px solid #ffd9b3;border-radius:6px;"
            "padding:10px 12px;margin:0;\">" + head + "<br/>"
            "<span style=\"color:#999;font-size:12px;\">" + sub + "</span></p>")
    return "🧧 过年倒计时", body, brief


# 开关列表：想加 AQI / 待办，把对应函数名加进来即可
REMINDERS = [
    reminder_countdown,    # 春节倒计时（置顶）
    reminder_us_indices,   # 三大美股指数（仅标题摘要，正文不显示）
    reminder_weather,      # 开封天气
    reminder_new_bonds,    # 可打新债（未来一周，当天红/未来绿）
    reminder_fund,         # 基金表格（008163/018043/007721/020712）
    reminder_sp500_quota,  # 标普500场外基金申购额度（含变化）
    reminder_ndx_quota,    # 纳斯达克100场外基金申购额度（含变化）
    reminder_gold,         # 金价（上海金 + 伦敦金现）
    # reminder_aqi,        # 可选：空气质量
    # reminder_custom,     # 可选：自定义待办
]

# ---------- 推送日判断（每天推送：含周末与法定节假日） ----------
# 按用户要求改为每天都在早/晚推送，周末与法定节假日不再跳过。
# 去重逻辑（_already_pushed）仍保留：同一班次的多个冗余 cron 点只发一条。
FORCE_PUSH = os.environ.get("FORCE_PUSH", "").strip() == "1"   # 手动测试可强制推送


def is_workday():
    """是否推送：恒为 True，即每天（含周末、节假日）都推送。"""
    return True


# ---------- 当日班次去重（配合 workflow 冗余 cron） ----------
# GitHub Actions 的 schedule 事件不保证一定触发，故早/晚各配 3 个错峰触发点。
# 主点推送成功后把状态写入仓库（由 workflow 提交），备用点读到「当日该班次已推」即跳过，
# 既避免漏收，也避免重复推送。状态文件不是数据缓存，不影响数据实时抓取。
PUSH_STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "push_state.json")


def _slot_now():
    """返回 (北京时间日期, 班次)：<12 点为早报，否则晚报。"""
    now = datetime.now(timezone(timedelta(hours=8)))
    return now.strftime("%Y-%m-%d"), ("早报" if now.hour < 12 else "晚报")


def _load_push_state():
    try:
        with open(PUSH_STATE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _already_pushed():
    """当日当前班次是否已推送过。FORCE_PUSH=1 时忽略去重，便于手动强制测试。"""
    if FORCE_PUSH:
        return False
    date, slot = _slot_now()
    st = _load_push_state()
    return st.get("date") == date and slot in (st.get("slots") or [])


def _mark_pushed():
    """推送成功后记录当日班次，供备用 cron 点去重。"""
    date, slot = _slot_now()
    st = _load_push_state()
    if st.get("date") != date:
        st = {"date": date, "slots": []}
    if slot not in st["slots"]:
        st["slots"].append(slot)
    try:
        with open(PUSH_STATE, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
    except Exception:
        pass


# ---------- 聚合与推送（通用逻辑，一般不用改） ----------
def build_message():
    """返回 (title, html_content)，供 main 推送或测试调用。"""
    now_bj = datetime.now(timezone(timedelta(hours=8)))   # GitHub 服务器是 UTC，转北京时间
    today = now_bj.strftime("%Y-%m-%d %H:%M")
    sections, summary = [], []
    for fn in REMINDERS:
        try:
            result = fn()
            if not result:
                continue
            heading, body, brief = result
            if heading == "美股指数":
                continue   # 股指明细不进正文，标题也不再显示涨跌摘要
            summary.append(brief)
            sections.append("<h3>" + heading + "</h3>" + body)
        except Exception as e:
            sections.append("<h3>" + fn.__name__ + "</h3><p>获取失败：" + str(e) + "</p>")
    content = "<hr/>".join(sections)
    # 按北京时间自动区分早报/晚报：早7点=早报，晚8点=晚报
    label = "早报" if now_bj.hour < 12 else "晚报"
    title = "📰 " + CITY + label
    return title, content


def main():
    # 推送仅由腾讯云定时器（workflow_dispatch）驱动。
    # GitHub 自带的 schedule 在高负载时会延迟/乱序补跑，曾在凌晨、下午等错误时段
    # 抢先推送并写入去重状态，导致腾讯云准点的触发被跳过。这里直接忽略 schedule 事件：
    # 不推送、也不写 push_state，保证推送时间完全按腾讯云设定执行。
    # 本地运行（无 GITHUB_EVENT_NAME）不受影响，便于测试。
    event = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    if event == "schedule":
        print("GitHub schedule 触发，已忽略（推送仅由腾讯云 workflow_dispatch 驱动）")
        return
    # 先查去重：已推送的备用点直接跳过，避免重复调用节假日接口（该接口有限流）
    date, slot = _slot_now()
    if _already_pushed():
        print("今日" + slot + "已推送，跳过（冗余 cron 备用点去重）")
        return
    if not is_workday():
        print("今日非工作日（周末/法定节假日/调休补班），跳过推送")
        return
    title, content = build_message()
    payload = {
        "token": TOKEN, "title": title, "content": content, "template": "html",
    }
    if TOPIC:                      # 配了群组编码就群发给群内所有微信号
        payload["topic"] = TOPIC
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        "https://www.pushplus.plus/send", data=body,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        result = json.loads(r.read().decode("utf-8"))
    if result.get("code") != 200:
        raise SystemExit("推送失败：" + str(result))
    _mark_pushed()                 # 记录成功，供后续备用点去重
    target = "群组 " + TOPIC if TOPIC else "微信"
    print("推送成功（%s）：%s" % (target, title))


if __name__ == "__main__":
    main()
