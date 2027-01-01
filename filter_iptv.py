#!/usr/bin/env python3
"""合并多个直播源，每个频道只保留一个能流畅播放、清晰度最高的地址。

用法:
  python3 filter_iptv.py                              合并 sources.txt 里的全部源，并替换 IPTVnator 里的「精选频道」
  python3 filter_iptv.py 地址1 地址2 -o 输出.m3u       只筛选指定的源
  python3 filter_iptv.py 地址 -o 输出.m3u --all        不限频道类型，全部检测
  加 --import 可把自定义输出也导入 IPTVnator；加 --no-sync 则只生成文件
"""
import argparse
import concurrent.futures as cf
import csv
import hashlib
import json
import random
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = HERE / "sources.txt"
DEFAULT_OUT = HERE / "精选频道.m3u"
UA = "libmpv"  # 与 IPTVnator 内置 MPV 播放时一致
MIN_RATIO = 1.5      # 下载速度至少是播放速度的 1.5 倍
MAX_START = 6        # 首次响应最长等待秒数
MAX_PER_CHANNEL = 12  # 每个频道最多测速几个候选地址
TIME_LOG = HERE / "耗时记录.txt"
APP_DB = Path.home() / ".iptvnator/databases/iptvnator.db"

GROUPS = ["央视", "卫视", "浙江", "影视", "其他中文"]

# ---------- 频道识别 ----------
PROVINCES = {
    "北京": "Beijing", "天津": "Tianjin", "河北": "Hebei", "山西": "Shanxi", "内蒙古": "Nei Monggol",
    "辽宁": "Liaoning", "吉林": "Jilin", "黑龙江": "Heilongjiang", "江苏": "Jiangsu", "浙江": "Zhejiang",
    "安徽": "Anhui", "江西": "Jiangxi", "山东": "Shandong", "河南": "Henan", "湖北": "Hubei",
    "湖南": "Hunan", "广东": "Guangdong", "广西": "Guangxi", "海南": "Hainan", "重庆": "Chongqing",
    "四川": "Sichuan", "贵州": "Guizhou", "云南": "Yunnan", "西藏": "Xizang", "陕西": "Shaanxi",
    "陕西": "Shaanxi", "甘肃": "Gansu", "青海": "Qinghai", "宁夏": "Ningxia", "新疆": "Xinjiang",
}
CITIES = {
    "上海": "Shanghai", "广州": "Guangzhou", "深圳": "Shenzhen", "武汉": "Wuhan", "南京": "Nanjing",
    "成都": "Chengdu", "西安": "Xi'an", "长沙": "Changsha", "郑州": "Zhengzhou", "济南": "Jinan",
    "青岛": "Qingdao", "沈阳": "Shenyang", "大连": "Dalian", "哈尔滨": "Harbin", "长春": "Changchun",
    "福州": "Fuzhou", "厦门": "Xiamen", "南昌": "Nanchang", "合肥": "Hefei", "南宁": "Nanning",
    "昆明": "Kunming", "贵阳": "Guiyang", "兰州": "Lanzhou", "太原": "Taiyuan", "石家庄": "Shijiazhuang",
    "苏州": "Suzhou", "无锡": "Wuxi", "淮安": "Huaian",
}
ZJ_PLACES = tuple(("浙江 杭州 宁波 温州 嘉兴 湖州 绍兴 金华 衢州 衢江 舟山 台州 丽水 钱江 之江 萧山 余杭 临安 富阳 "
                   "桐庐 淳安 建德 慈溪 余姚 奉化 象山 宁海 镇海 北仑 鄞州 瑞安 乐清 永嘉 平阳 苍南 文成 泰顺 洞头 "
                   "龙港 海宁 平湖 桐乡 嘉善 海盐 德清 长兴 安吉 诸暨 上虞 嵊州 新昌 柯桥 义乌 东阳 永康 兰溪 武义 "
                   "浦江 磐安 江山 常山 开化 龙游 岱山 嵊泗 普陀 温岭 临海 玉环 天台 仙居 三门 黄岩 路桥 龙泉 青田 "
                   "缙云 遂昌 松阳 云和 庆元 景宁").split())
SATELLITE = {p + "卫视" for p in PROVINCES} | set(
    "东方卫视 东南卫视 深圳卫视 厦门卫视 延边卫视 兵团卫视 三沙卫视 大湾区卫视 农林卫视 康巴卫视 安多卫视 金鹰纪实".split())
