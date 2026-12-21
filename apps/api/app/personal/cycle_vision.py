"""Optional, advisory selection among already approved navigation controls."""
from __future__ import annotations

import base64
from io import BytesIO
import json
import math
from typing import TYPE_CHECKING, Callable

from PIL import Image, ImageDraw, ImageFont

from . import cycle_runner, node_output, provider
from .storage import encode

if TYPE_CHECKING:
    from .cycle_perception import Control

_ROLES = frozenset({"link", "button", "tab", "menuitem", "summary"})
# Only these fixed enum keys can leave the device. In particular, never use
# a page label, goal excerpt, HTML id, URL or a candidate ref as model text.
_TOPICS = {
    "配送": ("配送", "物流", "运送", "运单", "发货", "送货", "快递", "delivery", "shipping", "logistics", "shipment"),
    "城市": ("城市", "city", "cities"),
    "运费": ("运费", "freight"),
    "订单": ("订单", "订购", "order"),
    "商品": ("商品", "产品", "物料", "product", "catalog"),
    "库存": ("库存", "仓库", "仓储", "stock", "inventory"),
    "客户": ("客户", "顾客", "customer"),
    "财务": ("财务", "费用", "账单", "报销", "finance", "billing"),
    "发票": ("发票", "开票", "invoice"),
    "报表": ("报表", "统计", "分析", "report", "analytics"),
    "项目": ("项目", "project"),
    "任务": ("任务", "待办", "task"),
    "工单": ("工单", "报修", "ticket"),
    "合同": ("合同", "contract"),
    "报销": ("报销", "expense"),
    "查询": ("查询", "查找", "搜索", "检索", "search", "lookup"),
    "详情": ("详情", "明细", "detail"),
    "工作台": ("工作台", "首页", "dashboard", "home"),
    "菜单": ("菜单", "全部应用", "导航", "menu"),
    "帮助": ("帮助", "指南", "说明", "help", "guide"),
}
_RULES = (
    '你是 nasus 的导航复核员。只根据匿名布局图和主题分类，在本机筛选的候选中辨认最可能打开目标业务页面或展开菜单的入口。'
    '图中是当前可见入口的边界和局部编号，下方列出角色。注意主导航、侧边栏、标签组与正文区的布局区别。'
    '不得编造页面内容、动作、网址或判断测试结果。只返回 JSON 对象 {"choice":1}，choice 为一个图中编号。'
    '若无法区分或没有合适入口，返回 {"choice":0}。'
)


def _topics(text):
    normalized = text.casefold()
    return [topic for topic, words in _TOPICS.items() if any(word in normalized for word in words)]


def _layout(width, height, candidates):
    """Start with a blank canvas. Neither page pixels nor text can reach the image."""
    if not (0 < width <= 16384 and 0 < height <= 16384):
        raise ValueError
    scale = min(960 / width, 640 / height)
    w, h = round(scale * width), round(scale * height)
    if min(w, h) < 64:
        raise ValueError
    cols = min(5, max(1, w // 140))
    legend_rows = (len(candidates) + cols - 1) // cols
    canvas = Image.new("RGB", (max(w, 140), h + 12 + 34 * legend_rows), "#ffffff")
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=17)
    draw.rectangle((0, 0, w - 1, h - 1), fill="#f2f6fb", outline="#aab7ca")
    for n, item in enumerate(candidates, 1):
        x, y, dx, dy = item.box
        if not all(math.isfinite(value) for value in item.box) or dx <= 0 or dy <= 0:
            raise ValueError
        left, top = max(0, x), max(0, y)
        right, bottom = min(width, x + dx), min(height, y + dy)
        if left >= right or top >= bottom:
            raise ValueError
        box = tuple(round(value * scale) for value in (left, top, right, bottom))
        draw.rectangle(box, outline="#1856a4", fill="#c8ddfe", width=2)
        cx = min(w - 13, max(13, (box[0] + box[2]) // 2))
        cy = min(h - 13, max(13, (box[1] + box[3]) // 2))
        draw.ellipse((cx - 12, cy - 12, cx + 12, cy + 12), fill="#163c73")
        draw.text((cx, cy), str(n), fill="white", anchor="mm", font=font)
        row, col = divmod(n - 1, cols)
        draw.text((8 + col * 140, h + 12 + row * 34), f"{n}  {item.role}", fill="#163c73", font=font)
    with BytesIO() as data:
        canvas.save(data, format="PNG")
        return "data:image/png;base64," + base64.b64encode(data.getvalue()).decode("ascii")


def _decision(reply, candidates):
    if reply.tool_calls or not isinstance(reply.content, str) or len(reply.content) > 128:
        raise ValueError
    data = json.loads(reply.content, object_pairs_hook=cycle_runner._object)
    if (not isinstance(data, dict) or set(data) != {"choice"} or type(data["choice"]) is not int
            or not 0 <= data["choice"] <= len(candidates)):
        raise ValueError
    index = data["choice"]
    return candidates[index - 1].ref if index else None


def choose(ws, cycle: dict, goal: str, candidates: tuple[Control, ...],
           notify: Callable[[str], None]) -> str | None:
    """One optional analysis call. Caller revalidates the selected live control."""
    if cycle.get("explore") is not True or cycle.get("visual_assist") is not True:
        return None
    if not 2 <= len(candidates) <= 8:
        return None
    if (any(c.nav is not True or c.disabled is not False or c.role not in _ROLES or not c.ref
            for c in candidates) or len({c.ref for c in candidates}) != len(candidates)):
        return None
    try:
        from . import agent_model, agent_service

        # Both anonymous and explicitly approved browser tabs use this viewport.
        layout = _layout(1280, 800, candidates)
        hints = {"goal": _topics(goal), "candidates": [
            {"number": n, "role": c.role, "topics": _topics(c.name)}
            for n, c in enumerate(candidates, 1)]}
        prompt = [{"type": "text", "text": encode(hints)},
                  {"type": "image_url", "image_url": {"url": layout}}]
        body = {"messages": [{"role": "system", "content": _RULES},
                             {"role": "user", "content": prompt}],
                "max_tokens": 128, "response_format": {"type": "json_object"}}
        reference = cycle["_model"]
        with ws.transaction() as db:
            config = agent_service.load_model(db, reference)
        key = ws.model_keys.get(reference)
        if not key:
            raise ValueError
    except Exception:
        notify("未能准备匿名布局图或分析模型，继续本机选路。")
        return None

    notify(f"正在复核 {len(candidates)} 个可选入口的布局示意图和主题分类，不发送网页截图。")
    recorder = node_output.Recorder("vision", lambda **e: notify(e["text"]) if e["kind"] == "progress" else None)
    recorder.protect(key)
    try:
        # Surface only structured progress counters, never the raw model reply.
        with recorder.bind(), node_output.structured():
            reply = agent_model._complete(config, key, body, role="generator")
        ref = _decision(reply, candidates)
    except provider.ModelError as error:
        notify("视觉复核结果未知，可能已计费，未自动重发。" if error.unknown else
               "分析模型未返回有效视觉建议，继续本机选路。")
        return None
    except Exception:
        notify("视觉建议未通过候选校验，继续本机选路。")
        return None
    notify("已取得候选编号，执行前将重新核对入口。" if ref else "视觉复核无法区分入口，继续本机选路。")
    return ref
