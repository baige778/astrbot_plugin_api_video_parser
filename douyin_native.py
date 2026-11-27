#!/usr/bin/env python3
"""插件侧抖音直连兜底（仅标准库，不启动浏览器、不需要签名）。

用途：后端解析抖音失败（风控 / 宕机 / 超时）时，插件自己抓一次分享页 SSR。

流程：
  1) 短链跳转取出数字作品 ID（v.douyin.com/xxx → /video/123456…）
  2) GET https://www.iesdouyin.com/share/video/{id}/ （移动 UA）
  3) 从 window._ROUTER_DATA 里取 loaderData → videoInfoRes.item_list[0]
  4) 组装成与后端一致的字段：video_url / cover_url / title / music_url / images / author

边界：
  - 这是"兜底"，不追求高可用；分享页被风控时返回 None，由调用方报错。
  - 不发签名、不带 Cookie，因此不会因为签名算法变更而失效，维护量为 0。
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
SHARE_PAGE = "https://www.iesdouyin.com/share/video/{vid}/"
_ROUTER_DATA = re.compile(r"window\._ROUTER_DATA\s*=\s*(.*?)</script>", re.S)
_PAGE_KEYS = ("video_(id)/page", "note_(id)/page")


def _get(url: str, timeout: float) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": MOBILE_UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def resolve_video_id(share_url: str, timeout: float = 10.0) -> str:
    """从分享链接解析数字作品 ID；短链会跟随一次跳转。"""
    parsed = urllib.parse.urlsplit(share_url)
    query = urllib.parse.parse_qs(parsed.query)
    if "modal_id" in query:
        return query["modal_id"][0]
    parts = [p for p in parsed.path.split("/") if p]
    tail = parts[-1] if parts else ""
    if tail.isdigit():
        return tail
    if parsed.hostname and parsed.hostname.endswith("douyin.com"):
        try:
            req = urllib.request.Request(share_url, headers={"User-Agent": MOBILE_UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                final = urllib.parse.urlsplit(str(resp.url))
        except Exception:
            return ""
        q2 = urllib.parse.parse_qs(final.query)
        if "modal_id" in q2:
            return q2["modal_id"][0]
        p2 = [p for p in final.path.split("/") if p]
        return p2[-1] if p2 and p2[-1].isdigit() else ""
    return ""


def _first_non_webp(url_list: Any) -> str:
    for u in url_list or []:
        if u and not str(u).endswith(".webp"):
            return str(u)
    return str((url_list or [""])[0] or "")


def _to_payload(item: Dict[str, Any]) -> Dict[str, Any]:
    video = item.get("video") or {}
    play = video.get("play_addr") or {}
    play_urls = [u for u in (play.get("url_list") or []) if u]

    images = []
    for img in item.get("images") or []:
        if not isinstance(img, dict):
            continue
        url = _first_non_webp(img.get("url_list"))
        live = ""
        live_list = ((img.get("video") or {}).get("play_addr") or {}).get("url_list") or []
        if live_list:
            live = str(live_list[0])
        if url:
            images.append({"url": url, "live_photo_url": live})

    video_url = ""
    music_url = ""
    if play_urls:
        if images:
            music_url = play.get("uri", "") or ""
        else:
            video_url = str(play_urls[0]).replace("playwm", "play")

    author = item.get("author") or {}
    avatar_list = (author.get("avatar_thumb") or {}).get("url_list") or []
    return {
        "video_url": video_url,
        "cover_url": _first_non_webp((video.get("cover") or {}).get("url_list")),
        "title": item.get("desc") or "",
        "music_url": music_url,
        "images": images,
        "author": {
            "uid": author.get("sec_uid") or "",
            "name": author.get("nickname") or "",
            "avatar": str(avatar_list[0]) if avatar_list else "",
        },
        # 关键：把同一文件的多个 CDN 镜像一并带回，供下载器择优
        "video_url_list": play_urls,
    }


def parse_douyin_native(share_url: str, timeout: float = 12.0) -> Optional[Dict[str, Any]]:
    """抓分享页 SSR，返回与后端 /video/share/url/parse 相同形状的 data；失败返回 None。"""
    video_id = resolve_video_id(share_url, timeout=timeout)
    if not video_id:
        return None
    try:
        html = _get(SHARE_PAGE.format(vid=video_id), timeout)
    except Exception:
        return None
    matched = _ROUTER_DATA.search(html)
    if not matched:
        return None
    try:
        router = json.loads(matched.group(1).strip())
    except Exception:
        return None
    loader = (router or {}).get("loaderData") or {}
    item = None
    for key in _PAGE_KEYS:
        page = loader.get(key) or {}
        res = page.get("videoInfoRes") or {}
        items = res.get("item_list") or []
        if items:
            item = items[0]
            break
    if item is None:
        # 结构变化时兜底：找第一个含 item_list 的 page
        for page in loader.values():
            if not isinstance(page, dict):
                continue
            items = (page.get("videoInfoRes") or {}).get("item_list") or []
            if items:
                item = items[0]
                break
    if item is None:
        return None
    return _to_payload(item)