ALIAS = {
    "dragon tv": "东方卫视", "shenzhen satellite tv": "深圳卫视", "shenzhen tv": "深圳卫视",
    "xiamen star tv": "厦门卫视", "xiamen star tv china": "厦门卫视", "beijing satellite tv hd": "北京卫视",
    "bingtuan satellite tv": "兵团卫视", "kangba tv": "康巴卫视", "ningxia satellite channel": "宁夏卫视",
    "yanbian satellite tv": "延边卫视", "xinjiang tv 1": "新疆卫视", "china weather channel": "中国天气",
    "zhejiang international channel": "浙江国际", "qianjiang channel": "钱江都市",
    "zhejiang economic channel": "浙江经济生活", "zhejiang education technology channel": "浙江教科影视",
    "zhejiang minsheng leisure": "浙江民生休闲", "zhejiang children's channel": "浙江少儿",
    "浙江钱江": "钱江都市", "浙江钱江都市": "钱江都市", "钱江": "钱江都市",
    "浙江经济": "浙江经济生活", "浙江经视": "浙江经济生活", "浙江生活": "浙江经济生活",
    "浙江教科": "浙江教科影视", "浙江教育": "浙江教科影视", "浙江教育科技": "浙江教科影视",
    "浙江民生": "浙江民生休闲", "浙江休闲": "浙江民生休闲",
    "浙江新闻": "浙江公共新闻", "中国蓝新闻": "浙江公共新闻", "数码时代": "之江纪录", "浙江数码时代": "之江纪录",
    "绍兴文化影院": "绍兴文化影视", "浙江遂昌": "遂昌新闻综合", "普陀": "普陀新闻综合", "湖州公共民生": "湖州公共",
    "brtv影视": "北京影视", "上海东方影视": "东方影视", "辽宁影视剧": "辽宁影视", "武汉二台电视剧": "武汉电视剧",
    "中国电影": "CCTV-6", "上海卫视": "东方卫视", "陕西农林卫视": "农林卫视", "青田": "青田新闻综合", "内蒙卫视": "内蒙古卫视", "南方卫视": "大湾区卫视",
}
EXCLUDE = re.compile(r"付费|CHC|NewTV|iHOT|SiTV|虎牙|斗鱼|点播|春晚|更新时间|购物|代理|埋堆堆|港澳|港·澳·台|港台|"
                     r"国际频道|数字频道|游戏|赛事|支持作者|咪咕|移动IPTV|APTV|Religious|Shopping|浙江留学", re.I)
BAD_URL = re.compile(r"\.(mp4|mkv|avi)(\?|$)|huya|douyu|/yy/|youtube|bilibili|"
                     r"zbtest|event\.pull\.hebtv\.com(:443)?/live/live101", re.I)  # 测试流、被错标成河北卫视的河北4K
MOVIE = re.compile(r"影视|电影|影院|电视剧")


def has_ipv6():
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as s:
            s.connect(("2400:3200::1", 53))
            return True
    except OSError:
        return False


def clean(name):
    n = re.sub(r"\[[^\]]*\]|\(\d{3,4}[pi]\)|[ⓈⒼⓎ]", "", name).strip()
    return re.sub(r"\s+", " ", n)


def cctv(n):
    s = n.upper().replace("央视", "CCTV")
    if re.match(r"CCTV[\s-]*4K", s):
        return "CCTV-4K"
    if re.match(r"CCTV[\s-]*8K", s):
        return "CCTV-8K"
    m = re.match(r"CCTV[\s-]*(\d{1,2})(\+)?(?!\d)", s)
    if m and 1 <= int(m[1]) <= 17:
        num = m[1] + (m[2] or "")
        if num == "4":
            if re.search(r"欧|EUROPE", s):
                return "CCTV-4欧洲"
            if re.search(r"美|AMERICA", s):
                return "CCTV-4美洲"
        return "CCTV-" + num
    m = re.match(r"(?:CETV|中国教育)[\s-]*([1-4])", s)
    if m:
        return "CETV-" + m[1]
    if s.startswith("CGTN"):
        if re.search(r"纪|记|DOC", s):
            return "CGTN纪录"
        if s in ("CGTN", "CGTN英语", "CGTN ENGLISH", "CGTN HD"):
            return "CGTN"
    return None


