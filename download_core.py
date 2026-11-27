#!/usr/bin/env python3
"""插件下载核心 B 方案：自动试 Referer（无需域名白名单）+ 多镜像择优 + 断流换镜像续传。

设计目标：**零维护**——新增 CDN 域名、改 Referer 规则都不需要改代码。
探测与下载都会按「猜测 → 不带 → 抖音 → B站」顺序自动尝试，哪个能用就用哪个。

对外接口保持与原插件一致：
  download_video_to_file(urls, dest_path, timeout_ms) -> int
"""
from __future__ import annotations

import concurrent.futures
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Tuple

SEG_MIN_FILE_BYTES = 4 * 1024 * 1024      # 大于该值才分片
SEG_TARGET_BYTES = 4 * 1024 * 1024        # 每片目标大小
SEG_MAX_WORKERS = 8                       # 最大并发片数
SEG_MIN_SPEED_BPS = 1024 * 1024           # 分片超时按最慢 1MB/s 估算
MIRROR_PROBE_BYTES = 64 * 1024            # 镜像探测只拉 64KB
MIRROR_PROBE_TIMEOUT = 6.0                # 镜像探测超时（秒）
RESUME_MAX_IDLE_ROUNDS = 3                # 同一 (镜像,Referer) 连续零进展轮数上限

DOUYIN_REFERER = "https://www.douyin.com/"
BILI_REFERER = "https://www.bilibili.com/"

# 仅用于"猜测首选 Referer"，猜错也没关系：失败会自动换下一种
_GUESS_REFERER_BY_SUFFIX: Tuple[Tuple[str, str], ...] = (
    ("bilivideo.com", BILI_REFERER),
    ("bilivideo.cn", BILI_REFERER),
    ("hdslb.com", BILI_REFERER),
    ("solseed.cn", BILI_REFERER),
    ("mountaintoys.cn", BILI_REFERER),
    ("zhihub.com", BILI_REFERER),
    ("douyinvod.com", DOUYIN_REFERER),
    ("douyinpic.com", DOUYIN_REFERER),
    ("douyin.com", DOUYIN_REFERER),
    ("iesdouyin.com", DOUYIN_REFERER),
    ("douyinstatic.com", DOUYIN_REFERER),
    ("amemv.com", DOUYIN_REFERER),
    ("zjcdn.com", DOUYIN_REFERER),
    ("pstatp.com", DOUYIN_REFERER),
    ("byteimg.com", DOUYIN_REFERER),
    ("bytecdn.cn", DOUYIN_REFERER),
    ("snssdk.com", DOUYIN_REFERER),
    ("muscdn.com", DOUYIN_REFERER),
    ("ixigua.com", DOUYIN_REFERER),
)

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
)


def _host(url: str) -> str:
    return (urllib.parse.urlparse(url).hostname or "").lower()


def _guess_referer(url: str) -> Optional[str]:
    host = _host(url)
    for suffix, referer in _GUESS_REFERER_BY_SUFFIX:
        if host == suffix or host.endswith("." + suffix):
            return referer
    return None


def _referer_order(url: str) -> List[Optional[str]]:
    """该地址要尝试的 Referer 顺序：猜的 → 不带 → 抖音 → B站（去重）。

    新域名不在猜测表里时，第一项就是 None，后面仍会自动补上两种 Referer，
    因此不需要维护任何白名单。
    """
    order: List[Optional[str]] = []
    for item in (_guess_referer(url), None, DOUYIN_REFERER, BILI_REFERER):
        if item not in order:
            order.append(item)
    return order


def _headers(url: str, referer: Optional[str], extra: Optional[dict] = None) -> dict:
    headers = {"User-Agent": _UA, "Accept": "*/*", "Accept-Encoding": "identity"}
    if referer:
        headers["Referer"] = referer
    if extra:
        headers.update(extra)
    return headers


def _as_url_list(urls: Any) -> List[str]:
    if isinstance(urls, str):
        items = [urls]
    elif isinstance(urls, (list, tuple)):
        items = [u for u in urls if isinstance(u, str)]
    else:
        items = []
    seen, out = set(), []
    for u in items:
        u = u.strip()
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


# ---------------- 镜像探测（自动试 Referer） ----------------

