#!/usr/bin/env python3
"""
AstrBot v4 短视频解析插件 v0.3.34
"""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import json
import os
import re
import shutil
import struct
import subprocess
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import File, Image, Node, Nodes, Plain, Video
from astrbot.api.star import Context, Star

from .douyin_native import parse_douyin_native
from .download_core import download_video_to_file as _download_video_core

# ---- 平台定义 ----

# 每个平台: (配置键名, 中文名称, 域名正则列表)
PLATFORM_CONFIGS: List[Tuple[str, str, List[str]]] = [
    ("douyin", "抖音", [r"v\.douyin\.com", r"www\.iesdouyin\.com", r"www\.douyin\.com"]),
    ("channels", "视频号", [r"weixin\.qq\.com", r"channels\.weixin\.qq\.com"]),
    ("tiktok", "TikTok", [r"vm\.tiktok\.com", r"www\.tiktok\.com"]),
    ("kuaishou", "快手", [r"v\.kuaishou\.com"]),
    ("bilibili", "B站", [r"www\.bilibili\.com", r"bilibili\.com", r"b23\.tv", r"bili2233\.cn", r"bili22\.cn", r"bili23\.cn"]),
    ("xiaohongshu", "小红书", [r"www\.xiaohongshu\.com", r"xhslink\.com", r"xhslink\.cn"]),
    ("weibo", "微博", [r"weibo\.com"]),
    ("xigua", "西瓜视频", [r"v\.ixigua\.com"]),
    ("weishi", "微视", [r"isee\.weishi\.qq\.com"]),
    ("pipixia", "皮皮虾", [r"h5\.pipix\.com"]),
    ("pipigx", "皮皮搞笑", [r"h5\.pipigx\.com", r"share\.xiaochuankeji\.cn"]),
    ("huoshan", "火山小视频", [r"share\.huoshan\.com"]),
    ("pear", "梨视频", [r"www\.pearvideo\.com"]),
    ("haokan", "好看视频", [r"xspshare\.baidu\.com", r"haokan\.baidu\.com", r"haokan\.hao123\.com"]),
    ("huya", "虎牙", [r"v\.huya\.com"]),
    ("acfun", "AcFun", [r"www\.acfun\.cn"]),
    ("meipai", "美拍", [r"meipai\.com"]),
    ("doupai", "逗拍", [r"doupai\.cc"]),
    ("quanminkge", "全民K歌", [r"kg\.qq\.com"]),
    ("sixroom", "6间房", [r"6\.cn"]),
    ("xinpianchang", "新片场", [r"xinpianchang\.com"]),
    ("twitter", "Twitter/X", [r"x\.com", r"twitter\.com", r"t\.co"]),
    ("zuiyou", "最右", [r"izuiyou\.com"]),
    ("cctv", "央视网", [r"tv\.cctv\.com", r"cctv\.com"]),
    ("sohu", "搜狐视频", [r"tv\.sohu\.com"]),
    ("tencent_video", "腾讯视频", [r"v\.qq\.com"]),
    ("lvzhou", "绿洲", [r"weibo\.cn"]),
    ("duxiao", "度小视", [r"quanmin\.baidu\.com"]),
]

# 构建综合正则（用于从消息中提取分享链接）
# 域名前后加边界断言，避免 "t.contact.lua"、"amritabot.com" 这类文本
# 因包含 "t.co" 子串而被误提取成 https://t.com/ 的假链接
_ALL_DOMAIN_PATTERNS = "|".join(
    domain for _, _, domains in PLATFORM_CONFIGS for domain in domains
)
VIDEO_SHARE_URL_REGEX = re.compile(
    rf"(?<![\w.-])(https?://)?({_ALL_DOMAIN_PATTERNS})(?![\w.-])(\S*)"
)

# 构建域名（字面量） → 平台键名的快速查找表
# 键为还原转义后的字面域名（如 "www\.bilibili\.com" -> "www.bilibili.com"）
_DOMAIN_TO_PLATFORM: Dict[str, str] = {}
for _key, _name, _domains in PLATFORM_CONFIGS:
    for _domain in _domains:
        _DOMAIN_TO_PLATFORM[_domain.replace("\\.", ".")] = _key

def get_platform_for_url(url: str) -> Optional[str]:
    """根据 URL 主机名判断属于哪个平台（精确主机名匹配，避免子串误判）。"""
    from urllib.parse import urlparse
    try:
        host = urlparse(url).netloc
    except Exception:
        return None
    # 去掉 userinfo 与端口，取纯主机名
    host = host.rsplit("@", 1)[-1].split(":")[0].strip().rstrip(".").lower()
    if not host:
        return None
    for domain, platform_key in _DOMAIN_TO_PLATFORM.items():
        if host == domain or host.endswith("." + domain):
            return platform_key
    return None


_BILI_SHORT_HOSTS = ("b23.tv", "bili2233.cn", "bili22.cn", "bili23.cn")


def _is_bilibili_short_url(url: str) -> bool:
    """是否为 B 站短链域名（看不到目标，需要先跳转）。"""
    from urllib.parse import urlparse as _urlparse
    try:
        host = (_urlparse(url).netloc.rsplit("@", 1)[-1].split(":")[0] or "").lower()
    except Exception:
        return False
    return any(host == h or host.endswith("." + h) for h in _BILI_SHORT_HOSTS)


def _is_bilibili_video_url(url: str) -> bool:
    """检查是否为B站视频链接（/video/BVxxx、/video/avxxx，或任意 B 站短链域名）"""
    from urllib.parse import urlparse as _urlparse
    try:
        _host = (_urlparse(url).netloc.rsplit("@", 1)[-1].split(":")[0] or "").lower()
    except Exception:
        _host = ""
    if any(_host == h or _host.endswith("." + h) for h in _BILI_SHORT_HOSTS):
        return True
    from urllib.parse import urlparse
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if "bilibili.com" not in parsed.netloc:
        return False
    path = parsed.path.strip("/")
    parts = path.split("/")
    if len(parts) >= 2 and parts[0] == "video":
        return parts[1].startswith("BV") or parts[1].startswith("av")
    return False


_TWITTER_STATUS_PATH_REGEX = re.compile(r"^/(i|[\w.-]+)/status/\d+")

def _is_twitter_video_url(url: str) -> bool:
    """检查是否为可解析的推特链接：x.com/twitter.com 的 /用户/status/数字
    （含无用户名的 /i/status/ 形式），或主机本身就是 t.co 的短链。"""
    from urllib.parse import urlparse
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    host = parsed.netloc.rsplit("@", 1)[-1].split(":")[0].strip().rstrip(".").lower()
    if host == "t.co" or host.endswith(".t.co"):
        return True
    is_twitter_host = (
        host == "x.com" or host.endswith(".x.com")
        or host == "twitter.com" or host.endswith(".twitter.com")
    )
    if not is_twitter_host:
        return False
    return bool(_TWITTER_STATUS_PATH_REGEX.match(parsed.path or "/"))

def is_platform_enabled(config: AstrBotConfig, platform_key: str) -> bool:
    """检查某个平台是否在配置中开启。"""
    config_key = f"platform_{platform_key}"
    return bool(config.get(config_key, True))

def get_platform_name(platform_key: str) -> str:
    """根据平台键名获取中文名称。"""
    for key, name, _ in PLATFORM_CONFIGS:
        if key == platform_key:
            return name
    return platform_key

# ---- 删除视频检测关键词 ----

VIDEO_DELETED_KEYWORDS = [
    "删除", "不存在", "已失效", "not found", "deleted",
    "已下架", "已过期", "无法查看", "已隐藏", "已屏蔽",
    "作品不见了", "内容不存在", "视频不见了", "找不到",
    "gone", "removed", "unavailable", "no longer",
]

def is_video_deleted_error(error_msg: str) -> bool:
    """判断解析错误是否为视频已删除。"""
    msg_lower = error_msg.lower()
    for keyword in VIDEO_DELETED_KEYWORDS:
        if keyword.lower() in msg_lower:
            return True
    return False


def is_douyin_login_expired_error(error_msg: str) -> bool:
    """判断解析错误是否为抖音登录态失效（需要重新扫码登录）。"""
    msg = str(error_msg or "")
    return any(kw in msg for kw in DOUYIN_LOGIN_EXPIRED_KEYWORDS)

# ---- 默认配置 ----

DEFAULT_PARSER_API_BASE_URL = "http://192.168.5.116:8000"
DEFAULT_VIDEO_MAX_SIZE_MB = 50
DEFAULT_TIMEOUT_MS = 15000
# 解析请求专用超时：抖音风控触发兜底解析较慢（可达 20-60 秒），独立放宽
DEFAULT_PARSE_TIMEOUT_MS = 60000
DEFAULT_UNTITLED_TITLE = "未命名"
DEFAULT_UNKNOWN_AUTHOR = "未知作者"
DEFAULT_VIDEO_DELETED_MESSAGE = "该视频已被邪恶势力处理！！！"
DEFAULT_VIDEO_SENDING_MESSAGE = "视频解析成功，正在发送视频..."
DEFAULT_LOGIN_POLL_TIMEOUT = 300
DEFAULT_LOGIN_POLL_INTERVAL = 3

# NapCat 合并转发（伪造转发）里视频上传的硬上限（字节），超过则改用「文件」节点绕开
NAPCAT_FORWARD_VIDEO_MAX_BYTES = 100 * 1024 * 1024
# QQ 群视频约 15 分钟硬上限，超过后消息能发出但点开提示「资源已过期」，留 1 分钟余量
QQ_PLAYABLE_MAX_VIDEO_SECONDS = 14 * 60