def classify(ch):
    """返回 (统一后的频道名, 分组)，不需要的频道返回 None。"""
    n, group, tid = clean(ch["name"]), ch["group"], ch["id"]
    if EXCLUDE.search(group) or EXCLUDE.search(n) or BAD_URL.search(ch["url"]):
        return None
    c = cctv(n)
    if c == "CCTV-8" and re.search(r"cctv8k", ch["url"], re.I):
        c = "CCTV-8K"  # 有的源把 CCTV-8K 标成了 CCTV-8
    if c:
        return c, "央视"
    if re.match(r"(CCTV|CGTN|CETV)", n, re.I):
        return None  # 付费数字频道和外文频道
    low = n.lower()
    zh = n
    if re.search(r"[\u4e00-\u9fff]", n):
        zh = re.sub(r"(HD|FHD|高清|超清|标清|频道)$", "", n.replace(" ", "").replace("电视台", ""), flags=re.I)
        if len(zh) > 3:
            zh = zh.removesuffix("台")
    zh = re.sub(r"(?<!新闻)综合$", "新闻综合", zh) if zh.startswith(ZJ_PLACES) and zh != "杭州综合" else zh
    zh = ALIAS.get(low) or ALIAS.get(zh.lower()) or zh
    if zh.startswith("CCTV") or zh in ("重温经典", "中国天气"):
        return zh, "央视"
    for cn, en in PROVINCES.items():
        if low in (f"{en.lower()} tv", f"{en.lower()} satellite tv", f"{en.lower()} tv chinese"):
            zh = cn + "卫视"
    for cn, en in {**PROVINCES, **CITIES}.items():
        if low.startswith(en.lower() + " ") and re.search(r"movie|film", low):
            zh = cn + "影视"
    base = re.sub(r"[-_]?(真?[48]K|UHD|超高清|\d{3,4}[PI])$", "", zh, flags=re.I)  # 同一频道的 4K 版合并比较
    base = ALIAS.get(base, base)
    if base in SATELLITE:
        zh = base
    if zh in SATELLITE:
        return zh, "卫视"
    if ("浙江" in group or zh.startswith(ZJ_PLACES)) and re.search(r"[\u4e00-\u9fff]", zh):
        return zh, "浙江"
    if MOVIE.search(zh) and (zh.startswith(tuple(PROVINCES) + tuple(CITIES)) or zh in ("东方影视", "西部电影")):
        return zh, "影视"
    # 其他中文频道：只收 iptv-org 收录的大陆频道，避免数量过多
    if re.search(r"\.cn(@|$)", tid):
        return n, "其他中文"
    return None


# ---------- 读取 ----------
def fetch(url, headers, timeout=MAX_START, limit=None, budget=20):
    start = time.time()
    data = bytearray()
    url = urllib.parse.quote(url, safe=":/?#[]@!$&'()*+,;=%~")  # 处理地址里的中文
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
        final = r.geturl()
        while limit is None or len(data) < limit:
            chunk = r.read(65536 if limit is None else min(65536, limit - len(data)))
            if not chunk:
                break
            data += chunk
            if time.time() - start > budget:
                if limit is None:
                    raise TimeoutError("下载超时")
                break
    return bytes(data), final, time.time() - start


def load(src):
    if src.startswith("http"):
        tries = [src, src]
        m = re.match(r"https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)", src)
        if m:  # GitHub 直连不稳时改走镜像
            tries = [src] + [f"https://{h}.jsdelivr.net/gh/{m[1]}/{m[2]}@{m[3]}/{m[4]}" for h in ("cdn", "gcore", "fastly")]
        cache = HERE / ".cache" / hashlib.md5(src.encode()).hexdigest()
        err = None
        for u in tries:
            try:
                raw = fetch(u, {"User-Agent": "Mozilla/5.0"}, timeout=15, budget=40)[0]
                if b"://" not in raw:
                    raise ValueError("内容不是播放列表")
                cache.parent.mkdir(exist_ok=True)
                cache.write_bytes(raw)
                break
            except Exception as e:
                err = e
        else:
            if not cache.exists():
                raise err
            print(f"下载失败，改用上次缓存  {src}", flush=True)
            raw = cache.read_bytes()
    else:
        raw = Path(src).expanduser().read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("gb18030", "replace")


def entry(name, url, group="", tid="", logo="", opts=(), ua="", ref="", src=""):
    headers = {"User-Agent": ua or UA}
    opts = list(opts)
    if ref:
        headers["Referer"] = ref
    for o in opts:
        m = re.match(r"#EXTVLCOPT:http-(user-agent|referrer)=(.*)", o)
        if m:
            headers["User-Agent" if m[1] == "user-agent" else "Referer"] = m[2]
    if ua and not any("http-user-agent" in o for o in opts):
        opts.append(f"#EXTVLCOPT:http-user-agent={ua}")
    if ref and not any("http-referrer" in o for o in opts):
        opts.append(f"#EXTVLCOPT:http-referrer={ref}")
    return {"name": name.strip(), "url": url.strip(), "group": group, "id": tid,
            "logo": logo if logo.startswith("http") else "", "opts": opts, "headers": headers, "src": src}