def _probe_with(url: str, referer: Optional[str]) -> Tuple[int, bool, float]:
    """单次探测：返回 (总字节数, 是否支持 Range, 耗时)。失败返回 (0, False, 耗时)。"""
    req = urllib.request.Request(
        url,
        headers=_headers(url, referer, {"Range": f"bytes=0-{MIRROR_PROBE_BYTES - 1}"}),
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=MIRROR_PROBE_TIMEOUT) as resp:
            status = int(getattr(resp, "status", 200))
            resp.read(MIRROR_PROBE_BYTES)
            total = 0
            matched = re.search(r"/(\d+)\s*$", str(resp.headers.get("Content-Range") or ""))
            if matched:
                total = int(matched.group(1))
            elif str(resp.headers.get("Content-Length") or "").isdigit():
                total = int(resp.headers["Content-Length"])
            ok = status in (200, 206) and total > 0
            return (total if ok else 0), (status == 206 and total > 0), time.monotonic() - started
    except Exception:
        return 0, False, time.monotonic() - started


def _probe_one(url: str) -> Tuple[str, int, bool, float, Optional[str]]:
    """按 Referer 顺序探测到成功为止，返回 (url, total, range, 耗时, 生效的 referer)。"""
    total_elapsed = 0.0
    for referer in _referer_order(url):
        total, supports_range, elapsed = _probe_with(url, referer)
        total_elapsed += elapsed
        if total > 0:
            return url, total, supports_range, total_elapsed, referer
    return url, 0, False, total_elapsed, None


def _probe_all(urls: Sequence[str]) -> Dict[str, Tuple[int, bool, float, Optional[str]]]:
    if not urls:
        return {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(urls)) as pool:
        results = list(pool.map(_probe_one, urls))
    return {
        url: (total, supports_range, elapsed, referer)
        for url, total, supports_range, elapsed, referer in results
    }


def pick_best_mirror(urls: Sequence[str]) -> Tuple[str, int, bool]:
    """并发探测所有镜像，返回 (最快可用镜像, 文件总大小, 是否支持 Range)。"""
    candidates = _as_url_list(urls)
    if not candidates:
        raise RuntimeError("没有可用的视频地址")
    probed = _probe_all(candidates)
    usable = [(u, v) for u, v in probed.items() if v[0] > 0]
    if not usable:
        return candidates[0], 0, False
    usable.sort(key=lambda item: item[1][2])
    best_url, (total, supports_range, _elapsed, _referer) = usable[0]
    return best_url, total, supports_range


# ---------------- 断点续传（失败自动换 Referer / 换镜像） ----------------

