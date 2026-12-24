"""Read-only recovery after a single approved new-chat click, with delayed business identity.

The model may authorize a provisional first question only within the original
grant and the local transition proof. No recovery action here can mutate the page.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from time import monotonic

from . import (cycle_dynamic, cycle_environment as sessions, cycle_first_turn as first, cycle_ui_decision,
               cycle_ui_runner as runner, cycle_ui_sight, cycle_ui_vision as vision)


_DIALOG = 'dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]'
_REPLACED = "新建后页面文档已切换，无法确认本次会话，未重复点击。"
_UNCHANGED = "点击新建后未观察到标题重置或旧消息清空，无法确认新会话，未重复点击或发送。"


@dataclass(frozen=True)
class Surface:
    signal: str
    title: str
    messages: bool
    editor: bool
    loading: bool
    blocked: bool

    def summary(self):
        return dict(title=self.title, messages=self.messages, empty_editor=self.editor,
                    loading=self.loading, blocked=self.blocked, welcome=self.signal == "welcome")


async def _surface(page, scope, probe):
    await sessions._check_page(page, scope)
    signal = await page.evaluate(first._STATE)
    title = await sessions._title(page)
    if title is None:
        status = "missing"
    elif title.strip() and (cycle_dynamic._PLACEHOLDER.fullmatch(title.strip())
                            or cycle_dynamic._TITLE_LOADING.fullmatch(title.strip())
                            or title.strip().rstrip(".。…") in {"标题生成中", "会话标题生成中", "对话标题生成中"}):
        status = "loading"
    elif not sessions.placeholder(title):
        status = "populated"
    elif probe.env.initial_title is not None and title != probe.env.initial_title:
        status = "mismatch"
    else:
        status = "default" if title else "empty"
    return Surface(signal, status, bool(await page.locator(sessions._SURFACE_MESSAGES).filter(visible=True).count()),
                   bool(await first._editor(page, "")), not signal or status == "loading" or bool(scope.pending),
                   bool(await page.locator(_DIALOG).filter(visible=True).count()))


def _evidence(before, after, visual, stable):
    reset = before.title == "populated" and after.title in {"empty", "default"}
    cleared = before.messages and not after.messages
    evidence = dict(title_reset=reset, messages_cleared=cleared,
                    visual_changed=visual["changed"], empty_editor=after.editor,
                    empty_surface=not after.messages, loading=after.loading, blocked=after.blocked,
                    unchanged=not (reset or cleared), stable=stable)
    # A movement, animation, or an already empty editor cannot establish a reset.
    # Require a corroborating visual change or independent semantic transitions.
    corroborated = (reset and visual["title_changed"] or
                    cleared and (visual["body_changed"] or visual["layout_changed"]) or
                    (reset and cleared))
    safe = (corroborated and stable and not before.loading and not before.blocked
            and not after.blocked and not after.loading and after.editor
            and not after.messages and after.title in {"empty", "default"} and after.signal == "unknown")
    return [key for key, value in evidence.items() if value], bool(safe)


def _reason(after):
    if after.blocked:
        return "新建后仍有弹窗遮挡，未在遮挡状态下发送。"
    if after.loading:
        return "新建后页面仍在更新或存在冲突状态，未重复点击。"
    if after.messages:
        return "新建后消息区仍有内容，未在旧会话发送。"
    if not after.editor:
        return "新建后未确认唯一可用的空输入框，未填写或发送。"
    if after.title == "missing":
        return "新建后缺少可核对的会话标题，未发送。"
    if after.title == "mismatch":
        return "新会话标题与约定的初始标题不符，未发送消息。"
    if after.title == "populated":
        return _UNCHANGED
    return "会话切换证据不足，无法确认独立新会话，未重复点击或发送。"


async def _view(page, scope, goal, state, choices, feedback):
    # The normal observer checks the page origin and login surface again. These
    # controls are strictly contextual. No IDs are actionable in this request.
    items = await cycle_ui_sight.observe(page, scope, "inspect")
    controls = [dict(id=f"s{i}", role=item.role, label=item.label, zone=item.zone, actions=[])
                for i, item in enumerate(items, 1)]
    return dict(goal=goal, state=state, choices=choices, feedback=feedback, recent=scope.navigator.recent[-6:],
                controls=controls, target="", experience=[])


class Transition:
    """State kept only between observing the new-chat button and pinning a fresh page."""
    def __init__(self, probe, document, before, frame):
        self.probe = probe
        self.document = document
        self.before = before
        self.frame = frame

    @classmethod
    async def start(cls, page, scope, probe):
        if not (probe and scope.navigator and scope.allow_writes and probe.env.can_defer):
            return None
        if await sessions._active(page, strict=True):
            return None
        before = await _surface(page, scope, probe)
        frame = await vision.capture(page, scope)
        if before != await _surface(page, scope, probe) or await sessions._active(page, strict=True):
            raise runner._Unavailable("点击前会话正在切换，未在变化的页面上新建会话。")
        if before.loading or before.blocked:
            raise runner._Unavailable("新建前页面仍在更新或有弹窗遮挡，未操作会话。")
        return cls(probe, await page.evaluate_handle("document"), before, frame)

    async def _still_unmarked(self, page, scope):
        await sessions._check_page(page, scope)
        if not await self.document.evaluate("d => d === document"):
            raise runner._Unavailable(_REPLACED)
        if await sessions._active(page, strict=True):
            return False
        return await page.evaluate(first._STATE) not in ("explicit", "route", "welcome")

    async def recover(self, page, scope):
        """Return False if standard ID/blank-page verification can take over."""
        nav, probe = scope.navigator, self.probe
        feedback = "new_clicked_once"
        invalid = waits = checks = 0
        visual_used = False
        route = page.url
        await asyncio.sleep(.15)
        for _ in range(6):
            if not await self._still_unmarked(page, scope):
                return False
            if page.url != route:
                raise runner._Unavailable(_REPLACED)
            current = await _surface(page, scope, probe)
            image = await vision.capture(page, scope)
            await asyncio.sleep(.18)
            after = await _surface(page, scope, probe)
            if not await self._still_unmarked(page, scope):
                return False
            comparison = vision.compare(self.frame, image)
            flags, safe = _evidence(self.before, after, comparison, current == after)
            choices = ["stop"]
            if safe:
                choices.append("proceed")
            if checks < 2:
                choices.append("recheck")
            if waits < 2:
                choices.append("wait")
            if comparison["available"] and not visual_used:
                choices.append("visual")
            if len(choices) == 1:
                break
            state = dict(before=self.before.summary(), after=after.summary(), visual=comparison,
                         stable=current == after, new_clicked=True, awaiting_first_send=True,
                         reset_pending=not safe and not checks and not waits and not visual_used)
            observation = await _view(page, scope, "verify_new", state, choices, feedback)
            diagram = vision.pair(self.frame, image) if nav.vision else None
            editor = await first.editor_handle(page) if safe else None
            try:
                result = await nav._request(scope, observation, diagram=diagram, evidence=flags)
            except cycle_ui_decision.ImageRejected:
                feedback = "image_rejected_use_local"
                continue
            await sessions._check_page(page, scope)
            row = nav.trace[-1]
            if not result or result["id"] or result["action"] not in choices:
                invalid += 1
                if invalid > 1:
                    raise runner._Unavailable(_reason(after))
                feedback = "invalid_choice"
                continue
            action = result["action"]
            if action == "stop":
                row["outcome"] = "stopped"
                why = "模型未确认新会话，未发送问题。" if safe else _reason(after)
                raise runner._Unavailable(why)
            nav.recent.append(action)
            if action == "proceed":
                # The model can be slow. Never accept a decision about a previous
                # document, an earlier title state or an editor with a new draft.
                if (not await self._still_unmarked(page, scope) or page.url != route
                        or after != await _surface(page, scope, probe) or not await first.same_editor(page, editor)):
                    row["outcome"] = "changed"
                    feedback = "page_changed"
                    continue
                probe.transition = True
                if not await probe.pin(page, scope, unmarked=True):
                    probe.transition = False
                    row["outcome"] = "changed"
                    feedback = "fresh_state_changed"
                    continue
                if (not await self._still_unmarked(page, scope) or route != page.url
                        or after != await _surface(page, scope, probe) or not await first.same_editor(page, editor)):
                    raise runner._Unavailable("核验期间会话页面已切换，未继续首问。")
                probe.route, probe.editor = route, editor
                nav.provisional = True
                probe.decision = row
                row["outcome"] = "selected"
                row["evidence"].append("pending_id")
                nav.notify("页面已重置，模型选择继续首问。仅发送一次，随后核验新的独立会话标识。")
                return True
            row["outcome"] = "observed"
            if action == "visual":
                visual_used = True
                nav.notify("模型选择重新比对新建前后的画面，未重复点击。")
                await asyncio.sleep(.35)
                feedback = "visual_refreshed"
            elif action == "recheck":
                checks += 1
                nav.notify("模型选择复查标题、消息区和输入框，未重复点击。")
                end = monotonic() + 1.6
                while monotonic() < end:
                    await asyncio.sleep(.15)
                    if (not await self._still_unmarked(page, scope) or
                            after != await _surface(page, scope, probe)):
                        break
                feedback = "state_rechecked"
            else:
                waits += 1
                nav.notify("模型选择等待页面更新后重新观察。")
                await asyncio.sleep(.65 * waits)
                feedback = "waited"
        raise runner._Unavailable(_reason(after))


async def extend_identity_check(page, scope):
    """The question has been sent. At most one extra read-only observation window."""
    nav = scope.navigator
    state = dict(submitted=True, reply_received=True, waiting_for_id=True)
    view = await _view(page, scope, "verify_identity", state, ["wait", "recheck", "stop"], "identity_pending")
    decision = await nav._request(scope, view, evidence=["pending_id"])
    await sessions._check_page(page, scope)
    if not decision or decision["action"] not in {"wait", "recheck"}:
        if decision:
            nav.trace[-1]["outcome"] = "stopped"
        return 0
    nav.trace[-1]["outcome"] = "observed"
    nav.notify("首问已发出，仅延长观察以核对新会话标识，未重复发送。")
    return 3 if decision["action"] == "recheck" else 1.5