def parse(text, src=""):
    items = []
    if "#EXTINF" in text:
        cur = None
        for line in map(str.strip, text.splitlines()):
            if line.startswith("#EXTINF"):
                cur = [line]
            elif cur and line.startswith("#"):
                cur.append(line)
            elif cur and line:
                info = cur[0]
                a = {k: v1 or v2 for k, v1, v2 in re.findall(r'([\w-]+)=(?:"([^"]*)"|([^\s,"]+))', info)}
                m = re.match(r'#EXTINF:[^,"]*(?:"[^"]*"[^,"]*)*,(.*)', info)
                if m and "://" in line:
                    items.append(entry(m[1], line, a.get("group-title", ""), a.get("tvg-id", ""),
                                       a.get("tvg-logo", ""), cur[1:], a.get("http-user-agent", ""),
                                       a.get("http-referrer", ""), src))
                cur = None
    else:  # TXT 格式：频道名,地址
        group = ""
        for line in map(str.strip, text.splitlines()):
            if "," not in line:
                continue
            name, urls = line.split(",", 1)
            if "#genre#" in urls:
                group = name
                continue
            for u in re.split(r"#(?=[a-z]+://)", urls):
                u = u.split("$")[0]
                if "://" in u:
                    items.append(entry(name, u, group, src=src))
    return items


# ---------- 检测 ----------
def is_hls(data):
    return data.lstrip(b"\xef\xbb\xbf \r\n").startswith(b"#EXTM3U")


def reachable(ch):
    if not ch["url"].startswith("http"):
        ch["latency"] = 3.0
        ch["why"] = "不支持的协议"
        return ch["url"].startswith(("rtmp", "rtsp"))
    try:
        data, _, t = fetch(ch["url"], ch["headers"], limit=4096, budget=MAX_START)
        if not data or data[:200].lstrip().lower().startswith((b"<!doc", b"<html", b"{")):
            ch["why"] = "不是视频流"
            return False
        ch["latency"] = t
        return True
    except Exception as e:
        ch["why"] = f"无法连接: {e}"
        return False


def tier(ch):
    """把实测分辨率归到常见档位，1920x1080 和 1920x1088 视为同一档。"""
    px = ch.get("w", 0) * ch.get("h", 0)
    for name, least in ((4320, 24e6), (2160, 6e6), (1440, 3.2e6), (1080, 1.5e6), (720, 0.85e6),
                        (576, 0.38e6), (480, 0.28e6), (360, 0.2e6), (240, 1)):
        if px >= least:
            return name
    return 0


def band(ch):
    """码率粗分档，每翻一倍升一档；H.265/AV1 压缩效率更高，按 1.5 倍折算。"""
    mbps = ch.get("mbps") or 0
    if ch.get("codec") in ("hevc", "av1", "vp9"):
        mbps *= 1.5
    return sum(mbps >= x for x in (0.7, 1.4, 2.8, 5.6, 11))


def rank(ch):
    return (tier(ch), band(ch), ch.get("score", 0))


def net_args(ch, url):
    if not url.startswith("http"):
        return []
    args = ["-user_agent", ch["headers"]["User-Agent"]]
    if "Referer" in ch["headers"]:
        args += ["-headers", f"Referer: {ch['headers']['Referer']}\r\n"]
    return args


def probe(ch, body=None, url=None):
    """读取视频的真实分辨率和编码。"""
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-of", "json",
           "-show_entries", "stream=width,height,codec_name:format=bit_rate"]
    try:
        if body is not None:
            # 有些分片前面塞了图片头，跳到真正的 TS 数据
            if body[0] != 0x47:
                i = body.find(b"\x47", 0, 65536)
                while i >= 0 and not (body[i + 188:i + 189] == b"\x47" and body[i + 376:i + 377] == b"\x47"):
                    i = body.find(b"\x47", i + 1, 65536)
                if i > 0:
                    body = body[i:]
            p = subprocess.run(cmd + ["-i", "pipe:0"], input=body[:3_000_000], capture_output=True, timeout=10)
        else:
            p = subprocess.run(cmd + ["-rw_timeout", "8000000"] + net_args(ch, url) + ["-i", url],
                               capture_output=True, timeout=15)
        info = json.loads(p.stdout or b"{}")
        s = (info.get("streams") or [{}])[0]
        if s.get("width") and s.get("height"):
            ch.update(w=s["width"], h=s["height"], codec=s.get("codec_name", ""))
            return True
    except (subprocess.TimeoutExpired, ValueError):
        pass
    return False


def playlist(ch, url):
    data, url, _ = fetch(url, ch["headers"], limit=2_000_000, budget=12)
    text = data.decode("utf-8", "replace")
    if not is_hls(data):
        raise ValueError("不是 HLS 播放列表")
    return text, url


def variants(text, url):
    lines, out = text.splitlines(), []
    for i, l in enumerate(lines):
        if l.startswith("#EXT-X-STREAM-INF"):
            bw = re.search(r"[:,]BANDWIDTH=(\d+)", l)
            nxt = next((x.strip() for x in lines[i + 1:] if x.strip() and not x.startswith("#")), None)
            if nxt:
                out.append((int(bw[1]) if bw else 0, urllib.parse.urljoin(url, nxt)))
    return sorted(out, key=lambda v: -v[0])