def _download_range_resume(
    urls: Sequence[str],
    dest_path: str,
    start: int,
    end: int,
    timeout: float,
    referers: Optional[Dict[str, Optional[str]]] = None,
    open_mode: str = "r+b",
) -> int:
    """下载 [start, end]：提前 EOF 就带新 Range 续传；失败自动换 Referer / 换镜像。"""
    expect = end - start + 1
    got = 0
    url_idx = 0
    referers = dict(referers or {})
    tried = 0
    max_tries = max(4, RESUME_MAX_IDLE_ROUNDS * max(1, len(urls)) * 2)
    last_error = ""
    while got < expect and tried < max_tries:
        url = urls[url_idx % len(urls)]
        order = _referer_order(url)
        # 优先用探测阶段验证过的 Referer
        pinned = referers.get(url)
        if pinned in order:
            order = [pinned] + [r for r in order if r != pinned]
        before = got
        progressed = False
        for referer in order:
            req = urllib.request.Request(
                url,
                headers=_headers(url, referer, {"Range": f"bytes={start + got}-{end}"}),
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    status = int(getattr(resp, "status", 200))
                    if status != 206:
                        raise RuntimeError(f"range ignored(status={status})")
                    with open(dest_path, open_mode) as fh:
                        fh.seek(start + got)
                        while got < expect:
                            chunk = resp.read(256 * 1024)
                            if not chunk:
                                break     # 提前 EOF：下一轮带新 Range 续传
                            fh.write(chunk)
                            got += len(chunk)
                if got > before:
                    referers[url] = referer      # 记住这次可用的 Referer
                    progressed = True
                    break
            except Exception as exc:  # noqa: BLE001 - 换 Referer / 换镜像继续
                last_error = f"{type(exc).__name__}: {exc}"
                continue
        if not progressed:
            url_idx += 1
            tried += 1
            time.sleep(0.2)
        else:
            tried = 0
    if got < expect:
        raise RuntimeError(
            f"分段不完整: {got}/{expect}" + (f" (last={last_error})" if last_error else "")
        )
    return got


def _resume_fill(url: str, referer: Optional[str], dest_path: str, written: int,
                 total: int, timeout: float, rounds: int = 4) -> int:
    """单连接被 CDN 提前掐断（常见于 B 站 CDN：只给 512KB 就 EOF）时，用 Range 续传补齐。"""
    for _ in range(rounds):
        if written >= total:
            break
        headers = dict(_headers(url, referer))
        headers["Range"] = f"bytes={written}-"
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", None) or resp.getcode()
                if status != 206:
                    # 服务端不支持 Range：从头重下一次
                    got = 0
                    with open(dest_path, "wb") as fh:
                        while True:
                            chunk = resp.read(512 * 1024)
                            if not chunk:
                                break
                            fh.write(chunk)
                            got += len(chunk)
                    if got <= written:
                        break
                    written = got
                    continue
                before = written
                with open(dest_path, "ab") as fh:
                    while True:
                        chunk = resp.read(512 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        written += len(chunk)
                if written <= before:
                    break
        except Exception:  # noqa: BLE001
            continue
    return written


def download_video_to_file(urls: Any, dest_path: str, timeout_ms: int) -> int:
    """下载视频到本地文件并返回写入字节数。

    - urls 支持单地址或镜像列表；
    - 先并发探测（自动试 Referer）选最快镜像并记住可用 Referer；
    - ≥4MiB 且支持 Range → 多片并发，每片断流续传、失败换 Referer/镜像；
    - 否则单连接，失败换 (镜像, Referer) 组合重试，最多 3 次。
    """
    candidates = _as_url_list(urls)
    if not candidates:
        raise RuntimeError("没有可用的视频地址")
    timeout = timeout_ms / 1000.0
    probed = _probe_all(candidates)
    usable = [(u, v) for u, v in probed.items() if v[0] > 0]
    if usable:
        usable.sort(key=lambda item: item[1][2])
        best_url, (total, supports_range, _elapsed, best_referer) = usable[0]
    else:
        best_url, total, supports_range, best_referer = candidates[0], 0, False, None
    referers: Dict[str, Optional[str]] = {u: v[3] for u, v in probed.items() if v[0] > 0}
    if best_referer is not None:
        referers[best_url] = best_referer
    ordered = [best_url] + [u for u in candidates if u != best_url]

    # 单连接（小文件或不支持 Range）
    if not supports_range or total < SEG_MIN_FILE_BYTES:
        attempts: List[Tuple[str, Optional[str]]] = []
        for url in ordered:
            for referer in _referer_order(url):
                attempts.append((url, referer))
        last_exc: Optional[BaseException] = None
        for url, referer in attempts[:6]:
            written = 0
            try:
                req = urllib.request.Request(url, headers=_headers(url, referer))
                with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest_path, "wb") as fh:
                    while True:
                        chunk = resp.read(512 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        written += len(chunk)
                if total and written < total:
                    written = _resume_fill(url, referer, dest_path, written, total, timeout)
                if total and written != total:
                    raise RuntimeError(f"大小不符: {written}/{total}")
                return written
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
        raise RuntimeError(f"下载失败: {last_exc}")

    # 分片并发 + 断流续传
    workers = min(SEG_MAX_WORKERS, max(2, -(-total // SEG_TARGET_BYTES)))
    step = -(-total // workers)
    ranges = [(s, min(s + step, total) - 1) for s in range(0, total, step)]

    with open(dest_path, "wb") as fh:
        fh.truncate(total)

    def fetch(index: int, start: int, end: int) -> None:
        seg_timeout = max(15.0, (end - start + 1) / SEG_MIN_SPEED_BPS)
        rotated = ordered[index % len(ordered):] + ordered[:index % len(ordered)]
        _download_range_resume(
            rotated, dest_path, start, end, seg_timeout, referers=referers
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(ranges)) as pool:
        futures = [pool.submit(fetch, i, s, e) for i, (s, e) in enumerate(ranges)]
        for fut in futures:
            fut.result()

    size = os.path.getsize(dest_path)
    if total and size != total:
        raise RuntimeError(f"文件大小校验失败: {size}/{total}")
    return size