# 视频分片下载：文件 >= SEG_MIN_FILE_BYTES 且 CDN 支持 Range 时并发分片，
# 片数按实际大小自动推导（每片约 SEG_TARGET_BYTES，封顶 SEG_MAX_WORKERS）
SEG_MIN_FILE_BYTES = 4 * 1024 * 1024
SEG_TARGET_BYTES = 4 * 1024 * 1024
SEG_MAX_WORKERS = 8
# 分片超时按最慢 1MB/s 估算，避免大分片被用户配置的短超时误杀
SEG_MIN_SPEED_BPS = 1024 * 1024

# 抖音登录接口路径（相对 parser_api_base_url）
DOUYIN_LOGIN_QRCODE_PATH = "/douyin/login/qrcode"
DOUYIN_LOGIN_STATUS_PATH = "/douyin/login/status"
DOUYIN_LOGIN_CANCEL_PATH = "/douyin/login/cancel"
DOUYIN_LOGIN_LOGGED_IN_PATH = "/douyin/login/logged_in"

# 抖音登录态失效的反应：后端兜底失败时若检测到无登录态，
# 会在 msg 里带回这些关键词，插件据此提示用户重新扫码登录。
DOUYIN_LOGIN_EXPIRED_KEYWORDS = (
    "登录态已失效",
    "登录态失效",
    "重新扫描二维码登录",
    "重新扫码登录",
)

# 群聊黑白名单配置文件（存放于插件数据目录）
GROUP_FILTER_FILENAME = "group_filter.json"

# QQ 官方机器人独立设置配置文件（存放于插件数据目录）
QQ_OFFICIAL_SETTINGS_FILENAME = "qq_official_settings.json"

# 功能设置配置文件（存放于插件数据目录）
FEATURE_SETTINGS_FILENAME = "feature_settings.json"

# QQ 官方机器人平台名（官方 API 不支持合并转发，走独立逐条发送逻辑）
QQ_OFFICIAL_PLATFORM_NAMES = {"qq_official", "qq_official_webhook"}

IMG_DOWNLOAD_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/135.0.0.0 Safari/537.36"
    ),
    "Accept": "image/webp,image/*,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

IMG_REFERER_HEADERS = {
    **IMG_DOWNLOAD_HEADERS,
    "Referer": "https://www.douyin.com/",
}

VIDEO_HEADERS = {
    "User-Agent": IMG_DOWNLOAD_HEADERS["User-Agent"],
    "Accept": "*/*",
    "Accept-Encoding": "identity",
}

VIDEO_REFERER_HEADERS = {
    **VIDEO_HEADERS,
    "Referer": "https://www.douyin.com/",
}

# 需要防盗链 Referer 的 CDN 域名（抖音系，与后端 web.py 映射保持一致）
ANTI_LEECH_DOMAINS = {
    "douyinpic.com", "douyinvod.com", "douyin.com",
    "iesdouyin.com", "douyinstatic.com", "amemv.com",
    "zjcdn.com", "pstatp.com", "byteimg.com", "bytecdn.cn",
    "snssdk.com", "muscdn.com", "ixigua.com",
}

# ---- 工具函数 ----

def request_json(url: str, *, timeout_ms: int) -> Tuple[Any, int]:
    try:
        with urllib.request.urlopen(url, timeout=timeout_ms / 1000.0) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            status_code = int(getattr(resp, "status", 200))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"request failed: {exc}") from exc
    return json.loads(body), status_code

def _needs_referer(url: str) -> bool:
    """判断 URL 是否需要防盗链 Referer 头。"""
    try:
        host = urllib.parse.urlparse(url).hostname or ""
    except Exception:
        return False
    for domain in ANTI_LEECH_DOMAINS:
        if host == domain or host.endswith("." + domain):
            return True
    return False

def download_image_bytes(url: str, timeout_ms: int) -> bytes:
    """下载图片，对抖音等 CDN 自动带 Referer 防 403。"""
    headers = IMG_REFERER_HEADERS if _needs_referer(url) else IMG_DOWNLOAD_HEADERS
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout_ms / 1000.0) as resp:
        return resp.read()

def image_url_to_base64(url: str, timeout_ms: int) -> str:
    """将图片 URL 下载并转为 base64 data URI。"""
    data = download_image_bytes(url, timeout_ms)
    content_type = "image/webp" if ".webp" in url.lower() else "image/jpeg"
    return f"data:{content_type};base64,{base64.b64encode(data).decode()}"

def regexp_match_url_from_string(text: str) -> Optional[str]:
    match = VIDEO_SHARE_URL_REGEX.search(text)
    if match is None:
        return None
    value = match.group(0)
    # JSON 卡片里的链接常带转义斜杠（https:\/\/…），先统一还原
    value = value.replace("\\/", "/").replace("\\u0026", "&")
    if "b23.tv" in value:
        value = value.split("?", 1)[0]
    if not value.startswith("http"):
        value = f"https://{value}"
    return _clean_extracted_url(value)

def extract_url_from_event_text(event: AstrMessageEvent) -> Optional[str]:
    # 纯文本只按平台域名匹配；不认识的链接不做跳转探测（避免误触发与多余请求）
    return regexp_match_url_from_string(event.get_message_str() or "")

def _seg_type_name(seg: Any) -> str:
    """取消息段的类型名，兼容 dict / ComponentType 枚举 / 大小写差异。"""
    raw = None
    if isinstance(seg, dict):
        raw = seg.get("type")
    else:
        raw = getattr(seg, "type", None)
    if raw is None:
        raw = type(seg).__name__
    if hasattr(raw, "value"):
        raw = raw.value
    name = str(raw).strip()
    if "." in name:
        name = name.rsplit(".", 1)[-1]
    return name.strip("<> '\"").lower()


def _iter_event_segments(event: AstrMessageEvent):
    """遍历事件里的消息段：兼容 event 属性与 message_obj.message（AstrBot v4）。"""
    chains: List[Any] = []
    for attr in ("message_chain", "messages", "message"):
        chain = getattr(event, attr, None)
        if isinstance(chain, list):
            chains.append(chain)
    msg_obj = getattr(event, "message_obj", None)
    if msg_obj is not None:
        for attr in ("message", "messages", "message_chain"):
            chain = getattr(msg_obj, attr, None)
            if isinstance(chain, list):
                chains.append(chain)
    for chain in chains:
        for seg in chain:
            yield seg


def _raw_message_text(event: AstrMessageEvent) -> str:
    raw = getattr(event, "raw_message", None)
    if not raw:
        msg_obj = getattr(event, "message_obj", None)
        raw = getattr(msg_obj, "raw_message", None) if msg_obj is not None else None
    return str(raw or "")


_REPLY_SEG_TYPES = ("reply", "quote")
_FORWARD_SEG_TYPES = ("forward", "node", "nodes", "node_list")


def _is_reply_or_quote_event(event: AstrMessageEvent) -> bool:
    """检测消息是否包含引用/回复段（QQ Reply / Forward 等，含 AstrBot v4 结构）。"""
    for seg in _iter_event_segments(event):
        name = _seg_type_name(seg)
        if name in _REPLY_SEG_TYPES or name in _FORWARD_SEG_TYPES:
            return True
        if type(seg).__name__.lower() in ("reply", "forward", "nodes", "node"):
            return True
    for attr in ("reply", "reply_id", "quote_message"):
        if getattr(event, attr, None):
            return True
    raw = _raw_message_text(event)
    if "[CQ:reply," in raw or "[CQ:forward," in raw:
        return True
    return False


def _is_forward_event(event: AstrMessageEvent) -> bool:
    """检测是否为合并转发消息（群聊聊天记录），整体跳过避免二次解析。"""
    if str(getattr(event, "message_type", "") or "").lower() in ("forward", "node", "node_list"):
        return True
    if getattr(event, "node_list", None):
        return True
    for seg in _iter_event_segments(event):
        if type(seg).__name__.lower() in ("forward", "nodes", "node"):
            return True
        if _seg_type_name(seg) in _FORWARD_SEG_TYPES:
            return True
    if "[CQ:forward," in _raw_message_text(event):
        return True
    return False


def _collect_event_texts(event: AstrMessageEvent) -> List[str]:
    """把事件里可能含链接的文本块都收出来（含卡片 JSON 序列化结果）。"""
    candidates: List[str] = []
    msg_obj = getattr(event, "message_obj", None)
    if msg_obj is not None:
        try:
            candidates.append(json.dumps(msg_obj, default=str, ensure_ascii=False))
        except Exception:
            candidates.append(str(msg_obj))
    for attr in ("message_chain", "messages", "message"):
        chain = getattr(event, attr, None)
        if isinstance(chain, list):
            try:
                candidates.append(json.dumps(chain, default=str, ensure_ascii=False))
            except Exception:
                candidates.append(str(chain))
    if msg_obj is not None:
        for sub_attr in ("message", "messages", "message_chain", "data"):
            sub = getattr(msg_obj, sub_attr, None)
            if isinstance(sub, (list, dict)):
                try:
                    candidates.append(json.dumps(sub, default=str, ensure_ascii=False))
                except Exception:
                    candidates.append(str(sub))
    raw_msg = getattr(event, "raw_message", None) or getattr(event, "raw", None)
    if not raw_msg and msg_obj is not None:
        raw_msg = getattr(msg_obj, "raw_message", None)
    if raw_msg:
        candidates.append(str(raw_msg))
    return candidates


def extract_url_from_json_segments(event: AstrMessageEvent) -> Optional[str]:
    # 如果是引用/回复消息，只搜索当前消息的纯文本，不搜索引用消息内容
    if _is_reply_or_quote_event(event):
        return regexp_match_url_from_string(event.get_message_str() or "")

    candidates: List[str] = _collect_event_texts(event)
    for text in candidates:
        url = regexp_match_url_from_string(text)
        if url:
            return url
    return None