def segment(ch, url, d, sample=None):
    """下载一个分片。返回 (数据, 耗时, 已下载部分对应的播放时长, 分片总大小)。
    sample 给定时只取开头一段；否则最多下 5MB，再按比例折算，避免大分片拖慢检测。"""
    start = time.time()
    url = urllib.parse.quote(url, safe=":/?#[]@!$&'()*+,;=%~")
    data = bytearray()
    cap = sample or 5_000_000
    with urllib.request.urlopen(urllib.request.Request(url, headers=ch["headers"]), timeout=8) as r:
        total = int(r.headers.get("Content-Length") or 0)
        while len(data) < cap or not (sample or total):
            chunk = r.read(65536)
            if not chunk:
                total = len(data)
                break
            data += chunk
            spent = time.time() - start
            if sample and spent > 6 and len(data) > 100_000:
                break
            if not sample:
                if total and spent > 5 and len(data) > 200_000:
                    break  # 已经下了 4 秒，足够估算速度
                if spent > max(10, d / MIN_RATIO + 2):
                    raise TimeoutError("下载超时")
    spent = time.time() - start
    if len(data) < 1000:
        raise ValueError("视频分片为空")
    total = max(total, len(data))
    return bytes(data), spent, d * len(data) / total, total


def media(text):
    if "#EXT-X-ENDLIST" in text:
        raise ValueError("不是直播")
    segs = re.findall(r"#EXTINF:\s*([\d.]+)[^\n]*\n(?:#[^\n]*\n)*([^#\s][^\r\n]*)", text)
    if not segs:
        raise ValueError("播放列表为空")
    return [(max(float(d), 0.5), s.strip()) for d, s in segs[-2:]][::-1]


def segments_speed(ch, text, url, full):
    dur = spent = size = 0.0
    for n, (d, s) in enumerate(media(text)):
        body, t, got, total = segment(ch, urllib.parse.urljoin(url, s), d)
        if n == 0 and not ch.get("w"):
            if not probe(ch, body=body):
                probe(ch, url=url)
        dur, spent, size = dur + got, spent + t, size + len(body)
        r = dur / max(spent, 0.01)
        if not full and (r < 0.8 or (dur >= 3 and r >= MIN_RATIO * 2)):
            break  # 初测结果很明确时只测一个分片
    ch["mbps"] = size * 8 / max(dur, 0.1) / 1e6
    return dur / max(spent, 0.01)


def survey(ch):
    """只取分片开头一小段，先弄清每个候选的清晰度。"""
    try:
        if ch["url"].startswith("http"):
            head, _, _ = fetch(ch["url"], ch["headers"], limit=1024, budget=MAX_START)
            ch["hls"] = is_hls(head)
            if ch["hls"]:
                text, url = playlist(ch, ch["url"])
                vs = variants(text, url)
                if vs:
                    text, url = playlist(ch, vs[0][1])
                d, s = media(text)[0]
                body, t, got, total = segment(ch, urllib.parse.urljoin(url, s), d, sample=400_000)
                ch["mbps"] = total * 8 / d / 1e6
                ch["guess"] = got / max(t, 0.01)
                if not probe(ch, body=body):
                    probe(ch, url=url)
                return True
        if probe(ch, url=ch["url"]):
            ch["guess"] = MIN_RATIO
            return True
        ch["why"] = "无法识别视频"
    except Exception as e:
        ch["why"] = f"失败: {e}"
    return False


def hls_speed(ch, full):
    """从最高画质开始测；多码率地址的最高档跟不上时，退到下一档。"""
    text, url = playlist(ch, ch["url"])
    vs = variants(text, url)
    ch["play"] = ch["probe_url"] = ch["url"]
    if not vs:
        return segments_speed(ch, text, url, full)
    can_drop = "TYPE=AUDIO" not in text
    start = ch.get("variant", 0)
    stop = min(len(vs), start + (3 if can_drop and not full else 1))
    ratio = 0.0
    for i in range(start, stop):
        if i != ch.get("variant", 0):
            for k in ("w", "h", "codec"):
                ch.pop(k, None)
        ch["variant"] = i
        sub, sub_url = playlist(ch, vs[i][1])
        ch["probe_url"] = vs[i][1]
        ch["play"] = vs[i][1] if i else ch["url"]  # 降档时固定用这一档，否则播放器仍会选最高档
        try:
            ratio = segments_speed(ch, sub, sub_url, full)
        except TimeoutError:
            if i + 1 >= stop:
                raise
            continue
        if ratio >= MIN_RATIO:
            break
    return ratio


