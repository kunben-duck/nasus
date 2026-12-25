"""Goal-driven session preparation across immediate, missing and delayed identity.

A single approved click may be followed by observation or dismissal of an
onboarding overlay. No recovery plan can create or send a second time.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from time import monotonic

from . import cycle_ui_scene
from .cycle_ui_goals import Recovery, independent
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
    scene: cycle_ui_scene.Scene = cycle_ui_scene.Scene()

    def summary(self):
        return dict(title=self.title, messages=self.messages, empty_editor=self.editor,
                    loading=self.loading, blocked=self.blocked, welcome=self.signal == "welcome",
                    scene=self.scene.summary())


async def _surface(page, scope, probe):
    await sessions._check_page(page, scope)
    signal = await page.evaluate(first._STATE, True)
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
    scene = await cycle_ui_scene.read(page)
    messages = scene.prior_content or await sessions.has_messages(page)
    return Surface(signal, status, messages,
                   bool(await first._editor(page, "")), not signal or status == "loading" or bool(scope.pending),
                   bool(await page.locator(_DIALOG).filter(visible=True).count()), scene)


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
    state["accessible_roles"] = await cycle_ui_scene.roles(page)
    controls = [dict(id=f"s{i}", role=item.role, label=item.label, zone=item.zone, actions=[])
                for i, item in enumerate(items, 1)]
    return dict(goal=goal, state=state, choices=choices, feedback=feedback, recent=scope.navigator.recent[-6:],
                controls=controls, target="", experience=[])


async def extend_identity_check(page, scope):
    """The question has been sent. At most one extra read-only observation window."""
    nav = scope.navigator
    state = dict(submitted=True, reply_received=True, waiting_for_id=True)
    view = await _view(page, scope, "verify_identity", state, ["wait", "recheck", "stop"], "identity_pending")
    decision = await nav._request(scope, view, evidence=["waiting_id"])
    await sessions._check_page(page, scope)
    if not decision:
        # This is the single, post-send read window. A missing model decision
        # may delay the check, never provide an identity or trigger a send.
        nav.local_review("identity")
        return 3
    if decision["action"] not in {"wait", "recheck"}:
        nav.trace[-1]["outcome"] = "stopped"
        return 0
    nav.trace[-1]["outcome"] = "observed"
    nav.notify("首问已发出，仅延长观察以核对新会话标识，未重复发送。")
    return 3 if decision["action"] == "recheck" else 1.5


async def _pane(page):
    areas = page.locator("main,[role=main]").filter(visible=True)
    if await areas.count() == 1:
        return await areas.element_handle(timeout=500)


async def _capture(page, scope):
    async with scope.capture_lock:
        if scope.navigator.screenshot:
            return await vision.capture(page, scope, pixels=True)
        return await vision.capture(page, scope)


class BeforeClick(runner._Unavailable):
    """The target became stale before any business action was attempted."""


# Sample a fleeting welcome state between slow screenshots and remote decisions.
# Only the actual trusted click arms this observer. No text or ID is retained.
_WATCH = r"""(button, {fields, messages, excluded}) => {
    const visible = el => !el.closest(excluded) && el.getClientRects().length &&
        el.checkVisibility({opacityProperty:true,visibilityProperty:true});
    const read = """ + first._STATE + r""";
    let editor = null;
    const observe = () => {
        if (editor || read() !== 'welcome' || Array.from(document.querySelectorAll(messages)).some(visible)) return;
        const candidates = Array.from(document.querySelectorAll(fields)).filter(visible);
        if (candidates.length !== 1) return;
        const field = candidates[0];
        if (!field.matches(':disabled,[readonly]') && (field.value ?? field.innerText) === '') editor = field;
    };
    const observer = new MutationObserver(observe);
    const start = e => {
        if (!e.isTrusted || !e.composedPath().includes(button) || read() === 'welcome') return;
        observer.observe(document.body, {subtree:true,childList:true,attributes:true,
            attributeFilter:['class','hidden','data-testid','aria-hidden','aria-busy']});
    };
    document.addEventListener('click',start,{capture:true,once:true});
    return {matches: node => node && editor === node && node.isConnected,
            close: () => { observer.disconnect(); document.removeEventListener('click',start,true); }};
}"""


class Transition:
    """Hold private DOM handles and old IDs locally. Send only state categories."""
    def __init__(self, probe, marker, before, document, pane, editor, frame):
        self.probe = probe
        self.marker = marker
        self.before = before
        self.document = document
        self.pane = pane
        self.editor = editor
        self.frame = frame
        self.welcome = self.watch = None
        self.plan = Recovery()
        self.survey = None

    @classmethod
    async def run(cls, page, scope, env, probe, handle):
        from playwright.async_api import Error
        from contextlib import suppress
        if not scope.allow_writes or scope.phase != "prepare":
            raise runner._Unavailable("缺少会话准备授权，未进行新建操作。")
        probe = probe or first.FirstTurn(env)
        probe.flexible = probe.allow_missing = False
        probe.prior.update(await first.history(page))
        previous = await sessions._active(page, strict=True)
        if previous:
            probe.prior.add(previous)
        before = await _surface(page, scope, probe)
        if before.blocked or before.loading:
            raise BeforeClick("点击前页面正在切换或有弹窗，未操作会话。")
        doc = await page.evaluate_handle("document")
        pane = await _pane(page)
        editor = await first.editor_handle(page)
        watch = None
        try:
            frame = await _capture(page, scope)
            if (before != await _surface(page, scope, probe)
                    or await sessions._active(page, strict=True) != previous
                    or not await doc.evaluate("doc => doc === document")):
                raise BeforeClick("点击前会话正在切换，未在变化的页面上新建会话。")
            session = cls(probe, previous, before, doc, pane, editor, frame)
            env.emit("只点击一次新建，随后根据会话区域、标题和标识变化调整核验方式。")
            if env.can_defer and before.signal != "welcome":
                from . import cycle_chat_controls
                watch = session.watch = await handle.evaluate_handle(_WATCH, dict(
                    fields=cycle_chat_controls._FIELD, messages=sessions._SURFACE_MESSAGES,
                    excluded=sessions._SURFACE_EXCLUDE))
            await scope.navigator.activate_new(page, scope, handle)
            await session.recover(page, scope)
        finally:
            if watch:
                with suppress(Error):
                    await watch.evaluate("w => w.close()")
            for item in (doc, pane, editor, watch):
                if item:
                    with suppress(Error):
                        await item.dispose()

    async def sample(self, page, scope):
        await sessions._check_page(page, scope)
        if not await self.document.evaluate("d => d === document"):
            raise runner._Unavailable(_REPLACED)
        marker = await sessions._active(page, strict=True)
        current = await _surface(page, scope, self.probe)
        if (current.signal == "welcome" and self.before.signal != "welcome" and not current.messages
                and current.editor and not current.blocked and not current.loading):
            # The panel may vanish during model inference or selection. Associate
            # the observation with the actual editor, never a different document.
            if not self.welcome:
                self.welcome = await first.editor_handle(page)
        return current, marker, page.url

    async def classify(self, page, current, marker, comparison, stable):
        proof, base = _evidence(self.before, current, comparison, stable)
        evidence = set(proof)
        env = self.probe.env
        identity = ("absent" if not marker else "stale" if marker == self.marker else
                    "history" if marker in self.probe.prior else "fresh")
        if identity == "history":
            raise runner._Unavailable("新建后页面指向其他历史会话，未在该会话中发送。")
        if identity == "stale":
            evidence.add("stale_id")
        if identity == "fresh":
            evidence.add("fresh_id")
        welcome = self.welcome and await first.same_editor(page, self.welcome)
        if not welcome and self.watch and current.editor:
            editor = await first.editor_handle(page)
            welcome = editor and await self.watch.evaluate("(w, node) => w.matches(node)", editor)
        if welcome:
            evidence.add("welcome")
        ready = current.signal in {"explicit", "route"} and current.signal != self.before.signal
        if ready:
            evidence.add("ready")
        # An unrelated re-render of only the editor is not a new conversation.
        if (self.pane and self.editor and current.editor and self.before.editor
                and not await self.pane.evaluate("e => e.isConnected")
                and not await self.editor.evaluate("e => e.isConnected")):
            pane, editor = await _pane(page), await first.editor_handle(page)
            if pane and editor and await pane.evaluate("(root, control) => root.contains(control)", editor):
                evidence.add("composer_reset")
        absent = current.title == "missing"
        if absent:
            evidence.add("title_absent")
        # A newly visible, passive invitation belongs to the same main pane as
        # the verified editor. A banner, placeholder or changed pixels alone cannot qualify.
        if current.scene.intro and not self.before.scene.intro:
            evidence.add("new_invitation")
        if "messages_cleared" in evidence and (comparison["body_changed"] or comparison["layout_changed"]):
            evidence.add("surface_changed")
        if self.plan.attempts:
            evidence.add("replanned")
        if self.survey is not None:
            evidence.add("surveyed")
        clean = (stable and not current.messages and not current.blocked and not current.loading
                 and current.title in {"missing", "empty", "default"}
                 and (not absent or env.initial_title is None))
        if identity == "fresh":
            # Existing-chat setup, uploads and multi-turn plans always require
            # a new business ID. They cannot proceed on deferred evidence.
            safe = clean and (not env.can_defer or current.editor)
            if safe and absent and env.can_defer and not (welcome or ready):
                evidence.add("assess_reset")
        elif not env.can_defer or not clean or not current.editor or current.signal == "active":
            safe = False
        elif identity == "stale":
            # A stale DOM badge is never an ID to bind. A canonical old-chat
            # route, uncleared messages or a mere input redraw veto submission.
            on_chat = await page.evaluate(r"""() => {
                const path = /^#!?\//.test(location.hash) ? location.hash.split('?')[0] : location.pathname;
                return /\/(?:chats?|conversations?|c)\/(?!new\/?$)[^/]+\/?$/i.test(path)
                    || !!(""" + sessions._ROUTE_ID + """)(location);
            }""")
            safe = not on_chat and independent(evidence) and (
                "messages_cleared" in evidence or comparison["title_changed"])
            if safe and absent:
                evidence.add("assess_reset")
        else:
            established = base or welcome or ready or ("composer_reset" in evidence and not absent) or (
                "title_reset" in evidence and ("messages_cleared" in evidence or comparison["title_changed"]))
            safe = established or (independent(evidence) and bool(evidence & {
                "composer_reset", "new_invitation", "surface_changed"}))
            if safe and not established:
                evidence.add("assess_reset")
        if safe:
            evidence.discard("unchanged")
        return evidence, bool(safe), identity

    async def commit(self, page, scope, sample, editor, evidence, row):
        after, marker, route = sample
        probe, nav = self.probe, scope.navigator
        if await self.sample(page, scope) != sample:
            return False
        if "assess_reset" in evidence:
            if not independent(evidence) or not await first.same_editor(page, editor):
                return False
            row["evidence"].append("model_confirmed")
        if "fresh_id" in evidence:
            if after.title == "missing" and probe.env.can_defer:
                # A preallocated ID cannot substitute for a missing precondition.
                # Store absence only with an independently verified fresh surface.
                if not editor or not await first.same_editor(page, editor):
                    return False
                probe.env.absent_on_entry = True
            if marker in probe.prior:
                return False
            probe.env.bind(scope, marker)
            row["evidence"].append("prebound_id")
            row["outcome"] = "selected"
            return True
        if not await first.same_editor(page, editor):
            return False
        probe.stale = marker
        probe.allow_missing = "title_absent" in evidence
        probe.transition = probe.flexible = True
        if not await probe.pin(page, scope):
            return False
        if (route != page.url or (after.title == "missing") != probe.title_absent
                or not await first.same_editor(page, editor)
                or not await self.document.evaluate("doc => doc === document")):
            raise runner._Unavailable("确认期间页面或编辑器已变化，未继续首问。")
        probe.route, probe.editor = route, editor
        nav.provisional = True
        probe.decision = row
        row["outcome"] = "selected"
        row["evidence"].append("pending_id")
        nav.notify("页面已重置，模型选择继续首问。仅发送一次，随后核验新的独立会话标识。")
        return True

    async def recover(self, page, scope):
        nav, plan = scope.navigator, self.plan
        for _ in range(7):
            sample = await self.sample(page, scope)
            if sample[0].blocked and not plan.attempts.get("uncover"):
                # Never authorize arbitrary dialog clicks. Only the same
                # non-sensitive onboarding controls as during normal exploration.
                controls = await cycle_ui_sight.observe(page, scope, "uncover")
                if any("dismiss" in c.actions for c in controls):
                    await nav.pick(page, scope, "uncover")
                    plan.record("uncover", "overlay_dismissed")
                    continue
            image = await _capture(page, scope)
            await asyncio.sleep(.31)
            updated = await self.sample(page, scope)
            current, marker, route = updated
            comparison = vision.compare(self.frame, image)
            flags, safe, identity = await self.classify(page, current, marker, comparison, updated == sample)
            assess = "assess_reset" in flags
            choices = plan.choices(safe, comparison["available"], assess=assess,
                                   survey=not safe and not current.loading and not current.blocked)
            reason = _reason(current)
            if current.title == "missing" and self.probe.env.initial_title is None and not safe and (
                    current.editor and not current.messages and not current.loading and not current.blocked):
                reason = "未定位首问前标题，也没有足够的独立会话切换证据。已保留现有页面，未发送问题。"
            if not self.probe.env.can_defer and identity != "fresh":
                reason = "当前计划包含首问以外的操作，必须先取得新的会话标识，未继续执行。"
            elif identity == "stale" and not safe and not current.messages:
                reason = "旧会话标识仍在，缺少独立的会话重置证据，未在历史会话中发送。"
            if updated != sample:
                reason = "新建后页面未稳定，无法确认本次会话，未重复点击或发送。"
            if len(choices) == 1:
                break
            state = dict(before=self.before.summary(), after=current.summary(), visual=comparison,
                         stable=updated == sample, new_clicked=True, identity=identity,
                         awaiting_first_send=self.probe.env.can_defer, welcome_seen="welcome" in flags,
                         composer_reset="composer_reset" in flags, reset_pending=not safe and not plan.attempts,
                         obstacle=_obstacle(current, identity, updated == sample),
                         evidence=sorted(flags), observations=self.survey,
                         remaining_checks={k: n - plan.attempts.get(k, 0) for k, n in (
                             ("wait", 2), ("recheck", 2), ("visual", 1), ("survey", 1))})
            observation = await _view(page, scope, "verify_new", state, choices, plan.feedback)
            editor = await first.editor_handle(page) if safe and current.editor else None
            diagram = vision.pair(self.frame, image) if nav.vision else None
            # Legacy grants only cover this transition. New adaptive grants
            # use pixels here only for an uncertain, stable reset.
            use_pixels = nav.screenshot and (not nav.adaptive or (
                updated == sample and not current.blocked and not current.loading and (not safe or assess)))
            screenshot = vision.screenshot_pair(self.frame, image) if use_pixels else None
            state["image_mode"] = "screenshot" if screenshot else "diagram" if diagram else "local"
            try:
                result = await nav._request(scope, observation, diagram=diagram, screenshot=screenshot, evidence=flags)
            except cycle_ui_decision.ImageRejected:
                plan.record("image", "image_rejected_use_local")
                continue
            await sessions._check_page(page, scope)
            row = nav.trace[-1]
            if not result or result["id"] or result["action"] not in choices:
                failures = plan.record("invalid", "invalid_choice")
                if failures > 2:
                    raise runner._Unavailable(row["diagnostic"] + "会话核验纠错已达上限，未重复点击或发送。")
                # Spend only a remaining read-only check, never infer a reset or
                # convert a bad reply into consent to proceed. Resample before
                # asking for another decision and keep the real failed trace.
                reads = ("recheck", "survey") if failures == 1 else ("survey", "recheck")
                action = next((item for item in reads if item in choices), None)
                if not action:
                    continue
                nav.local_review(action)
            else:
                action = result["action"]
            if action == "stop":
                row["outcome"] = "stopped"
                row["diagnostic"] = "模型未确认新会话，未发送问题。" if safe else reason
                raise runner._Unavailable(row["diagnostic"])
            nav.recent.append(action)
            if action in {"proceed", "confirm_fresh"}:
                if await self.commit(page, scope, updated, editor, flags, row):
                    return
                row["outcome"] = "changed"
                plan.record("changed", "fresh_state_changed")
                continue
            local = bool(row.get("local_review"))
            if not local:
                row["outcome"] = "observed"
            actor = "本机" if local else "模型选择"
            if action == "survey":
                self.survey = await cycle_ui_scene.survey(page)
                plan.record(action, "surveyed")
                nav.notify(actor + "补查主区域可访问性和控件结构，不重复新建。")
            elif action == "visual":
                plan.record(action, "visual_refreshed")
                nav.notify("模型选择重新比对新建前后的画面，未重复点击。")
                await asyncio.sleep(.35)
            elif action == "recheck":
                plan.record(action, "state_rechecked")
                nav.notify(actor + "复查当前会话及输入状态，未重复点击。")
                end = monotonic() + 1.6
                while monotonic() < end:
                    if updated != await self.sample(page, scope):
                        break
                    await asyncio.sleep(.15)
            else:
                await asyncio.sleep(.65 * plan.record(action, "waited"))
        raise runner._Unavailable(reason)


def _obstacle(surface, identity, stable):
    if surface.blocked:
        return "overlay"
    if not stable or surface.loading:
        return "changing"
    if surface.messages:
        return "prior_messages"
    if not surface.editor:
        return "editor"
    if identity == "stale":
        return "old_identity"
    if surface.title in {"missing", "mismatch", "populated"}:
        return "title"
    return "reset"