def _log_json_component_shape(event: AstrMessageEvent) -> None:
    """消息里带 Json 卡片却没提取到链接时，打印结构，便于后续适配新卡片类型。"""
    try:
        chain = getattr(event, "message_chain", None) or getattr(event, "messages", None)
        if not isinstance(chain, list):
            return
        for seg in chain:
            seg_type = ""
            data = None
            if isinstance(seg, dict):
                seg_type = str(seg.get("type") or "")
                data = seg.get("data")
            else:
                seg_type = str(getattr(seg, "type", "") or "")
                data = getattr(seg, "data", None)
            if seg_type.lower() not in ("json", "xml", "card"):
                continue
            shape = ""
            if isinstance(data, dict):
                shape = f"keys={list(data)[:10]} len={len(json.dumps(data, default=str))}"
            else:
                shape = f"type={type(data).__name__} len={len(str(data or ''))}"
            sample = str(data)[:300].replace("\n", " ")
            logger.warning(f"video_parser card without url: {seg_type} {shape} sample={sample}")
    except Exception as exc:  # noqa: BLE001 - 诊断失败不影响主流程
        logger.warning(f"video_parser card shape log failed: {exc}")


def _host_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except Exception:
        return ""


def _host_is_blocked(host: str) -> bool:
    """解析到内网/回环地址的主机一律不跟，避免被卡片里的链接当跳板。"""
    import ipaddress
    import socket
    if not host:
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return True
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return True
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            return True
    return False


def _unescape_text(text: str) -> str:
    return (text.replace("\\/", "/").replace("\\u0026", "&")
                .replace("&amp;", "&"))


# 短链探测专用线程池：与下载/解析隔离，避免慢探测挤占其它 I/O
_PROBE_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="shortlink-probe"
)

_SHORTLINK_CACHE: Dict[str, Tuple[float, Optional[str]]] = {}
_SHORTLINK_LAST: Dict[str, float] = {}
_SHORTLINK_TTL = 600.0      # 同一地址 10 分钟内复用结果
_SHORTLINK_INTERVAL = 60.0  # 同一会话每分钟最多探测一次


def _shortlink_cache_get(url: str) -> Tuple[bool, Optional[str]]:
    item = _SHORTLINK_CACHE.get(url)
    if item and time.time() - item[0] < _SHORTLINK_TTL:
        return True, item[1]
    return False, None


def _shortlink_cache_set(url: str, value: Optional[str]) -> None:
    if len(_SHORTLINK_CACHE) > 200:
        _SHORTLINK_CACHE.clear()
    _SHORTLINK_CACHE[url] = (time.time(), value)


def _shortlink_rate_ok(ctx: str) -> bool:
    now = time.time()
    if now - _SHORTLINK_LAST.get(ctx, 0.0) < _SHORTLINK_INTERVAL:
        return False
    _SHORTLINK_LAST[ctx] = now
    if len(_SHORTLINK_LAST) > 1024:
        cutoff = now - _SHORTLINK_INTERVAL
        for key, ts in list(_SHORTLINK_LAST.items()):
            if ts <= cutoff:
                _SHORTLINK_LAST.pop(key, None)
        while len(_SHORTLINK_LAST) > 1024:
            _SHORTLINK_LAST.pop(next(iter(_SHORTLINK_LAST)))
    return True


_ANY_URL_RE = re.compile(r'https?://[^\s"\'<>\\)\]]+')


_BAD_URL_HINTS = ("passport.", "/visitor", "/sorry", "/login", "login.", "/signin")


def _looks_like_content(url: str) -> bool:
    low = url.lower()
    return not any(h in low for h in _BAD_URL_HINTS)


def _is_canonical_bilibili_video(url: str) -> bool:
    """严格判定：必须是 bilibili.com 域下的 /video/BV… 或 /video/av…（短链不算）。"""
    from urllib.parse import urlparse as _urlparse
    try:
        parsed = _urlparse(url)
    except Exception:
        return False
    host = (parsed.netloc.rsplit("@", 1)[-1].split(":")[0] or "").lower()
    if not (host == "bilibili.com" or host.endswith(".bilibili.com")):
        return False
    parts = parsed.path.strip("/").split("/")
    return len(parts) >= 2 and parts[0] == "video" and (
        parts[1].startswith("BV") or parts[1].startswith("av")
    )


def _platform_url_ok(url: str) -> bool:
    """落点是否为可解析的平台内容（B站要求具体视频页，短链不算）。"""
    platform = get_platform_for_url(url)
    if not platform or not _looks_like_content(url):
        return False
    if platform == "bilibili":
        return _is_canonical_bilibili_video(url)
    if platform == "twitter":
        return _is_twitter_video_url(url)
    return True


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """短链逐跳跟随，确保每个跳转目标请求前都经过安全检查。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler)
_REDIRECT_CODES = {301, 302, 303, 307, 308}


def resolve_short_link(url: str, timeout: float = 4.0, max_hops: int = 4, ctx: str = "",
                       force: bool = False, rate_limited: bool = True) -> Optional[str]:
    """跟随跳转直到落在"可解析的平台内容页"；否则返回 None。

    - force=True：即使是已知平台域名（如 bili2233.cn 短链）也强制跳转，拿到真实落点；
    - rate_limited=True：同一会话每分钟最多探测一次，防刷；
    - 结果（成功/失败）缓存 10 分钟，避免重复探测。
    """
    cache_key = ("force:" if force else "") + url
    cached, value = _shortlink_cache_get(cache_key)
    if cached:
        return value
    if rate_limited and ctx and not _shortlink_rate_ok(ctx):
        logger.info(f"video_parser shortlink probe skipped by rate limit: {url}")
        return None
    if not force and get_platform_for_url(url):
        return url

    current = url
    for _ in range(max_hops):
        if _host_is_blocked(_host_of(current)):
            _shortlink_cache_set(cache_key, None)
            return None
        try:
            req = urllib.request.Request(
                current,
                headers={"User-Agent": IMG_DOWNLOAD_HEADERS["User-Agent"], "Accept": "*/*"},
            )
            try:
                with _NO_REDIRECT_OPENER.open(req, timeout=timeout) as resp:
                    final = resp.geturl() or current
                    status = int(getattr(resp, "status", 200))
                    location = resp.headers.get("Location")
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                location = exc.headers.get("Location")
                exc.close()
                if status not in _REDIRECT_CODES or not location:
                    raise
                final = urllib.parse.urljoin(current, location)
        except Exception as exc:
            logger.info(f"video_parser shortlink resolve failed: {type(exc).__name__} {url}")
            _shortlink_cache_set(cache_key, None)
            return None

        # 检查重定向目标后才发下一跳请求，避免自动重定向触达内网。
        if _host_is_blocked(_host_of(final)):
            logger.warning(f"video_parser blocked private shortlink redirect: {url} -> {final}")
            _shortlink_cache_set(cache_key, None)
            return None
        if _platform_url_ok(final):
            logger.info(f"video_parser shortlink resolved: {url} -> {final}")
            _shortlink_cache_set(cache_key, final)
            return final
        if final == current:
            logger.info(f"video_parser shortlink dead end: {url} -> {final}")
            _shortlink_cache_set(cache_key, None)
            return None
        current = final
    _shortlink_cache_set(cache_key, None)
    return None


_URL_TAIL_JUNK = "\"',;，。)）】」》>]}\n\t "


def _clean_extracted_url(url: str) -> str:
    """去掉从 JSON/文本里带出来的尾部标点，例如 b23.tv/xxx', 。"""
    if not url:
        return url
    cleaned = url.strip()
    while cleaned and cleaned[-1] in _URL_TAIL_JUNK:
        cleaned = cleaned[:-1]
    return cleaned