def decode_check(ch):
    url = ch.get("probe_url") or ch["url"]
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "info", "-nostats", "-rw_timeout", "8000000"]
    cmd += net_args(ch, url)
    cmd += ["-i", url, "-frames:v", "50", "-map", "0:v:0", "-progress", "pipe:1", "-f", "null", "-"]
    start = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=25)
    frames = [int(x) for x in re.findall(r"^frame=(\d+)", p.stdout, re.M)]
    if not frames or max(frames) < 20:
        raise ValueError("无法解码视频")
    m = re.search(r"Video: (\w+).*?, (\d{2,5})x(\d{2,5})", p.stderr)
    if m:
        ch.update(codec=m[1], w=int(m[2]), h=int(m[3]))
    b = re.search(r"bitrate: (\d+) kb/s", p.stderr)
    if b and not ch.get("mbps"):
        ch["mbps"] = int(b[1]) / 1000
    return time.time() - start


HOSTS = defaultdict(lambda: threading.Semaphore(2))  # 同一台服务器最多同时测两路


def measure(ch, decode=True):
    with HOSTS[urllib.parse.urlsplit(ch["url"]).netloc]:
        try:
            ratio = None
            ch["slow"] = False
            if ch.get("hls"):
                ratio = hls_speed(ch, full=decode)
                if ratio < MIN_RATIO:
                    ch["why"], ch["slow"] = f"速度不足 ({ratio:.1f}x)", ratio >= 0.7
                    return False
            took = decode_check(ch) if decode or ratio is None else 0
            if ratio is None and took > 12:
                ch["why"] = "加载过慢"
                return False
            score = ratio if ratio is not None else MIN_RATIO
            ch["score"] = min(score, ch.get("score", score))  # 取两轮中较差的成绩
            ch["ratio"] = ch["score"] if ratio is not None else None
            ch["why"] = "通过"
            return True
        except subprocess.TimeoutExpired:
            ch["why"] = "加载超时"
        except TimeoutError as e:
            ch["why"], ch["slow"] = f"失败: {e}", True
        except Exception as e:
            ch["why"] = f"失败: {e}"
        return False


def run(fn, items, workers, label):
    ok = []
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(fn, c): c for c in items}
        for i, f in enumerate(cf.as_completed(futs), 1):
            if f.result():
                ok.append(futs[f])
            if i % 50 == 0 or i == len(items):
                print(f"{label}: {i}/{len(items)}，通过 {len(ok)}", flush=True)
    return ok


def choose(cands):
    """同一频道从最高清晰度档开始测，找到能流畅播放的就不再往下测。"""
    left = sorted(cands, key=lambda c: (tier(c), band(c), c["guess"]), reverse=True)
    while left:
        top = tier(left[0])
        group = [c for c in left if tier(c) == top]
        left = [c for c in left if tier(c) != top]
        passed = []
        for c in group:
            if len(passed) >= 2:
                c["why"] = "同频道已有更合适的源"
            elif measure(c, decode=False):
                if tier(c) < top and left:  # 多码率地址降了档，放回对应档位再比
                    left = sorted(left + [c], key=tier, reverse=True)
                else:
                    passed.append(c)
        for c in sorted(passed, key=rank, reverse=True):
            if measure(c):
                for o in passed + left:
                    if o is not c and o["why"] in ("通过", "未检测"):
                        o["why"] = "同频道已有更合适的源"
                return c
    return None


def second_chance(job):
    """多路并发会挤占带宽。比入选者更清晰、却因速度落选的候选，低并发下再测一次。"""
    best, cands = job
    floor = tier(best) if best else -1
    again = sorted((c for c in cands if c.get("slow") and tier(c) > floor), key=tier, reverse=True)[:2]
    for c in again:
        c.pop("score", None)
    better = choose(again) if again else None
    if better and best:
        best["why"] = "同频道已有更清晰的源"
    return better or best


def sort_key(c):
    g = GROUPS.index(c["cat"]) if c["cat"] in GROUPS else 0
    m = re.match(r"CCTV-(\d+)(\+)?(.*)", c["key"])
    if m:
        return (g, 0, int(m[1]) + (100 if m[3] == "K" else 0), m[2] or "", m[3])
    return (g, 1, 0, "", c["key"])


# ---------- 同步到 IPTVnator ----------
def app_item(c, logo, line):
    name = c["key"].replace('"', "")
    url = c.get("play") or c["url"]
    opts = [o for o in c["opts"] if o.startswith("#EXTVLCOPT")]
    info = f'#EXTINF:-1 tvg-id="{c["id"]}" tvg-name="{name}" tvg-logo="{logo}" group-title="{c["cat"]}",{name}'
    http = {"referrer": "", "user-agent": ""}
    for o in opts:
        m = re.match(r"#EXTVLCOPT:http-(user-agent|referrer)=(.*)", o)
        if m:
            http[m[1]] = m[2]
    return {"name": name, "tvg": {"id": c["id"], "name": name, "logo": logo, "url": "", "rec": "", "shift": ""},
            "group": {"title": c["cat"]}, "http": http, "url": url,
            "raw": "\r\n".join([info] + opts + [url]), "line": line,
            "catchup": {"type": "", "days": "", "source": ""}, "timeshift": "", "lang": "", "radio": "",
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, "iptv-filter/" + name))}


