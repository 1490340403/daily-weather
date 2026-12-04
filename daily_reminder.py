# -*- coding: utf-8 -*-
"""每日早报推送：北京时间每天早上，一条消息包含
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
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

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
            with urllib.request.urlopen(url, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            last = e
            if i < retries - 1:
                time.sleep(2 + i * 2)
    raise last


def get_sina(codes):
    """一次请求抓多个新浪代码，返回 {code: 字段列表}。"""
    url = "https://hq.sinajs.cn/list=" + ",".join(codes)
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://finance.sina.com.cn",
    })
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


def reminder_weather():
    if LAT is None:
        return None
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode({
        "latitude": LAT, "longitude": LON,
        "daily": "weather_code,temperature_2m_max,temperature_2m_min",
        "hourly": "weather_code,wind_speed_10m,wind_direction_10m",
        "timezone": "Asia/Shanghai", "forecast_days": 3,
    })
    data = get_json(url)
    d, h = data["daily"], data["hourly"]
    dates = d["time"]
    now = datetime.now(timezone(timedelta(hours=8)))
    pub = "%d月%d日%d时" % (now.month, now.day, now.hour)

    lines = ["🌤️ 【" + CITY + "市气象台】" + pub + "发布"]

    # 今天白天到夜里
    low0, high0 = d["temperature_2m_min"][0], d["temperature_2m_max"][0]
    dc, ds, dd = wx_period(h, dates[0], 8, 18)
    nc, _, _ = wx_period(h, dates[0], 19, 23)
    if nc is None and len(dates) > 1:
        nc, _, _ = wx_period(h, dates[1], 0, 6)
    day_desc = wx_desc(dc) if dc is not None else wx_desc(d["weather_code"][0])
    icon = wx_icon(dc) if dc is not None else wx_icon(d["weather_code"][0])
    if nc is not None and wx_desc(nc) != day_desc:
        day_desc += "转" + wx_desc(nc)
        icon += wx_icon(nc)
    lines.append("📅 今天白天到夜里：" + icon + " " + day_desc + "，🌡️ %d℃～%d℃。"
                 % (low0, high0))

    # 明天、后天
    for i, label in [(1, "明天"), (2, "后天")]:
        lo, hi = d["temperature_2m_min"][i], d["temperature_2m_max"][i]
        _, ws, wd = wx_period(h, dates[i], 8, 18)
        code = d["weather_code"][i]
        lines.append("📅 " + label + "：" + wx_icon(code) + " " + wx_desc(code) + "，"
                     + "🌡️ %d℃～%d℃。" % (lo, hi))

    lines.append("👕 穿衣：" + wx_clothing(low0) + "。")
    body = "<br/>".join(lines)
    brief = wx_icon(d["weather_code"][0]) + wx_desc(d["weather_code"][0]) + " %d~%d℃" % (low0, high0)
    return "📍 " + CITY + "天气", body, brief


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
FUND_CODES = ["008163", "018043", "007721"]
FUND_NAMES = {"008163": "南方红利50", "018043": "天弘纳指", "007721": "天弘标普"}  # 表格显示简称；未配置的用全名

def _fund_row(code):
    """抓单只基金：名称 / 昨日涨幅 / 近一年(官方) / 近10年(复权自算) / 一年最低 / 距最低。"""
    req = urllib.request.Request(
        "https://fund.eastmoney.com/pingzhongdata/" + code + ".js", headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": "https://fund.eastmoney.com/" + code + ".html",
        })
    raw = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", errors="replace")
    name = re.search(r'var fS_name = "([^"]+)"', raw)
    name = FUND_NAMES.get(code) or (name.group(1) if name else code)
    nw = json.loads(re.search(r"Data_netWorthTrend\s*=\s*(\[.*?\]);", raw).group(1))

    # 近一年涨幅：天天基金官方阶段涨幅接口（复权口径，与 APP 显示一致）
    api_url = ("https://fundmobapi.eastmoney.com/FundMNewApi/FundMNPeriodIncrease"
               "?FCODE=" + code + "&deviceid=Wap&plat=Wap&product=EFund&version=6.2.8")
    api_req = urllib.request.Request(api_url, headers={
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0)",
        "Referer": "https://fund.eastmoney.com/",
    })
    periods = json.loads(urllib.request.urlopen(api_req, timeout=20).read().decode("utf-8"))["Datas"]
    growth = next(float(p["syl"]) for p in periods if p["title"] == "1N")
    g3 = [p for p in periods if p["title"] == "3N"]
    growth3 = float(g3[0]["syl"]) if g3 and g3[0]["syl"] else None

    fmt = lambda ms: datetime.fromtimestamp(ms / 1000, tz=timezone(timedelta(hours=8))).strftime("%m-%d")
    one_year_ago = nw[-1]["x"] - 365 * 86400 * 1000
    past = [p for p in nw if p["x"] >= one_year_ago]

    # 昨日涨幅（最新净值日的涨跌幅）、一年最低点、距最低点
    chg = float(past[-1].get("equityReturn") or 0)
    low = min(past, key=lambda p: p["y"])
    off = (past[-1]["y"] - low["y"]) / low["y"] * 100

    return {"code": code, "name": name, "chg": chg, "growth": growth, "growth3": growth3,
            "low": low["y"], "date": fmt(past[-1]["x"]), "off": off}


def _fund_cell(v):
    color = "#e0322d" if v >= 0 else "#2da44e"
    return "<span style=\"color:" + color + "\">" + ("%+.2f%%" % v) + "</span>"

def _gold_row():
    """黄金（伦敦金现）：无分红，涨幅用日线收盘价直接计算。"""
    req = urllib.request.Request(
        "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20t=/"
        "GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=XAU", headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://finance.sina.com.cn",
        })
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
    rows, dates = [], []
    for code in FUND_CODES:
        try:
            r = _fund_row(code)
            rows.append(r)
            dates.append(code + "：" + r["date"])
        except Exception as e:
            rows.append({"code": code, "name": code + "（获取失败）", "err": str(e)})

    th = "<th style=\"border:1px solid #ddd;padding:4px 6px;text-align:center;\">%s</th>"
    td = "<td style=\"border:1px solid #ddd;padding:4px 6px;text-align:center;\">%s</td>"
    small = "<span style=\"color:#999;font-size:11px;\">%s</span>"
    head = "<tr>" + "".join(th % t for t in ["基金", "昨日", "距最低(一年内)", "近一年", "近3年"]) + "</tr>"
    trs = []
    for r in rows:
        if "err" in r:
            trs.append("<tr>" + "".join(td % x for x in [r["name"], "-", "-", "-", "-"]) + "</tr>")
            continue
        cells = [
            r["name"] + "<br/>" + small % r["code"],
            _fund_cell(r["chg"]),
            "<b>" + _fund_cell(r["off"]) + "</b>",
            _fund_cell(r["growth"]),
            _fund_cell(r["growth3"]) if r["growth3"] is not None else "-",
        ]
        trs.append("<tr>" + "".join(td % c for c in cells) + "</tr>")
    table = ("<table style=\"border-collapse:collapse;width:100%;font-size:13px;\">"
             "<thead>" + head + "</thead><tbody>" + "".join(trs) + "</tbody></table>")
    note = "<p style=\"color:#999;font-size:12px;\">净值日期　" + "　|　".join(dates) + "（QDII 基金有 1~2 天延迟）</p>"
    return "基金", table + note, str(len(rows)) + " 只基金"


# ---------- 提醒：金价（新浪财经，免费无 Key） ----------
def reminder_gold():
    data = get_sina(["gds_AUTD", "hf_XAU"])
    lines, briefs = [], []

    au = data.get("gds_AUTD")          # 上海黄金交易所 Au(T+D)，元/克
    if au and len(au) > 8 and float(au[0] or 0) > 0:
        price, prev = float(au[0]), float(au[7])
        pct = (price / prev - 1) * 100 if prev else 0
        color = "#e0322d" if pct >= 0 else "#2da44e"
        arrow = "▲" if pct >= 0 else "▼"
        lines.append("<p>上海金 Au(T+D)：<span style=\"color:" + color + "\">"
                     + ("%.2f" % price) + " 元/克　" + arrow + " " + ("%+.2f%%" % pct)
                     + "</span></p>")
        briefs.append(("%+.2f%%" % pct) + "（元/克）")

    xau = data.get("hf_XAU")           # 伦敦金现，美元/盎司
    if xau and len(xau) > 8 and float(xau[0] or 0) > 0:
        price, prev = float(xau[0]), float(xau[7])
        pct = (price / prev - 1) * 100 if prev else 0
        color = "#e0322d" if pct >= 0 else "#2da44e"
        arrow = "▲" if pct >= 0 else "▼"
        lines.append("<p>伦敦金现：<span style=\"color:" + color + "\">"
                     + ("%.2f" % price) + " 美元/盎司　" + arrow + " " + ("%+.2f%%" % pct)
                     + "</span></p>")
        briefs.append(("%+.2f%%" % pct) + "（美元/盎司）")

    if not lines:
        return None
    body = "".join(lines)
    return "💰 金价", body, "金价 " + " / ".join(briefs)


# 开关列表：想加 AQI / 待办，把对应函数名加进来即可
REMINDERS = [
    reminder_us_indices,   # 三大美股指数（仅标题摘要，正文不显示）
    reminder_weather,      # 开封天气
    reminder_fund,         # 基金表格（008163/018043/007721）
    reminder_gold,         # 金价（上海金 + 伦敦金现）
    # reminder_aqi,        # 可选：空气质量
    # reminder_custom,     # 可选：自定义待办
]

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
    title = "📰 " + CITY + "早报"
    return title, content


def main():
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
    target = "群组 " + TOPIC if TOPIC else "微信"
    print("推送成功（%s）：%s" % (target, title))


if __name__ == "__main__":
    main()