async def resolve_short_link_async(
    url: str,
    timeout: float = 4.0,
    max_hops: int = 4,
    ctx: str = "",
    force: bool = False,
    rate_limited: bool = True,
) -> Optional[str]:
    """异步版短链跟随：真正的阻塞请求丢进专用线程池，不占事件循环。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        _PROBE_EXECUTOR,
        lambda: resolve_short_link(
            url,
            timeout=timeout,
            max_hops=max_hops,
            ctx=ctx,
            force=force,
            rate_limited=rate_limited,
        ),
    )


def extract_any_platform_url(text: str) -> Optional[str]:
    """从文本里找受支持平台的**直链**（纯本地判断，不发任何网络请求）。"""
    if not text:
        return None
    cleaned = _unescape_text(text)
    for m in _ANY_URL_RE.finditer(cleaned):
        u = _clean_extracted_url(m.group(0))
        if u and _platform_url_ok(u):
            return u
    return None


async def extract_generic_url_async(event: AstrMessageEvent, ctx: str = "",
                                    max_probe: int = 3) -> Optional[str]:
    """卡片里的陌生短链：异步跟随一次，落在受支持平台内容页才算数。"""
    if _is_reply_or_quote_event(event):
        return None
    texts = _collect_event_texts(event)
    seen: set = set()
    probed = 0
    for text in texts:
        cleaned = _unescape_text(text)
        for m in _ANY_URL_RE.finditer(cleaned):
            u = _clean_extracted_url(m.group(0))
            if not u or u in seen:
                continue
            seen.add(u)
            if _platform_url_ok(u):
                return u
            if probed >= max_probe:
                continue
            probed += 1
            resolved = await resolve_short_link_async(u, ctx=ctx, force=True)
            if resolved and _platform_url_ok(resolved):
                logger.info(f"video_parser URL from generic resolve: {resolved}")
                return resolved
    return None


def parse_remote_file_size_from_headers(headers: Mapping[str, str]) -> int | None:
    content_range = str(headers.get("Content-Range") or "").strip()
    if content_range:
        match = re.search(r"/(\d+)\s*$", content_range)
        if match:
            return int(match.group(1))
    content_length = str(headers.get("Content-Length") or "").strip()
    if content_length.isdigit():
        return int(content_length)
    return None

def build_remote_file_metadata_requests(file_url: str) -> List[urllib.request.Request]:
    """构造探测远程文件大小的 HEAD/GET 请求，抖音等防盗链 CDN 自动带 Referer。"""
    headers = VIDEO_REFERER_HEADERS if _needs_referer(file_url) else VIDEO_HEADERS
    return [
        urllib.request.Request(file_url, headers=headers, method="HEAD"),
        urllib.request.Request(
            file_url,
            headers={**headers, "Range": "bytes=0-0"},
            method="GET",
        ),
    ]


def download_video_to_file(urls: Any, dest_path: str, timeout_ms: int) -> int:
    """多镜像择优 + 断流换镜像续传（实现见 download_core.py）。"""
    return _download_video_core(urls, dest_path, timeout_ms)


def _guess_video_suffix(url: str) -> str:
    """从 URL 推断视频文件扩展名，失败则回退 .mp4。"""
    path = urllib.parse.urlparse(url).path
    suffix = os.path.splitext(path)[1].lower()
    if suffix and len(suffix) <= 5 and suffix.isascii():
        return suffix
    return ".mp4"


def _get_video_temp_dir() -> str:
    """获取视频临时下载目录。必须位于 AstrBot data 挂载内，供 napcat 容器共享访问。"""
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_temp_path

        base = get_astrbot_temp_path()
    except Exception:
        base = os.path.join(os.getcwd(), "data", "temp")
    temp_dir = os.path.join(base, "video_parser")
    os.makedirs(temp_dir, exist_ok=True)
    return temp_dir


def _new_video_temp_path(temp_dir: str, suffix: str = ".mp4") -> str:
    """生成并预留唯一临时路径，避免同一秒并发解析覆盖文件。"""
    path = os.path.join(temp_dir, f"vp_{os.getpid()}_{uuid.uuid4().hex}{suffix}")
    # 独占创建并沿用下载文件的 umask，使共享卷中的适配器可读取。
    with open(path, "xb"):
        pass
    return path


_MAX_VIDEO_RETENTION_SECONDS = 12 * 3600
_VIDEO_CLEANUP_MAX_AGE_SECONDS = 24 * 3600


def _video_retention_seconds(size_bytes: int, duration_seconds: Optional[float]) -> int:
    """按文件大小与视频时长估算上传保留时间，至少留出十分钟缓冲。"""
    minimum_speed = 256 * 1024  # 保守估算：256 KiB/s
    buffer_seconds = 600
    upload_seconds = (max(0, size_bytes) + minimum_speed - 1) // minimum_speed
    duration = max(0, int(duration_seconds or 0))
    return min(
        _MAX_VIDEO_RETENTION_SECONDS,
        max(600, duration + buffer_seconds, upload_seconds + buffer_seconds),
    )


def _cleanup_stale_videos(
    temp_dir: str, max_age_seconds: int = _VIDEO_CLEANUP_MAX_AGE_SECONDS
) -> None:
    """清理超过 max_age_seconds 的残留临时视频文件（防止崩溃后累积）。"""
    now = time.time()
    try:
        for name in os.listdir(temp_dir):
            path = os.path.join(temp_dir, name)
            try:
                if os.path.isfile(path) and now - os.path.getmtime(path) > max_age_seconds:
                    os.remove(path)
            except OSError:
                pass
    except OSError:
        pass


async def _delayed_remove(path: str, delay: float = 120.0) -> None:
    """延迟删除临时文件，给 napcat 留出上传时间。"""
    await asyncio.sleep(delay)
    try:
        os.remove(path)
    except OSError:
        pass

def _probe_mp4_duration_seconds(path: str) -> Optional[float]:
    """从 MP4 文件头读取时长（秒）；读不到返回 None，不影响发送。"""
    try:
        size = os.path.getsize(path)
        if size < 16:
            return None
        with open(path, "rb") as fh:
            data = fh.read(min(size, 4 * 1024 * 1024))
        i = data.find(b"mvhd")
        if i == -1:
            tail = min(size, 1024 * 1024)
            with open(path, "rb") as fh:
                fh.seek(max(0, size - tail))
                data = fh.read(tail)
            i = data.rfind(b"mvhd")
            if i == -1 or i + 36 > len(data):
                return None
        ver = data[i + 4]
        if ver == 0:
            ts, dur = struct.unpack(">II", data[i + 16:i + 24])
        else:
            ts = struct.unpack(">I", data[i + 24:i + 28])[0]
            dur = struct.unpack(">Q", data[i + 28:i + 36])[0]
        if ts and dur:
            return dur / ts
    except Exception:  # noqa: BLE001 - 时长只是辅助判断，失败就按可播处理
        pass
    return None


def ensure_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}

def ensure_list(value: Any) -> List[Dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [ensure_dict(item) for item in value]

def to_positive_int(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default

def empty_fallback(value: str, fallback: str) -> str:
    return value if value.strip() else fallback

def _pick_first_str(data: Dict[str, Any], *keys: str) -> Optional[str]:
    for key in keys:
        value = data.get(key)
        if value is not None:
            text = str(value).strip()
            if text:
                return text
    return None

def _event_self_id(event: AstrMessageEvent) -> str:
    """获取机器人自身 id，兼容旧版本缺少 get_self_id 的情况。"""
    getter = getattr(event, "get_self_id", None)
    if callable(getter):
        try:
            value = getter()
        except Exception:
            value = ""
        return str(value or "").strip() or "0"
    return "0"

# ---- 插件主体 ----

class VideoParserPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.parser_api_base_url = (
            str(config.get("parser_api_base_url") or DEFAULT_PARSER_API_BASE_URL).strip()
            or DEFAULT_PARSER_API_BASE_URL
        )
        self.video_max_size_mb = to_positive_int(
            config.get("video_max_size_mb"), DEFAULT_VIDEO_MAX_SIZE_MB
        )
        self.request_timeout_ms = to_positive_int(
            config.get("request_timeout_ms"), DEFAULT_TIMEOUT_MS
        )
        self.parse_timeout_ms = to_positive_int(
            config.get("parse_timeout_ms"), DEFAULT_PARSE_TIMEOUT_MS
        )
        self.send_cover = bool(config.get("send_cover", True))
        self.video_merge_message = bool(config.get("video_merge_message", False))
        self.send_processing_message = bool(config.get("send_processing_message", True))
        self.send_video_deleted_message = bool(config.get("send_video_deleted_message", True))
        self.send_video_sending_message = bool(config.get("send_video_sending_message", True))
        self.processing_message = str(
            config.get("processing_message") or "ikun解析bot正在处理中。。。"
        ).strip()
        self.video_deleted_message = str(
            config.get("video_deleted_message") or DEFAULT_VIDEO_DELETED_MESSAGE
        ).strip()
        self.video_sending_message = str(
            config.get("video_sending_message") or DEFAULT_VIDEO_SENDING_MESSAGE
        ).strip() or DEFAULT_VIDEO_SENDING_MESSAGE
        self.douyin_login_poll_timeout = to_positive_int(
            config.get("douyin_login_poll_timeout"), DEFAULT_LOGIN_POLL_TIMEOUT
        )
        self.douyin_login_poll_interval = to_positive_int(
            config.get("douyin_login_poll_interval"), DEFAULT_LOGIN_POLL_INTERVAL
        )
        self._active_login_event: Optional[AstrMessageEvent] = None

        # 群聊黑白名单配置（本地 JSON，Plugin Page 读写）
        self._group_filter = self._load_group_filter()
        # QQ 官方机器人独立设置（本地 JSON，Plugin Page 读写）
        self._qq_official = self._load_qq_official_settings()
        self._feature_settings = self._load_feature_settings()
        self._register_web_apis()

        # 打印已启用的平台
        enabled_platforms = [
            name for key, name, _ in PLATFORM_CONFIGS
            if is_platform_enabled(self.config, key)
        ]
        logger.info(
            f"video_parser v0.3.34 initialized: "
            f"api={self.parser_api_base_url} "
            f"max_size={self.video_max_size_mb}MB "
            f"login_poll_timeout={self.douyin_login_poll_timeout}s "
            f"enabled_platforms({len(enabled_platforms)}): {', '.join(enabled_platforms)}"
        )

    # ---- 消息事件处理器 ----

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent):
        # 合并转发消息（群聊的聊天记录）整体跳过，避免对转发体内的链接二次解析
        if _is_forward_event(event):
            logger.info("video_parser skip merged-forward message")
            return

        share_url = extract_url_from_event_text(event)
        if share_url is None:
            share_url = extract_url_from_json_segments(event)
            if share_url is not None:
                logger.info(f"video_parser URL from JSON: {share_url}")
            else:
                # 卡片里的陌生短链：异步跟随一次（不阻塞事件循环）
                share_url = await extract_generic_url_async(
                    event, ctx=f"{event.get_group_id() or event.get_sender_id()}"
                )
        if share_url is None:
            return

        # 群聊黑白名单过滤（私聊同样受限，见 Plugin Page 设置）
        if not self._group_filter_allows(event):
            logger.info(f"video_parser blocked by group filter: url={share_url}")
            return

        # 平台开关检查
        platform_key = get_platform_for_url(share_url)
        if platform_key is None:
            logger.info(f"video_parser unrecognized platform for url: {share_url}")
            return
        if not is_platform_enabled(self.config, platform_key):
            platform_name = get_platform_name(platform_key)
            logger.info(
                f"video_parser platform '{platform_name}' is disabled, skipping: {share_url}"
            )
            return

        if platform_key == "bilibili":
            if _is_bilibili_short_url(share_url):
                # 短链看不到目标：先跳一次再判断
                #   跳转成功且是视频页 → 用真实地址
                #   跳转成功但不是视频页（动态/活动/专栏）→ 静默跳过，不打后端
                #   跳转失败（网络/被拦）→ 仍交给后端处理，避免误伤正常短链
                resolved = await resolve_short_link_async(
                    share_url,
                    ctx=f"{event.get_group_id() or event.get_sender_id()}",
                    force=True,
                    rate_limited=False,
                )
                if resolved:
                    if not _is_canonical_bilibili_video(resolved):
                        logger.info(
                            f"video_parser skip bilibili shortlink to non-video: {share_url} -> {resolved}"
                        )
                        return
                    share_url = resolved
                else:
                    logger.info(f"video_parser shortlink unresolved, fallback to backend: {share_url}")
            if not _is_bilibili_video_url(share_url):
                logger.info(f"video_parser skip non-video bilibili url: {share_url}")
                return

        if platform_key == "twitter" and not _is_twitter_video_url(share_url):
            logger.info(f"video_parser skip non-status twitter url: {share_url}")
            return

        # QQ 官方机器人走独立发送逻辑（官方 API 不支持合并转发），
        # 其内容开关独立于全局配置，互不影响。
        is_official = self._is_qq_official_event(event)

        if is_official:
            if self._qq_official.get("send_processing", True):
                yield event.plain_result(self.processing_message)
        elif self.send_processing_message:
            yield event.plain_result(self.processing_message)

        try:
            video_data = await self.parse_video_share_url(share_url)

            if ensure_list(video_data.get("images")):
                album_handler = (
                    self._handle_album_official if is_official else self._handle_album
                )
                async for result in album_handler(event, video_data):
                    yield result
                return
            if str(video_data.get("video_url") or "").strip():
                video_handler = (
                    self._handle_video_official if is_official else self._handle_video
                )
                async for result in video_handler(event, video_data):
                    yield result
                return

            yield event.plain_result("解析成功，但链接内容好像既不是视频也不是图集呢")

        except VideoDeletedError:
            logger.info(f"video_parser video deleted: {share_url}")
            if self.send_video_deleted_message:
                yield event.plain_result(self.video_deleted_message)
        except Exception as exc:
            logger.error(f"video_parser error url={share_url}: {exc}\n{traceback.format_exc()}")
            if is_douyin_login_expired_error(str(exc)):
                yield event.plain_result(
                    "⚠️ 抖音登录态已失效，请发送 /dy登陆 重新扫码登录后再试"
                )
            else:
                yield event.plain_result(f"解析失败：{exc}")

    # ---- 抖音扫码登录 ----

    @filter.command("dy登陆", alias={"dy登录", "dy扫码", "扫码登录", "抖音登录"})
    async def dy_login(self, event: AstrMessageEvent):
        """发起抖音网页版扫码登录，返回二维码并后台自动检测登录状态。"""
        if self._active_login_event is not None:
            yield event.plain_result("已有一个登录会话在进行中，请先完成或等待其超时")
            return

        qrcode_url = self.parser_api_base_url + DOUYIN_LOGIN_QRCODE_PATH
        loop = asyncio.get_running_loop()
        try:
            payload, status_code = await loop.run_in_executor(
                None, lambda: request_json(qrcode_url, timeout_ms=self.request_timeout_ms)
            )
        except Exception as exc:
            logger.error(f"video_parser douyin login qrcode request failed: {exc}")
            yield event.plain_result(f"获取登录二维码失败：{exc}")
            return

        result = ensure_dict(payload)
        code = to_positive_int(result.get("code"), -1)
        if code != 200 or status_code != 200:
            msg = str(result.get("msg") or "").strip() or f"HTTP {status_code}"
            yield event.plain_result(f"获取登录二维码失败：{msg}")
            return

        data = ensure_dict(result.get("data"))
        status = str(data.get("status") or "").strip()

        # 后端检测到已登录时不会返回二维码，直接提示，避免误报「返回内容为空」
        if status == "already_logged_in" or bool(data.get("logged_in")):
            yield event.plain_result("✅ 抖音已处于登录状态，无需重复扫码")
            return

        qr_base64 = str(data.get("qrcode_base64") or "").strip()
        expires_in = to_positive_int(data.get("expires_in"), self.douyin_login_poll_timeout)

        if not qr_base64:
            yield event.plain_result("获取登录二维码失败：返回内容为空")
            return

        self._active_login_event = event
        # 先启动后台轮询任务，再发送二维码（避免框架提前停止迭代导致轮询未启动）
        asyncio.create_task(self._poll_douyin_login(event))
        try:
            yield event.chain_result([
                Image.fromBase64(qr_base64),
                Plain(
                    f"\n请用抖音 APP 扫码登录（{expires_in} 秒内有效）\n"
                    f"扫码成功后我会自动检测并通知你"
                ),
            ])
        except Exception as exc:
            logger.warning(f"video_parser send qrcode image failed: {exc}")
            self._active_login_event = None
            yield event.plain_result(f"二维码已生成，但发送图片失败：{exc}")
            return

    async def _poll_douyin_login(self, event: AstrMessageEvent):
        """后台轮询抖音登录状态，成功后主动推送结果。"""
        deadline = time.monotonic() + self.douyin_login_poll_timeout
        status_url = self.parser_api_base_url + DOUYIN_LOGIN_STATUS_PATH
        loop = asyncio.get_running_loop()
        last_state = ""

        try:
            while time.monotonic() < deadline:
                await asyncio.sleep(self.douyin_login_poll_interval)
                try:
                    payload, _status_code = await loop.run_in_executor(
                        None, lambda: request_json(status_url, timeout_ms=self.request_timeout_ms)
                    )
                except Exception as exc:
                    logger.warning(f"video_parser douyin login status poll failed: {exc}")
                    continue

                data = ensure_dict(ensure_dict(payload).get("data"))
                state = str(data.get("status") or "")
                if state and state != last_state:
                    logger.info(f"video_parser douyin login state: {state}")
                    last_state = state

                if state == "success":
                    await self._safe_send(
                        event,
                        "✅ 抖音登录成功！Cookie 已保存，现在可以正常解析抖音视频/图集了",
                    )
                    return
                if state in ("expired", "cancelled", "failed"):
                    if state == "expired":
                        await self._safe_send(event, "⏰ 登录二维码已过期，请重新发送 /dy登陆")
                    elif state == "cancelled":
                        await self._safe_send(event, "登录已取消")
                    else:
                        err = str(data.get("error") or "").strip()
                        await self._safe_send(event, f"❌ 抖音登录失败：{err or state}")
                    return

            await self._safe_send(event, "⏰ 登录超时，请重新发送 /dy登陆")
        finally:
            if self._active_login_event is event:
                self._active_login_event = None

    async def _safe_send(self, event: AstrMessageEvent, text: str):
        """主动推送一条文本消息，失败时仅记录日志不抛出。"""
        try:
            await event.send(MessageChain([Plain(text)]))
        except Exception as exc:
            logger.error(f"video_parser douyin login push failed: {exc}")

    # ---- 群聊黑白名单 + Plugin Page ----

    def _group_filter_data_dir(self) -> Path:
        """群过滤配置文件目录：优先 AstrBot 插件数据目录，回退插件目录。"""
        try:
            from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

            base = Path(get_astrbot_plugin_data_path())
        except Exception:
            base = Path(__file__).resolve().parent / "_data"
        d = base / "astrbot_plugin_api_video_parser"
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            d = Path(__file__).resolve().parent / "_data"
            d.mkdir(parents=True, exist_ok=True)
        return d

    def _group_filter_path(self) -> Path:
        return self._group_filter_data_dir() / GROUP_FILTER_FILENAME

    @staticmethod
    def _default_group_filter() -> Dict[str, Any]:
        return {
            "enabled": False,
            "mode": "blacklist",  # blacklist | whitelist
            "private_allowed": True,  # 私聊是否允许解析（独立于群名单）
            "group_ids": [],
        }

    def _load_group_filter(self) -> Dict[str, Any]:
        cfg = self._default_group_filter()
        try:
            raw = json.loads(self._group_filter_path().read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg["enabled"] = bool(raw.get("enabled", cfg["enabled"]))
                mode = str(raw.get("mode") or "blacklist")
                cfg["mode"] = mode if mode in ("blacklist", "whitelist") else "blacklist"
                cfg["private_allowed"] = bool(raw.get("private_allowed", True))
                gids = raw.get("group_ids")
                if isinstance(gids, list):
                    cfg["group_ids"] = [str(g) for g in gids]
        except Exception as exc:
            logger.warning(f"video_parser load group filter failed: {exc}")
        return cfg

    def _save_group_filter(self, cfg: Dict[str, Any]) -> bool:
        try:
            self._group_filter_path().write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self._group_filter = cfg
            return True
        except Exception as exc:
            logger.error(f"video_parser save group filter failed: {exc}")
            return False

    def _group_filter_allows(self, event: AstrMessageEvent) -> bool:
        """判断当前事件是否放行解析（私聊同样受开关控制）。"""
        cfg = self._group_filter
        if not cfg.get("enabled"):
            return True
        mode = cfg.get("mode") or "blacklist"

        if event.is_private_chat():
            return bool(cfg.get("private_allowed", True))

        gid = str(event.get_group_id() or "").strip()
        if not gid:
            # 无法识别群号（非 QQ 群或异常），默认放行，避免误拦
            return True
        in_list = gid in {str(g) for g in (cfg.get("group_ids") or [])}

        if mode == "whitelist":
            return in_list
        return not in_list

    # ---- QQ 官方机器人独立设置 ----

    @staticmethod
    def _is_qq_official_event(event: AstrMessageEvent) -> bool:
        getter = getattr(event, "get_platform_name", None)
        name = ""
        if callable(getter):
            try:
                name = str(getter() or "").strip()
            except Exception:
                name = ""
        return name in QQ_OFFICIAL_PLATFORM_NAMES

    @staticmethod
    def _default_qq_official_settings() -> Dict[str, Any]:
        return {"send_cover": True, "send_title": True, "send_processing": True}

    def _qq_official_path(self) -> Path:
        return self._group_filter_data_dir() / QQ_OFFICIAL_SETTINGS_FILENAME

    def _load_qq_official_settings(self) -> Dict[str, Any]:
        cfg = self._default_qq_official_settings()
        try:
            raw = json.loads(self._qq_official_path().read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key in cfg:
                    cfg[key] = bool(raw.get(key, cfg[key]))
        except Exception as exc:
            logger.warning(f"video_parser load qq official settings failed: {exc}")
        return cfg

    def _save_qq_official_settings(self, cfg: Dict[str, Any]) -> bool:
        try:
            self._qq_official_path().write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self._qq_official = cfg
            return True
        except Exception as exc:
            logger.error(f"video_parser save qq official settings failed: {exc}")
            return False

    # ---- 功能设置 ----

    @staticmethod
    def _default_feature_settings() -> Dict[str, Any]:
        return {"ffmpeg_enabled": True}

    def _feature_settings_path(self) -> Path:
        return self._group_filter_data_dir() / FEATURE_SETTINGS_FILENAME

    def _load_feature_settings(self) -> Dict[str, Any]:
        cfg = self._default_feature_settings()
        try:
            raw = json.loads(self._feature_settings_path().read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key in cfg:
                    cfg[key] = bool(raw.get(key, cfg[key]))
        except Exception as exc:
            logger.warning(f"video_parser load feature settings failed: {exc}")
        return cfg

    def _save_feature_settings(self, cfg: Dict[str, Any]) -> bool:
        try:
            self._feature_settings_path().write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self._feature_settings = cfg
            return True
        except Exception as exc:
            logger.error(f"video_parser save feature settings failed: {exc}")
            return False

    # ---- ffmpeg 压缩 ----

    @staticmethod
    def _ffmpeg_available() -> bool:
        return shutil.which("ffmpeg") is not None

    def _ffmpeg_compress_video(self, input_path: str, max_bytes: int) -> str:
        output_path = input_path + ".compressed.mp4"
        keep_output = False
        try:
            probe = subprocess.run(
                ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", input_path],
                capture_output=True, text=True, timeout=30,
            )
            if probe.returncode != 0:
                logger.warning(f"video_parser ffprobe failed: {probe.stderr.strip()}")
                return input_path
            duration = float(json.loads(probe.stdout).get("format", {}).get("duration", 0) or 0)
            if duration <= 0:
                logger.warning("video_parser ffprobe duration is 0")
                return input_path

            target_kbps = max(128, int((max_bytes * 8 / duration * 0.95) / 1000))
            base_cmd = [
                "ffmpeg", "-y", "-i", input_path, "-c:v", "libx264",
                "-b:v", f"{target_kbps}k", "-maxrate", f"{target_kbps}k",
                "-bufsize", f"{target_kbps * 2}k", "-c:a", "aac", "-b:a", "128k",
            ]
            for extra in ([], ["-vf", "scale=-2:720"]):
                result = subprocess.run(
                    [*base_cmd, *extra, output_path], capture_output=True, timeout=300
                )
                if result.returncode != 0 or not os.path.isfile(output_path):
                    logger.warning(f"video_parser ffmpeg compress failed: {result.stderr.decode(errors='replace')[-300:]}")
                    continue
                if os.path.getsize(output_path) <= max_bytes:
                    keep_output = True
                    try:
                        os.remove(input_path)
                    except OSError:
                        logger.warning("video_parser compressed, but original temp file cleanup failed")
                    return output_path
                logger.warning("video_parser ffmpeg output still exceeds limit; trying fallback")
            return input_path
        except subprocess.TimeoutExpired:
            logger.warning("video_parser ffmpeg compress timeout")
            return input_path
        except Exception as exc:
            logger.warning(f"video_parser ffmpeg compress error: {exc}")
            return input_path
        finally:
            # 仅保留最终通过大小校验并返回的文件。
            if not keep_output and os.path.exists(output_path):
                try:
                    os.remove(output_path)
                except OSError:
                    pass

    async def _try_ffmpeg_compress(self, tmp_path: str, threshold: int) -> str:
        if not self._ffmpeg_available():
            logger.info("video_parser ffmpeg not found, skipping compression")
            return tmp_path
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None, self._ffmpeg_compress_video, tmp_path, threshold
        )
        return result

    
    async def _fetch_aiocqhttp_groups(self) -> List[Dict[str, str]]:
        """通过 aiocqhttp 平台适配器调用 OneBot get_group_list 拉取群列表。"""
        groups: List[Dict[str, str]] = []
        seen = set()
        try:
            platform_manager = getattr(self.context, "platform_manager", None)
            platform_insts = getattr(platform_manager, "platform_insts", None) or []
        except Exception:
            platform_insts = []
        for platform in platform_insts:
            meta = platform.meta()
            if getattr(meta, "name", "") != "aiocqhttp":
                continue
            bot = getattr(platform, "bot", None)
            if bot is None:
                getter = getattr(platform, "get_client", None)
                if callable(getter):
                    bot = getter()
            if bot is None:
                continue
            try:
                ret = await bot.call_action("get_group_list")
            except Exception as exc:
                logger.warning(f"video_parser get_group_list failed: {exc}")
                continue
            if isinstance(ret, dict):
                ret = ret.get("data") or ret.get("groups") or []
            if not isinstance(ret, list):
                continue
            for g in ret:
                if not isinstance(g, dict):
                    continue
                gid = str(g.get("group_id") or "").strip()
                if not gid:
                    continue
                name = str(g.get("group_name") or "").strip() or gid
                if gid in seen:
                    continue
                seen.add(gid)
                groups.append({"group_id": gid, "group_name": name})
        groups.sort(key=lambda x: x["group_id"])
        return groups

    def _register_web_apis(self) -> None:
        """注册 Plugin Page 依赖的后端 Web API。"""
        ctx = self.context
        for route, handler, methods, desc in (
            (
                "/astrbot_plugin_api_video_parser/groups",
                self._web_group_list,
                ["GET"],
                "获取机器人加入的 QQ 群列表",
            ),
            (
                "/astrbot_plugin_api_video_parser/group_filter",
                self._web_group_filter_get,
                ["GET"],
                "读取群聊黑白名单配置",
            ),
            (
                "/astrbot_plugin_api_video_parser/group_filter/save",
                self._web_group_filter_save,
                ["POST"],
                "保存群聊黑白名单配置",
            ),
            (
                "/astrbot_plugin_api_video_parser/douyin_status",
                self._web_douyin_login_status,
                ["GET"],
                "查询抖音登录状态",
            ),
            (
                "/astrbot_plugin_api_video_parser/qq_official",
                self._web_qq_official_get,
                ["GET"],
                "读取QQ官方机器人独立设置",
            ),
            (
                "/astrbot_plugin_api_video_parser/qq_official/save",
                self._web_qq_official_save,
                ["POST"],
                "保存QQ官方机器人独立设置",
            ),
            (
                "/astrbot_plugin_api_video_parser/feature_settings",
                self._web_feature_get,
                ["GET"],
                "读取功能设置",
            ),
            (
                "/astrbot_plugin_api_video_parser/feature_settings/save",
                self._web_feature_save,
                ["POST"],
                "保存功能设置",
            ),
        ):
            try:
                ctx.register_web_api(route, handler, methods, desc)
            except Exception as exc:
                logger.warning(f"video_parser register_web_api {route} failed: {exc}")

    async def _web_group_list(self):
        from astrbot.api.web import json_response

        groups = await self._fetch_aiocqhttp_groups()
        return json_response({"groups": groups, "count": len(groups)})

    async def _web_group_filter_get(self):
        from astrbot.api.web import json_response

        return json_response(self._group_filter)

    async def _web_group_filter_save(self):
        from astrbot.api.web import error_response, json_response, request

        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("invalid payload", status_code=400)
        cfg = self._default_group_filter()
        cfg["enabled"] = bool(payload.get("enabled", cfg["enabled"]))
        mode = str(payload.get("mode") or "blacklist")
        cfg["mode"] = mode if mode in ("blacklist", "whitelist") else "blacklist"
        cfg["private_allowed"] = bool(payload.get("private_allowed", True))
        gids = payload.get("group_ids")
        if isinstance(gids, list):
            cfg["group_ids"] = [str(g) for g in gids]
        if not self._save_group_filter(cfg):
            return error_response("save failed", status_code=500)
        return json_response({"saved": True})

    async def _web_douyin_login_status(self):
        from astrbot.api.web import json_response

        status_url = self.parser_api_base_url.rstrip("/") + DOUYIN_LOGIN_LOGGED_IN_PATH
        loop = asyncio.get_running_loop()
        # 查询登录态可能触发常驻浏览器冷启动（约 18s），需放宽超时
        timeout_ms = max(self.request_timeout_ms, 60000)
        try:
            payload, _status = await loop.run_in_executor(
                None, lambda: request_json(status_url, timeout_ms=timeout_ms)
            )
            data = ensure_dict(ensure_dict(payload).get("data"))
        except Exception as exc:
            data = {"logged_in": False, "error": str(exc)}
        return json_response({"logged_in": bool(data.get("logged_in"))})

    async def _web_qq_official_get(self):
        from astrbot.api.web import json_response

        return json_response(self._qq_official)

    async def _web_qq_official_save(self):
        from astrbot.api.web import error_response, json_response, request

        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("invalid payload", status_code=400)
        cfg = self._default_qq_official_settings()
        for key in cfg:
            cfg[key] = bool(payload.get(key, cfg[key]))
        if not self._save_qq_official_settings(cfg):
            return error_response("save failed", status_code=500)
        return json_response({"saved": True})

    async def _web_feature_get(self):
        from astrbot.api.web import json_response

        return json_response(self._feature_settings)

    async def _web_feature_save(self):
        from astrbot.api.web import error_response, json_response, request

        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("invalid payload", status_code=400)
        cfg = self._default_feature_settings()
        for key in cfg:
            cfg[key] = bool(payload.get(key, cfg[key]))
        if not self._save_feature_settings(cfg):
            return error_response("save failed", status_code=500)
        return json_response({"saved": True})

    # ---- 图集处理 ----

    async def _live_photo_media_segment(
        self, live_photo_url: str, index: int, allow_file_fallback: bool
    ) -> Optional[Any]:
        """下载动图（实况图）mp4 并返回视频段；失败返回 None（调用方回退静图）。"""
        loop = asyncio.get_running_loop()
        temp_dir = _get_video_temp_dir()
        _cleanup_stale_videos(temp_dir)
        tmp_path = _new_video_temp_path(
            temp_dir, f"_live{index}{_guess_video_suffix(live_photo_url)}"
        )
        try:
            downloaded = await loop.run_in_executor(
                None,
                lambda: download_video_to_file(
                    live_photo_url, tmp_path, self.request_timeout_ms
                ),
            )
            if downloaded <= 0:
                raise RuntimeError("下载到 0 字节")
        except Exception as exc:
            logger.warning(f"video_parser live photo {index} download failed: {exc}")
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            return None
        if allow_file_fallback and downloaded > NAPCAT_FORWARD_VIDEO_MAX_BYTES:
            segment: Any = File(name=os.path.basename(tmp_path), file=tmp_path)
        else:
            segment = Video.fromFileSystem(tmp_path)
        duration = _probe_mp4_duration_seconds(tmp_path)
        asyncio.create_task(
            _delayed_remove(tmp_path, _video_retention_seconds(downloaded, duration))
        )
        return segment

    async def _handle_album(self, event: AstrMessageEvent, data: Dict[str, Any]):
        images = ensure_list(data.get("images"))
        title = str(data.get("title") or "").strip()
        author = str(ensure_dict(data.get("author")).get("name") or "").strip()
        total = len(images)

        summary = f"图集解析成功！共 {total} 张图片"
        if title:
            summary += f"\n标题: {empty_fallback(title, DEFAULT_UNTITLED_TITLE)}"
        if author:
            summary += f"\n作者: {empty_fallback(author, DEFAULT_UNKNOWN_AUTHOR)}"

        logger.info(f"video_parser album: {total} images, title={title[:30] if title else 'N/A'}")

        # 图集统一以「合并转发」形式发送：标题作者作为首个节点，之后每张图片一个节点
        uin = _event_self_id(event)
        node_name = "图集解析"
        nodes: List[Any] = [Node(uin=uin, name=node_name, content=[Plain(summary)])]
        loop = asyncio.get_running_loop()
        sent = 0

        for index, image in enumerate(images, start=1):
            image_url = str(image.get("url") or "").strip()
            live_photo_url = str(image.get("live_photo_url") or "").strip()
            if not image_url and not live_photo_url:
                logger.warning(f"video_parser image {index} has no url, skipping")
                continue

            # 动图（实况图）优先以视频形式发送，下载失败回退静图
            if live_photo_url:
                live_segment = await self._live_photo_media_segment(
                    live_photo_url, index, allow_file_fallback=True
                )
                if live_segment is not None:
                    content: List[Any] = [live_segment]
                    if total > 1:
                        content.append(Plain(f"第 {index}/{total} 张（动图）"))
                    nodes.append(Node(uin=uin, name=node_name, content=content))
                    sent += 1
                    continue

            try:
                b64 = await loop.run_in_executor(
                    None, lambda u=image_url: image_url_to_base64(u, self.request_timeout_ms)
                )
                image_segment = Image(file=b64)
            except Exception as exc:
                logger.warning(f"video_parser image {index} download failed: {exc}")
                try:
                    image_segment = Image.fromURL(image_url)
                except Exception as exc2:
                    logger.warning(f"video_parser image {index} url fallback also failed: {exc2}")
                    nodes.append(Node(uin=uin, name=node_name, content=[Plain(f"第 {index} 张图片发送失败")]))
                    continue

            content = [image_segment]
            if total > 1:
                content.append(Plain(f"第 {index}/{total} 张"))
            nodes.append(Node(uin=uin, name=node_name, content=content))
            sent += 1

        if nodes:
            yield event.chain_result([Nodes(nodes)])
        if sent == 0:
            yield event.plain_result("图集解析成功，但所有图片发送失败")

    async def _handle_album_official(self, event: AstrMessageEvent, data: Dict[str, Any]):
        """QQ 官方机器人图集：不使用合并转发，按独立开关逐条发送。"""
        cfg = self._qq_official
        images = ensure_list(data.get("images"))
        title = str(data.get("title") or "").strip()
        author = str(ensure_dict(data.get("author")).get("name") or "").strip()
        total = len(images)

        logger.info(
            f"video_parser album (official): {total} images, "
            f"title={title[:30] if title else 'N/A'}"
        )

        if cfg.get("send_title", True) and (title or author):
            yield event.plain_result(
                f"标题: {empty_fallback(title, DEFAULT_UNTITLED_TITLE)}\n"
                f"作者: {empty_fallback(author, DEFAULT_UNKNOWN_AUTHOR)}"
            )

        loop = asyncio.get_running_loop()
        sent = 0
        for index, image in enumerate(images, start=1):
            image_url = str(image.get("url") or "").strip()
            live_photo_url = str(image.get("live_photo_url") or "").strip()
            if not image_url and not live_photo_url:
                logger.warning(f"video_parser image {index} has no url, skipping")
                continue

            # 动图（实况图）优先以视频形式发送，下载失败回退静图
            if live_photo_url:
                live_segment = await self._live_photo_media_segment(
                    live_photo_url, index, allow_file_fallback=False
                )
                if live_segment is not None:
                    yield event.chain_result([live_segment])
                    sent += 1
                    continue

            try:
                b64 = await loop.run_in_executor(
                    None, lambda u=image_url: image_url_to_base64(u, self.request_timeout_ms)
                )
                image_segment = Image(file=b64)
            except Exception as exc:
                logger.warning(f"video_parser image {index} download failed: {exc}")
                try:
                    image_segment = Image.fromURL(image_url)
                except Exception as exc2:
                    logger.warning(f"video_parser image {index} url fallback also failed: {exc2}")
                    continue
            yield event.chain_result([image_segment])
            sent += 1

        if sent == 0:
            yield event.plain_result("图集解析成功，但所有图片发送失败")

    # ---- 视频处理 ----

    async def _cover_segment(self, cover_url: str) -> Optional[Any]:
        """下载封面并返回 Image 段（base64 优先，兜底 URL），失败返回 None。"""
        loop = asyncio.get_running_loop()
        try:
            b64 = await loop.run_in_executor(
                None, lambda u=cover_url: image_url_to_base64(u, self.request_timeout_ms)
            )
            return Image(file=b64)
        except Exception as exc:
            logger.warning(f"video_parser cover failed: {exc}")
            try:
                return Image.fromURL(cover_url)
            except Exception:
                return None

    async def _handle_video(self, event: AstrMessageEvent, data: Dict[str, Any]):
        if self.send_video_sending_message:
            yield event.plain_result(self.video_sending_message)

        video_url = str(data.get("video_url") or "").strip()
        mirror_urls = data.get("video_url_list") or video_url

        try:
            file_size = await self._get_remote_file_size_any(mirror_urls)
        except Exception as exc:
            logger.warning(f"video_parser probe size failed: {exc}")
            yield event.plain_result("获取视频大小失败，无法直接发送，请尝试点击源链接观看。")
            return

        threshold = self.video_max_size_mb * 1024 * 1024
        # 带 Referer 下载视频到本地临时文件，避免 napcat 直连抖音 CDN 触发 403 防盗链
        loop = asyncio.get_running_loop()
        temp_dir = _get_video_temp_dir()
        _cleanup_stale_videos(temp_dir)
        tmp_path = _new_video_temp_path(temp_dir, _guess_video_suffix(video_url))

        cover_url: Optional[str] = None
        if self.send_cover:
            cover_url = _pick_first_str(data, "cover_url", "cover", "thumbnail", "thumb", "poster")

        # 封面下载与视频下载并行：非合并模式封面就绪立即发送，合并模式暂存随转发一起发
        download_task = asyncio.ensure_future(
            loop.run_in_executor(
                None,
                lambda: download_video_to_file(
                    mirror_urls, tmp_path, self.request_timeout_ms
                ),
            )
        )
        cover_task = (
            asyncio.ensure_future(self._cover_segment(cover_url)) if cover_url else None
        )

        cover_segment: Optional[Any] = None
        if cover_task is not None and not self.video_merge_message:
            segment = await cover_task
            cover_task = None
            if segment is not None:
                yield event.chain_result([segment])

        try:
            downloaded = await download_task
            if downloaded <= 0:
                raise RuntimeError("下载到 0 字节")
        except Exception as exc:
            if cover_task is not None:
                cover_task.cancel()
            logger.warning(f"video_parser video download failed: {exc}")
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            yield event.plain_result("视频下载失败，无法直接发送，请尝试点击源链接观看。")
            return

        if cover_task is not None:
            cover_segment = await cover_task

        if downloaded > threshold and self._feature_settings.get("ffmpeg_enabled"):
            tmp_path = await self._try_ffmpeg_compress(tmp_path, threshold)
            downloaded = os.path.getsize(tmp_path)
            if downloaded > threshold:
                yield event.plain_result(
                    f"视频大小为 {downloaded / (1024 * 1024):.2f}MB，"
                    f"超过 {self.video_max_size_mb}MB 限制，请尝试点击源链接观看。"
                )
                asyncio.create_task(
                    _delayed_remove(tmp_path, _video_retention_seconds(downloaded, _probe_mp4_duration_seconds(tmp_path)))
                )
                return

        title = str(data.get("title") or "").strip()
        author = str(ensure_dict(data.get("author")).get("name") or "").strip()
        title_author_text = ""
        if title or author:
            title_author_text = (
                f"标题: {empty_fallback(title, DEFAULT_UNTITLED_TITLE)}\n"
                f"作者: {empty_fallback(author, DEFAULT_UNKNOWN_AUTHOR)}"
            )

        # NapCat 合并转发里视频上传有 100MB 硬限制，超过则改用「文件」节点绕开；
        # 普通发送走 NT 内核视频通道，无此限制，仍按视频发送。
        video_duration_s = _probe_mp4_duration_seconds(tmp_path)
        oversized_for_forward = downloaded > NAPCAT_FORWARD_VIDEO_MAX_BYTES or (
            video_duration_s is not None and video_duration_s > QQ_PLAYABLE_MAX_VIDEO_SECONDS
        )
        if oversized_for_forward and downloaded <= NAPCAT_FORWARD_VIDEO_MAX_BYTES:
            logger.info(
                f"video_parser too long for QQ video ({video_duration_s:.0f}s), send as file"
            )
        video_filename = os.path.basename(tmp_path)

        if self.video_merge_message:
            # 使用合并转发：信息（封面图+标题作者）与视频/文件各占一个节点。
            # QQ 展开单个节点只会渲染一种主媒体，混合塞进一个节点会导致图文丢失。
            uin = _event_self_id(event)
            nodes: List[Any] = []

            info_content: List[Any] = []
            if cover_segment is not None:
                info_content.append(cover_segment)
            if title_author_text:
                info_content.append(Plain(title_author_text))
            if info_content:
                nodes.append(Node(uin=uin, name="视频解析", content=info_content))

            if oversized_for_forward:
                media_segment = File(name=video_filename, file=tmp_path)
            else:
                media_segment = Video.fromFileSystem(tmp_path)
            nodes.append(Node(uin=uin, name="视频解析", content=[media_segment]))

            yield event.chain_result([Nodes(nodes)])
        else:
            # 关闭合并转发：标题作者与视频分开发送，
            # 避免文字与视频混在同一消息链中被视频覆盖丢失
            if title_author_text:
                yield event.plain_result(title_author_text)
            if oversized_for_forward:
                yield event.chain_result([File(name=video_filename, file=tmp_path)])
            else:
                yield event.chain_result([Video.fromFileSystem(tmp_path)])

        # 按文件大小与时长保留本地媒体，避免适配器读取未完成就被删除。
        asyncio.create_task(
            _delayed_remove(tmp_path, _video_retention_seconds(downloaded, video_duration_s))
        )

    async def _handle_video_official(self, event: AstrMessageEvent, data: Dict[str, Any]):
        """QQ 官方机器人视频：不使用合并转发，按独立开关逐条发送。"""
        cfg = self._qq_official
        video_url = str(data.get("video_url") or "").strip()
        mirror_urls = data.get("video_url_list") or video_url

        try:
            file_size = await self._get_remote_file_size_any(mirror_urls)
        except Exception as exc:
            logger.warning(f"video_parser probe size failed (official): {exc}")
            yield event.plain_result("获取视频大小失败，无法直接发送，请尝试点击源链接观看。")
            return

        threshold = self.video_max_size_mb * 1024 * 1024
        loop = asyncio.get_running_loop()
        temp_dir = _get_video_temp_dir()
        _cleanup_stale_videos(temp_dir)
        tmp_path = _new_video_temp_path(temp_dir, _guess_video_suffix(video_url))

        cover_url: Optional[str] = None
        if cfg.get("send_cover", True):
            cover_url = _pick_first_str(data, "cover_url", "cover", "thumbnail", "thumb", "poster")

        # 封面与视频并行下载，封面就绪立即单独发送（官方机器人不合并）
        download_task = asyncio.ensure_future(
            loop.run_in_executor(
                None,
                lambda: download_video_to_file(
                    mirror_urls, tmp_path, self.request_timeout_ms
                ),
            )
        )
        cover_task = (
            asyncio.ensure_future(self._cover_segment(cover_url)) if cover_url else None
        )

        if cover_task is not None:
            segment = await cover_task
            if segment is not None:
                yield event.chain_result([segment])

        try:
            downloaded = await download_task
            if downloaded <= 0:
                raise RuntimeError("下载到 0 字节")
        except Exception as exc:
            logger.warning(f"video_parser video download failed (official): {exc}")
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            yield event.plain_result("视频下载失败，无法直接发送，请尝试点击源链接观看。")
            return

        if downloaded > threshold:
            tmp_path = await self._try_ffmpeg_compress(tmp_path, threshold)
            downloaded = os.path.getsize(tmp_path)
            if downloaded > threshold:
                yield event.plain_result(
                    f"视频大小为 {downloaded / (1024 * 1024):.2f}MB，"
                    f"超过 {self.video_max_size_mb}MB 限制，请尝试点击源链接观看。"
                )
                duration = _probe_mp4_duration_seconds(tmp_path)
                asyncio.create_task(
                    _delayed_remove(tmp_path, _video_retention_seconds(downloaded, duration))
                )
                return

        if cfg.get("send_title", True):
            title = str(data.get("title") or "").strip()
            author = str(ensure_dict(data.get("author")).get("name") or "").strip()
            if title or author:
                yield event.plain_result(
                    f"标题: {empty_fallback(title, DEFAULT_UNTITLED_TITLE)}\n"
                    f"作者: {empty_fallback(author, DEFAULT_UNKNOWN_AUTHOR)}"
                )

        duration = _probe_mp4_duration_seconds(tmp_path)
        yield event.chain_result([Video.fromFileSystem(tmp_path)])

        asyncio.create_task(
            _delayed_remove(tmp_path, _video_retention_seconds(downloaded, duration))
        )

    # ---- 核心解析逻辑 ----

    async def parse_video_share_url(self, share_url: str) -> Dict[str, Any]:
        base_url = self.parser_api_base_url.rstrip("/")
        full_url = (
            f"{base_url}/video/share/url/parse"
            f"?url={urllib.parse.quote(share_url, safe='')}"
        )
        loop = asyncio.get_running_loop()
        try:
            payload, _status = await loop.run_in_executor(
                None, lambda: request_json(full_url, timeout_ms=self.parse_timeout_ms)
            )
            result = ensure_dict(payload)
            code = int(result.get("code") or 0)
            if code != 200:
                error_msg = str(result.get("msg") or "")
                if is_video_deleted_error(error_msg):
                    raise VideoDeletedError(
                        f"video deleted: {error_msg} (code={code})"
                    )
                raise RuntimeError(f"parser error: {error_msg} ({code})")
            return ensure_dict(result.get("data"))
        except VideoDeletedError:
            raise
        except Exception as exc:
            # 抖音：后端失败（风控/宕机/超时）时插件就地兜底，恒开、无开关
            if get_platform_for_url(share_url) == "douyin":
                logger.warning(
                    f"video_parser backend failed, try native fallback: {exc}"
                )
                try:
                    native = await loop.run_in_executor(
                        None,
                        lambda: parse_douyin_native(
                            share_url,
                            timeout=max(6.0, self.request_timeout_ms / 1000.0),
                        ),
                    )
                except Exception as native_exc:
                    logger.warning(f"video_parser native fallback error: {native_exc}")
                    native = None
                if native:
                    logger.info("video_parser native fallback ok")
                    return native
            raise

    async def _get_remote_file_size(self, file_url: str) -> int:
        parsed = urllib.parse.urlparse(file_url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            raise ValueError("无效的视频地址")
        loop = asyncio.get_running_loop()
        timeout_seconds = self.request_timeout_ms / 1000.0
        errors: List[str] = []

        for request in build_remote_file_metadata_requests(file_url):
            method = request.get_method()
            try:
                response = await loop.run_in_executor(
                    None,
                    lambda r=request: urllib.request.urlopen(r, timeout=timeout_seconds),
                )
                with response:
                    status_code = int(getattr(response, "status", 200))
                    if not 200 <= status_code < 300:
                        raise RuntimeError(f"{method} failed: {status_code}")
                    file_size = parse_remote_file_size_from_headers(response.headers)
                    if file_size is not None:
                        return file_size
                    raise RuntimeError(f"{method} missing size headers")
            except urllib.error.HTTPError as exc:
                errors.append(f"{method} HTTP {exc.code}")
            except urllib.error.URLError as exc:
                errors.append(f"{method} {exc.reason or exc}")
            except RuntimeError as exc:
                errors.append(str(exc))

        raise RuntimeError("; ".join(errors) or "failed to probe remote file size")

    async def _get_remote_file_size_any(self, urls: Any) -> int:
        """按镜像顺序探测大小；主镜像不可用时继续尝试备用镜像。"""
        candidates = [urls] if isinstance(urls, str) else urls
        if not isinstance(candidates, (list, tuple)):
            candidates = []
        seen = set()
        errors = []
        for value in candidates:
            url = str(value or "").strip()
            if not url or url in seen:
                continue
            seen.add(url)
            try:
                return await self._get_remote_file_size(url)
            except Exception as exc:
                errors.append(f"{urllib.parse.urlsplit(url).hostname or 'unknown'}: {exc}")
        raise RuntimeError("所有视频镜像均无法探测大小: " + "; ".join(errors))

# ---- 自定义异常 ----

class VideoDeletedError(RuntimeError):
    """视频已被删除的异常。"""
    pass