def sync_app(path, items, create):
    """把结果原地替换进 IPTVnator 里对应这个文件的播放列表，收藏按频道名跟着走。"""
    if not APP_DB.exists():
        return "未找到 IPTVnator 数据库，跳过同步"
    path = str(path.resolve())
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    stamp = int(time.time() * 1000)
    dump = lambda v: json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    db = sqlite3.connect(APP_DB, timeout=15, isolation_level=None)
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT p.id, p.name, p.favorites, p.recently_viewed, COALESCE(p.payload, s.payload) "
                         "FROM playlists p LEFT JOIN playlist_payloads s ON s.playlist_id = p.id "
                         "WHERE p.type = 'm3u-file' AND p.filePath = ?", (path,)).fetchone()
        if not row and not create:
            db.execute("ROLLBACK")
            return ""
        if row:
            pid, title, favs, recent, doc = row
            favs, recent, doc = json.loads(favs or "[]"), json.loads(recent or "[]"), json.loads(doc or "{}")
        else:
            pid, title, favs, recent = str(uuid.uuid4()), Path(path).stem, [], []
            doc = {"_id": pid, "filename": title, "title": title, "importDate": now, "lastUsage": now,
                   "filePath": path}
        old = (doc.get("playlist") or {}).get("items") or []
        by_key = {k: o for o in old for k in (o.get("id"), o.get("url")) if k}
        old_by_name = {o.get("name"): o for o in old}
        new = {i["name"]: dict(i) for i in items}
        for name, i in new.items():
            if old_by_name.get(name, {}).get("id"):
                i["id"] = old_by_name[name]["id"]
        kept_favs, carried = [], 0
        for f in favs:
            o = by_key.get(f) if isinstance(f, str) else None
            if o:
                if o["name"] not in new:  # 这次没测通的已收藏频道先留着，避免收藏丢失
                    new[o["name"]] = o
                    carried += 1
                f = new[o["name"]]["url"]
            if f not in kept_favs:
                kept_favs.append(f)
        for r in recent:
            o = by_key.get(r.get("url")) if isinstance(r, dict) else None
            if o and o["name"] in new:
                i = new[o["name"]]
                r.update(id=i["url"], url=i["url"], channel_id=i["id"])
        items = list(new.values())
        doc.update(count=len(items), favorites=kept_favs, autoRefresh=False, updateDate=stamp, updateState=0,
                   playlist={"header": {"attrs": {}, "raw": "#EXTM3U"}, "items": items})
        if recent:
            doc["recentlyViewed"] = recent
        if row:
            db.execute("UPDATE playlists SET count=?, favorites=?, recently_viewed=?, autoRefresh=0, "
                       "last_updated=?, update_date=?, payload=NULL WHERE id=?",
                       (len(items), dump(kept_favs), dump(recent) if recent else None, now, stamp, pid))
        else:
            db.execute("INSERT INTO playlists (id, name, type, filePath, autoRefresh, count, import_date, "
                       "last_updated, update_date, favorites, last_usage) VALUES (?,?,'m3u-file',?,0,?,?,?,?,'[]',?)",
                       (pid, title, path, len(items), now, now, stamp, now))
        db.execute("INSERT OR REPLACE INTO playlist_payloads (playlist_id, payload) VALUES (?,?)", (pid, dump(doc)))
        db.execute("COMMIT")
    except Exception:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        db.close()
    msg = f"已{'替换' if row else '导入'} IPTVnator 播放列表「{title}」（{len(items)} 个频道）"
    if carried:
        msg += f"，其中 {carried} 个已收藏频道本次未测通，暂时沿用旧地址"
    if subprocess.run(["pgrep", "-f", "iptvnator.bin"], capture_output=True).returncode == 0:
        msg += "。IPTVnator 正在运行，重新打开后生效"
    return msg


def fmt(sec):
    sec = round(sec)
    return f"{sec // 60} 分 {sec % 60} 秒" if sec >= 60 else f"{sec} 秒"


def main():
    ap = argparse.ArgumentParser(description="合并并筛选直播源，每个频道保留能流畅播放的最清晰的一个")
    ap.add_argument("sources", nargs="*", help="M3U/TXT 地址或文件，留空则读取 sources.txt")
    ap.add_argument("-o", "--output", help="输出文件")
    ap.add_argument("--all", action="store_true", help="不按频道类型筛选，检测全部频道")
    ap.add_argument("--import", dest="imp", action="store_true", help="自定义输出也导入 IPTVnator")
    ap.add_argument("--no-sync", action="store_true", help="只生成文件，不同步到 IPTVnator")
    args = ap.parse_args()
    if args.sources and not args.output:
        ap.error("指定了源时请用 -o 指定输出文件，例如 -o 新源.m3u")
    out = Path(args.output).expanduser() if args.output else DEFAULT_OUT
    srcs = args.sources or [l.strip() for l in SOURCES.read_text(encoding="utf-8").splitlines()
                            if l.strip() and not l.strip().startswith("#")]
    began = clock = time.time()
    stages = []

    def lap(label):
        nonlocal clock
        stages.append(f"{label} {fmt(time.time() - clock)}")
        clock = time.time()

    def get(s):
        try:
            r = parse(load(s), s)
            print(f"读取 {len(r):5d} 条  {s}", flush=True)
            return r
        except Exception as e:
            print(f"跳过（读取失败 {e}）  {s}", flush=True)
            return []

    with cf.ThreadPoolExecutor(6) as ex:
        items = [c for r in ex.map(get, srcs) for c in r]

    v6, seen, picked, logos = has_ipv6(), set(), [], {}
    for c in items:
        res = (clean(c["name"]), c["group"] or "其他") if args.all else classify(c)
        if not res:
            continue
        c["key"], c["cat"] = res
        if c["logo"]:
            logos.setdefault(c["key"], c["logo"])
        if c["url"] in seen or (not v6 and "://[" in c["url"]):
            continue
        seen.add(c["url"])
        c["why"] = "未检测"
        picked.append(c)
    print(f"共 {len(items)} 条，符合条件 {len(picked)} 条，涉及 {len({c['key'] for c in picked})} 个频道", flush=True)
    lap("读取源")

    alive = defaultdict(list)
    for c in run(reachable, picked, 32, "连通性检测"):
        alive[c["key"]].append(c)
    lap("连通性检测")
    todo = []
    for cands in alive.values():
        cands.sort(key=lambda c: c["latency"])
        todo += cands[:MAX_PER_CHANNEL]
        for c in cands[MAX_PER_CHANNEL:]:
            c["why"] = "候选过多，未测速"
    random.shuffle(todo)  # 打散，避免同时压同一台服务器

    by = defaultdict(list)
    for c in run(survey, todo, 16, "识别清晰度"):
        by[c["key"]].append(c)
    lap("识别清晰度")

    groups = list(by.values())
    print(f"按清晰度从高到低测速并验证解码，共 {len(groups)} 个频道…", flush=True)
    with cf.ThreadPoolExecutor(6) as ex:
        best = list(ex.map(choose, groups))
    lap("测速与解码")
    print("低并发补测因速度落选的高清候选…", flush=True)
    with cf.ThreadPoolExecutor(3) as ex:
        best = list(ex.map(second_chance, zip(best, groups)))
    kept = sorted((c for c in best if c), key=sort_key)
    lap("补测")
    if not kept:
        sys.exit("没有频道通过检测，未覆盖原有列表。请检查网络。")

    lines, app = ["#EXTM3U"], []
    for c in kept:
        it = app_item(c, logos.get(c["key"], ""), len(lines) + 1)
        app.append(it)
        lines += it["raw"].split("\r\n")
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(out)
    with out.with_suffix(".csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["频道", "分组", "结果", "分辨率", "码率(Mbps)", "编码", "速度倍率", "地址", "来源"])
        for c in kept + [c for c in picked if c["why"] != "通过"]:
            w.writerow([c["key"], c["cat"], " ".join(c["why"].split()), f"{c['w']}x{c['h']}" if c.get("w") else "",
                        f"{c['mbps']:.1f}" if c.get("mbps") else "", c.get("codec", ""),
                        f"{c['ratio']:.1f}" if c.get("ratio") else "", c.get("play") or c["url"], c["src"]])
    print(f"完成：保留 {len(kept)} 个频道 -> {out}")
    for g in GROUPS:
        n = sum(c["cat"] == g for c in kept)
        if n:
            print(f"  {g}: {n}")
    tiers = Counter(tier(c) for c in kept)
    print("  清晰度: " + "，".join(f"{t}p×{tiers[t]}" for t in sorted(tiers, reverse=True)))

    if not args.no_sync:
        try:
            msg = sync_app(out, app, create=args.imp or out.resolve() == DEFAULT_OUT)
        except Exception as e:
            msg = f"同步到 IPTVnator 失败（文件已生成）: {e}"
        if msg:
            print(msg)
    lap("写入与替换")
    total = fmt(time.time() - began)
    print(f"总耗时 {total}（{'，'.join(stages)}）")
    with TIME_LOG.open("a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(began))}  {out.name}  "
                f"检测 {len(picked)} 条，保留 {len(kept)} 个，总耗时 {total}（{'，'.join(stages)}）\n")


if __name__ == "__main__":
    main()
