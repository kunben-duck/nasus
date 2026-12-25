"""One short-lived, page-grounded decision loop per approved automatic browser case."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from hashlib import sha256
import re

from . import (cycle_environment, cycle_targets, cycle_ui_decision, cycle_ui_sight, cycle_ui_runner as runner,
               model_logs, provider)
from .storage import encode

MAX_CALLS = 32
MAX_MOVES = 7
MODEL_SECONDS = 45
_GOALS = {"locate_title": "核对当前会话标题来源", "uncover": "排除新会话遮挡", "verify_new": "确认新会话", "verify_identity": "核验首问会话", "new": "准备新会话", "agent": "打开 Agent 选择", "option": "选择目标 Agent",
          "composer": "定位消息输入框", "submit": "提交本轮问题", "click": "点击已批准目标",
          "fill": "填写已批准字段", "select": "选择已批准选项", "check": "勾选", "uncheck": "取消勾选",
          "inspect": "核对当前页面"}
_ACTIONS = {**_GOALS, "survey": "补查页面结构", "confirm_fresh": "确认重置后继续首问",
            "observe": "观察页面", "proceed": "继续首问", "recheck": "复查当前页面", "visual": "复核画面变化", "expand": "展开菜单", "hover": "悬浮查看菜单", "dismiss": "关闭引导",
            "ready": "使用经核验的空白页", "enter": "按回车提交", "wait": "等待重查", "stop": "停止",
            "invalid": "无效选择", "error": "模型调用未完成"}
_OUTCOMES = {"adapted": "调整模型请求", "selected": "已核对目标", "observed": "已重新观察", "changed": "页面变化，重新决策",
             "rejected": "拒绝无效选择", "stopped": "已停止", "error": "未确认", "applied": "已执行"}
_EVIDENCE = {"linked_starters": "编辑框关联首问引导", "new_invitation": "主区域出现提问引导", "surface_changed": "消息区画面变化",
             "model_confirmed": "模型已确认独立切换", "surveyed": "已复查页面结构",
             "dynamic_title": "发现变化的标题候选", "title_checked": "已核实当前会话标题来源",
             "stale_id": "旧标识尚未更新", "composer_reset": "输入区域已重建",
             "title_absent": "首问前无标题元素", "fresh_id": "新会话标识已出现", "prebound_id": "已核实预分配的新标识",
             "waiting_id": "等待新标识", "replanned": "已重新规划", "ready": "空白页已确认",
             "title_reset": "标题已重置", "messages_cleared": "旧消息已清空", "empty_editor": "唯一空输入框",
             "empty_surface": "消息区为空", "welcome": "进入欢迎页", "visual_changed": "画面已变化",
             "stable": "页面稳定", "pending_id": "首问后核验标识", "bound_id": "首问后已核实新标识",
             "unchanged": "未确认会话变化", "loading": "页面更新中", "blocked": "有遮挡或验证提示"}
_VISION = {"local": "本机画面对比", "image": "脱敏示意图", "screenshot": "脱敏控件截图"}
_AUX = {"expand", "hover", "dismiss"}
_SUPPORTED = {"agent_trigger": "agent", "agent_choice": "option", "send": "composer",
              **{a: a for a in ("click", "fill", "select", "check", "uncheck")}}
_TIMEOUT = "UI 主控模型请求超时，调用结果未知，可能已计费，未自动重发。"


def goal(step, state):
    if step.action == "click" and state:
        from . import cycle_dynamic
        return _SUPPORTED[cycle_dynamic.click_action(state, step.selector)]
    return _SUPPORTED.get(step.action)


def _target(name):
    # Never send a case value, assertion, locator, arbitrary URL or identifying string.
    from . import cycle_runner
    if not name:
        return ""
    if (not re.fullmatch(r"[\w\u4e00-\u9fff ·（）()\-]{1,36}", name)
            or re.search(r"\d{4}|[a-zA-Z0-9_\-]{24}|密码|验证码|密钥|password|token|secret|credential", name, re.I)):
        raise runner._Unavailable("目标名称不适合提交给模型，未发送页面观察。")
    try:
        cycle_runner._check_input(name)
    except ValueError:
        raise runner._Unavailable("目标名称可能含有敏感信息，未提交给模型。") from None
    return name


def _signature(item):
    return item.role, item.label, item.zone, tuple(item.actions), encode(item.dom), item.visual


def _digest(value):
    return sha256(encode(value).encode()).hexdigest()


async def _check(page, scope):
    await cycle_environment._check_page(page, scope)
    if scope.environment and scope.phase != "prepare":
        await cycle_environment.verify(page, scope)


class Navigator:
    """The model chooses intent and target. Only local code can commit a browser action."""
    budget = MAX_MOVES * (MODEL_SECONDS + 3)

    def __init__(self, ws, reference, experience, notify, *, vision=False, screenshot=False, visual_id=None):
        self.ws = ws
        self.reference = reference
        self.memory = experience
        self.notify = notify
        self.trace = []
        self.title_steps = []
        self.recent = []
        profile = cycle_ui_decision.capabilities(ws, reference).snapshot(full=True)
        self.adaptive = bool(screenshot and not vision and visual_id is not None)
        self.visual_reference = visual_id if self.adaptive and visual_id else reference
        visual = cycle_ui_decision.capabilities(ws, self.visual_reference).snapshot(full=True)
        self.local_only = bool((vision or screenshot) and visual["image"] == "rejected")
        self.visual_plain = visual["json_mode"] == "rejected" or visual["preferred"] == "plain"
        self.visual_expanded = False
        self._selected = {}
        self._tiles = {}
        self.vision = vision and not screenshot and not self.local_only
        self.screenshot = screenshot and not vision and not self.local_only
        self.plain = profile["json_mode"] == "rejected" or profile["preferred"] == "plain"
        self._corrections = {}
        self._switched = set()
        self._image_unstable = False
        self.expanded = False
        self.provisional = False
        self._previous = None

    async def _validate(self, page, scope, handle, kind, *, editor=None):
        from playwright.async_api import Error

        await _check(page, scope)
        for item in await cycle_ui_sight.observe(page, scope, kind, editor=editor):
            if kind not in item.actions or self._selected.get(kind) != _signature(item):
                continue
            with suppress(Error):
                if not await item.locator.evaluate("(el, old) => el === old && el.isConnected", handle, timeout=300):
                    continue
                if item.visual or kind in self._tiles:
                    from . import cycle_ui_control_vision as vision
                    shot = await vision.capture(page, scope, [handle])
                    if not shot or vision.tile_digest(shot, 1) != self._tiles.get(kind):
                        raise runner._Unavailable("已选控件的图像已变化或无法再次核实，未点击或重发。")
                return
        raise runner._Unavailable("模型选择的目标在操作前发生变化，未点击或重发。")

    async def _ensure_no_draft(self, page):
        from . import cycle_chat_controls
        if await page.locator(cycle_chat_controls._EDITS).filter(visible=True).evaluate_all(
                "nodes => nodes.some(el => (el.value ?? el.innerText).length)"):
            raise runner._Unavailable("当前输入框仍有草稿，未切换会话。")

    async def prepare_session(self, page, scope, env, probe):
        from .cycle_ui_transition import Transition, BeforeClick
        for attempt in range(2):
            if probe:
                probe.allow_missing = env.initial_title is None
            handle = await self.pick(page, scope, "new", probe=probe,
                                     feedback="page_changed" if attempt else "")
            if handle is None:
                return
            try:
                await Transition.run(page, scope, env, probe, handle)
                return
            except BeforeClick as exc:
                # Only a confirmed pre-click failure can return to discovery.
                self.trace[-1].update(outcome="changed", diagnostic=str(exc))
                if attempt:
                    raise
                self.notify("新建尚未点击，页面发生变化，重新核对当前入口。")
                await asyncio.sleep(.4)
            finally:
                await handle.dispose()

    async def activate_new(self, page, scope, handle):
        from .cycle_ui_transition import BeforeClick
        if not await handle.evaluate("e => e.isConnected"):
            raise BeforeClick("新建入口已重绘，未点击失效控件。")
        await self._validate(page, scope, handle, "new")
        await self._ensure_no_draft(page)
        await cycle_environment._click(page, scope, handle)

    async def validate_composer(self, page, scope, handle):
        if "composer" in self._tiles:
            await self._validate(page, scope, handle, "composer")

    async def validate_submit(self, page, scope, handle, editor):
        await self._validate(page, scope, handle, "submit", editor=editor)
        if not await handle.evaluate("""(button, editor) => {
            const owner = el => el.form || el.closest('form');
            return editor.isConnected && button.isConnected && owner(button) === owner(editor);
        }""", editor):
            raise runner._Unavailable("发送按钮与本轮输入框不属于同一表单，未提交。")

    async def _request(self, scope, observation, *, diagram=None, evidence=None, screenshot=None):
        # A known, completed protocol rejection or safe truncation can change
        # each parameter once. Never repeat an uncertain call or browser action.
        while True:
            scope.check()
            try:
                return await self._attempt(scope, observation, diagram, evidence, screenshot)
            except (cycle_ui_decision.Truncated, cycle_ui_decision.FormatRejected) as exc:
                change = "expanded" if isinstance(exc, cycle_ui_decision.Truncated) else "plain"
                row = self.trace[-1]
                if row.get("model_role") == "visual":
                    change = "visual_" + change
                if getattr(self, change) or len(self.trace) >= MAX_CALLS:
                    raise runner._Unavailable(row["diagnostic"] + " 已停止重试。") from None
                setattr(self, change, True)
                if getattr(scope, "page", None):
                    await cycle_environment._check_page(scope.page, scope)
                row["outcome"] = "adapted"
                message = ("本用例后续决策使用扩大的输出预算，不重复页面操作。" if change.endswith("expanded")
                           else "移除被拒绝的格式参数，仍逐项校验 JSON 决策。")
                self.notify(message)

    def _invalid(self, row, exc, reference, separate):
        """Record only fixed feedback. The caller owns the next live observation."""
        key = (row["step"], row["goal"], reference)
        previous = self._corrections.get(key)
        self._corrections[key] = exc.reason
        code = "empty" if exc.reason == "empty" else "invalid_decision"
        row.update(action="invalid", outcome="rejected", error_code=code,
                   issue=exc.reason, diagnostic=exc.hint)
        # A stale ID is a selection error, not a format incompatibility.
        # At most one mode change per correction sequence, per model.
        malformed = exc.reason not in {"id", "action", "free"}
        cache = cycle_ui_decision.capabilities(self.ws, reference)
        if malformed:
            cache.record("json_mode" if row["json_mode"] else "plain", "unstable")
        if (row["goal"] == "verify_new" and row.get("vision") in {"image", "screenshot"}
                and previous and malformed):
            # A valid transport with unusable choices does not prove the gateway
            # lacks vision. Drop images for this case only, never synthesize a click.
            self.vision = self.screenshot = False
            self._image_unstable = self.local_only = True
            self._corrections[(row["step"], row["goal"], self.reference)] = exc.reason
            self.notify("带图核验多次未得到有效决策，本用例改用本机画面比对和主控模型文本复查。")
        elif key not in self._switched and malformed and len(self.trace) < MAX_CALLS:
            profile = cache.snapshot()
            if row["json_mode"] or profile["json_mode"] != "rejected":
                self._switched.add(key)
                plain = row["json_mode"]
                if separate:
                    self.visual_plain = plain
                else:
                    self.plain = plain
                row["next_mode"] = "plain" if plain else "json_mode"
        change = {"plain": "下次尝试普通文本模式。", "json_mode": "下次尝试 JSON 模式。"}
        self.notify(exc.hint + change.get(row.get("next_mode"), "") + "未执行页面操作。")

    def local_review(self, action):
        """Annotate the rejected call, never count a local read as another model selection."""
        label = {"survey": "补查页面结构", "recheck": "复查会话状态", "observe": "复查可用控件",
                 "identity": "等待会话标识", "title": "复查标题候选"}[action]
        self.trace[-1]["local_review"] = action
        self.notify(f"本机只读复查 · {label}，不点击、不填写、不提交。")

    async def _attempt(self, scope, observation, diagram, evidence, screenshot):
        if len(self.trace) >= MAX_CALLS:
            raise runner._Unavailable("已用完本用例的 UI 模型决策次数，未继续操作。")
        prior = bool(observation["experience"] or observation["state"].get("previous_target"))
        row = dict(step=scope.step, goal=observation["goal"], candidates=len(observation["controls"]),
                   action="error", outcome="error", prior=prior)
        if count := sum(bool(c.get("dom")) for c in observation["controls"]):
            row["dom_nodes"] = count
        if (self.adaptive and screenshot is not None and self.screenshot and row["goal"] in {"new", "composer", "submit"}
                and any("tile" in c for c in observation["controls"])):
            row["vision"] = "screenshot"
            row["vision_reason"] = ("ambiguous_dom" if sum("tile" in c for c in observation["controls"]) > 1
                                    else "insufficient_dom")
        if evidence is not None:
            row["evidence"] = [flag for flag in _EVIDENCE if flag in evidence]
            if screenshot is not None and self.screenshot and row["goal"] == "verify_new":
                row["vision"] = "screenshot"
                if self.adaptive:
                    row["vision_reason"] = "uncertain_reset"
            elif diagram is not None and self.vision and row["goal"] == "verify_new":
                row["vision"] = "image"
            elif observation["state"].get("visual", {}).get("available"):
                row["vision"] = "local"
        # All goals share a single bounded ledger. Only fixed state names
        # and counts, never URLs, page text, IDs or model prose, leave this loop.
        from .cycle_ui_goals import plan
        observation, diagnostic = plan(observation, self.trace, MAX_CALLS, scope=scope)
        from . import cycle_ui_gateway
        row["diagnostic"] = diagnostic
        separate = row.get("vision") == "screenshot" and self.visual_reference != self.reference
        who = "视觉模型" if separate else "UI 主控模型"
        if separate:
            row["model_role"] = "visual"
        reference = self.visual_reference if separate else self.reference
        # A concurrent browser or operator probe may have learned this since
        # the case started. Re-observe without tiles before a text-only call.
        profile = cycle_ui_decision.capabilities(self.ws, reference).snapshot()
        if row.get("vision") in {"image", "screenshot"} and profile["image"] == "rejected":
            self.vision = self.screenshot = False
            self.local_only = True
            self.notify("其他节点已确认该模型拒绝图片，改为本机比对后重新观察。")
            raise cycle_ui_decision.ImageRejected(None)
        expanded = self.visual_expanded if separate else self.expanded
        plain = profile["json_mode"] == "rejected" or (self.visual_plain if separate else self.plain)
        row["output_limit"] = cycle_ui_gateway.EXPANDED_LIMIT if expanded else cycle_ui_gateway.INITIAL_LIMIT
        row["json_mode"] = not plain
        if self.local_only and row["goal"] == "verify_new":
            row["diagnostic"] += (" 带图决策不稳定，改用本机比对。" if self._image_unstable else
                                  " 同一模型近期明确拒绝图像，采用本机比对。")
        if row.get("goal") == "verify_new" and self.screenshot and not self.adaptive and screenshot is None:
            row["diagnostic"] += " 当前画面未满足安全裁剪条件，仅提供本机状态摘要。"
        if observation["feedback"] in {"page_changed", "fresh_state_changed", "invalid_choice",
                                       "observe_after_expand", "observe_after_hover", "observed_change"}:
            if "replanned" not in row.get("evidence", []):
                row.setdefault("evidence", []).append("replanned")
        correction_key = (scope.step, row["goal"], reference)
        correction = self._corrections.get(correction_key)
        if correction:
            row["correcting"] = True
        self.trace.append(row)
        mode = "普通文本" if plain else "JSON"
        stage = "纠错" if correction else "决策"
        business = observation["state"]["plan"].get("business")
        position = f"第 {scope.step}/{len(business['steps'])} 步 · " if business else ""
        self.notify(f"{position}第 {len(self.trace)} 次{stage} · {who} · {mode} · "
                    f"{_GOALS[row['goal']]} · 已观察 {row['candidates']} 个控件。")
        scope.check()
        tokens = []
        try:
            options = {"diagram": diagram} if row.get("vision") == "image" else {}
            if row.get("vision") == "screenshot":
                options = {"screenshot": screenshot}
            if expanded:
                options["expanded"] = True
            if plain:
                options["plain"] = True
            # asyncio.to_thread carries the exact browser activity even
            # when a dedicated authenticated window runs on another loop.
            if correction:
                options["correction"] = correction
            label = f"{who} · 第 {len(self.trace)} 次 · {_GOALS[row['goal']]} · {mode}{stage}"
            with model_logs.bind(self.ws, role="visual" if separate else "controller", label=label):
                async with asyncio.timeout(MODEL_SECONDS):
                    decision = await asyncio.to_thread(cycle_ui_decision.decide, self.ws, reference, observation,
                                                       usage=tokens.append, **options)
        except cycle_ui_decision.InvalidDecision as exc:
            self._invalid(row, exc, reference, separate)
            return None
        except TimeoutError:
            message = _TIMEOUT.replace("UI 主控模型", who)
            row.update(diagnostic=message, error_code="timeout")
            raise runner._Unavailable(message) from None
        except cycle_ui_decision.Diagnostic as exc:
            if exc.code == "empty" and not exc.unknown:
                self._invalid(row, cycle_ui_decision.InvalidDecision("empty"), reference, separate)
                return None
            message = str(exc).replace("主控", "视觉") if separate else str(exc)
            row.update(diagnostic=message, error_code=exc.code)
            if exc.status:
                row["http_status"] = exc.status
            if isinstance(exc, cycle_ui_decision.ImageRejected):
                self.vision = self.screenshot = False
                self.local_only = True
                self.notify("模型服务拒绝了图像请求，下一次只提供本机画面对比结果。")
                raise
            if isinstance(exc, (cycle_ui_decision.Truncated, cycle_ui_decision.FormatRejected)):
                raise
            raise runner._Unavailable(who + " · " + message) from None
        except provider.ModelError as exc:
            cause = "结果未知，可能已计费" if exc.unknown else "未取得可用响应"
            raise runner._Unavailable(f"{who}{cause}，未自动重发或改用本地策略。") from None
        except Exception:
            raise runner._Unavailable(who + "不可用，请检查模型配置。未自动重发。") from None
        finally:
            if tokens:
                row["tokens"] = tokens[0]
        self._corrections.pop(correction_key, None)
        self._switched.discard(correction_key)
        row["action"] = decision["action"]
        if correction:
            self.notify(f"{who}纠错完成 · {mode}模式选择{_ACTIONS[decision['action']]}，交由本机复核。")
        return decision

    async def _view(self, page, scope, kind, name, probe, enter, editor):
        await _check(page, scope)
        candidates = await cycle_ui_sight.observe(page, scope, kind, name, editor=editor)
        state = await page.evaluate("""() => {
            const visible = css => [...document.querySelectorAll(css)].some(el =>
                !el.closest('[hidden],[inert],[aria-hidden=true]') && el.getClientRects().length &&
                el.checkVisibility({opacityProperty:true, visibilityProperty:true}));
            return {loading: document.readyState==='loading'||visible('main[aria-busy=true],[data-testid=app-loading]'),
                dialog: visible('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]'),
                menu: visible('[role=listbox],[role=menu],[aria-expanded=true]')};
        }""")
        if kind == "submit":
            if scope.write_count:
                raise runner._Unavailable("填写时已观察到本轮问题的写入请求，未重复发送。")
            # Verify the actual bound input. Only the result may leave the browser.
            verified = editor and scope.composing and await editor.evaluate(r"""(el, value) =>
                el.isConnected && !el.closest('[data-nasus-mask],[hidden],[inert],[aria-hidden=true]') &&
                (el.matches('input,textarea') ? el.value : el.innerText).replace(/\r\n/g, '\n') ===
                    value.replace(/\r\n/g, '\n')""", scope.composing)
            if not verified:
                raise runner._Unavailable("未确认输入内容与本轮问题一致，未重复填写或发送。")
            state["draft_verified"] = True
        choices = ["wait", "stop"]
        if kind in {"new", "agent", "composer", "option"}:
            from . import cycle_ui_scene
            state["accessible_roles"] = await cycle_ui_scene.roles(page)
        if not state["dialog"] and not state["loading"]:
            if probe:
                blank = await probe._blank(page, scope)
                if blank:
                    choices.append("ready")
                    state["fresh_basis"] = blank[0]
            if enter:
                from . import cycle_dynamic
                if await cycle_dynamic.enter_to_send(editor):
                    choices.append("enter")
            if kind == "inspect":
                choices.append("inspect")
        state["fresh_ready"] = "ready" in choices
        state["writes_allowed"] = scope.allow_writes
        return candidates, state, choices

    async def _assist(self, page, scope, observation, pinned):
        """Image-only controls cannot be offered on a text request."""
        goal = observation["goal"]
        if goal not in {"new", "composer", "submit"}:
            return None, []
        ids = [c for c in observation["controls"] if goal in c["actions"]]
        if not ids:
            return None, []
        icons = [c for c in ids if pinned[c["id"]][0].visual]
        direct = [c for c in ids if c not in icons]
        ready = {"ready", "enter"}.intersection(observation["choices"])
        # Prefer unambiguous DOM evidence. Ambiguous structural editors and
        # icon-only choices need a fresh, explicitly authorized contact sheet.
        needed = [] if ready else (icons if not direct else [])
        for control in icons:
            control["actions"] = []
        if not needed:
            return None, []
        reason = "DOM 无法区分多个编辑区" if goal == "composer" else "DOM 仅有无名称图标"
        if not self.adaptive or not self.screenshot:
            raise runner._Unavailable(reason + "，未获可用的视觉辅助授权或模型不支持图片，未操作。")
        from . import cycle_ui_control_vision
        targets = [pinned[c["id"]][1] for c in needed]
        png = await cycle_ui_control_vision.capture(page, scope, targets)
        if not png:
            raise runner._Unavailable(reason + "，无法安全裁剪控件，未向模型发送图片或操作。")
        for index, control in enumerate(needed, 1):
            control.update(tile=index, actions=[goal])
        await _check(page, scope)
        return png, targets

    async def pick(self, page, scope, kind, name="", *, probe=None, enter=False, editor=None, feedback=""):
        """Observe after every move. Never replay a business action on an uncertain result."""
        from playwright.async_api import Error
        name = _target(name)
        observations = 0
        tried = set()
        path = []
        learned = []
        invalid = waits = 0
        for turn in range(MAX_MOVES):
            items, state, choices = await self._view(page, scope, kind, name, probe, enter, editor)
            if kind == "uncover" and not state["dialog"]:
                return None
            if (kind not in {"inspect", "uncover"} and observations < 2 and not state.get("fresh_ready")
                    and not any(kind in item.actions for item in items)):
                choices.append("observe")
            # Scope IDs to this snapshot. Pin each candidate before waiting on the network.
            visible, pinned = [], {}
            for n, item in enumerate(items, 1):
                code = f"c{turn + 1}x{n}"
                actions = [a for a in item.actions if (a == kind or (a in _AUX and scope.allow_writes))
                           and (a, _signature(item)) not in tried and not state["loading"]]
                if actions:
                    handles = await item.locator.element_handles()
                    if len(handles) != 1:
                        continue
                    pinned[code] = (item, handles[0])
                visible.append(dict(id=code, label=item.label, role=item.role, zone=item.zone, actions=actions,
                                    dom=item.dom))
            try:
                key = _digest([kind, name, state, sorted(_signature(v) for v in items)])
                targets = {code: _digest(_signature(item)) for code, (item, _) in pinned.items()}
                hint = self.memory.suggested_target(key, targets)
                if not turn:
                    learned = self.memory.route(kind, key)
                    initial = key
                observation_state = dict(state)
                if hint:
                    observation_state["previous_target"] = hint
                # Give the controller the result of its last move even across goals.
                # Only counts and state changes are exported, never prior DOM text.
                current = {(item.role, item.label, item.zone) for item in items}
                if self._previous:
                    old, flags = self._previous
                    observation_state["changes"] = dict(appeared=len(current - old), gone=len(old - current),
                                                        menu=state["menu"] != flags["menu"],
                                                        dialog=state["dialog"] != flags["dialog"])
                self._previous = current, state
                observation = dict(goal=kind, target=name, controls=visible, state=observation_state, choices=choices,
                                   experience=learned, recent=self.recent[-6:], feedback=feedback)
                image, tiles = await self._assist(page, scope, observation, pinned)
                try:
                    decision = (await self._request(scope, observation, screenshot=image) if image is not None
                                else await self._request(scope, observation))
                except cycle_ui_decision.ImageRejected:
                    feedback = "image_rejected_use_local"
                    continue
                await _check(page, scope)
                row = self.trace[-1]
                if not decision:
                    invalid += 1
                    if invalid > 2 or turn + 1 == MAX_MOVES or len(self.trace) >= MAX_CALLS:
                        raise runner._Unavailable(row["diagnostic"] + "本步纠错已达上限，未执行该操作。")
                    self.local_review("observe")
                    feedback = "invalid_choice"
                    continue
                action, code = decision["action"], decision["id"]
                if action == "stop":
                    row["outcome"] = "stopped"
                    raise runner._Unavailable("模型未确认安全可行的下一步，已停止当前用例。")
                if action == "observe":
                    observations += 1
                    row["outcome"] = "observed"
                    self.recent.append(action)
                    feedback = "observed_same"
                    # Do not spend a request for each character, animation or poll.
                    for _ in range(10):
                        await asyncio.sleep(.15)
                        current, flags, _ = await self._view(page, scope, kind, name, probe, enter, editor)
                        if state != flags or [_signature(c) for c in items] != [_signature(c) for c in current]:
                            feedback = "observed_change"
                            break
                    self.notify("已复查页面，按当前可见入口重新选择下一步。")
                    continue
                if action == "wait":
                    waits += 1
                    row["outcome"] = "observed"
                    if waits > 2:
                        raise runner._Unavailable("多次观察仍无法确认操作目标，未继续等待。")
                    await asyncio.sleep(.6 * waits)
                    feedback = "waited"
                    self.recent.append(action)
                    continue
                latest, now, available = await self._view(page, scope, kind, name, probe, enter, editor)
                handle = None
                valid = action in available and not code
                tile = None
                if code in pinned:
                    item, handle = pinned[code]
                    equivalent = [other for other in latest if _signature(item) == _signature(other)]
                    valid = False
                    control = next(v for v in visible if v["id"] == code)
                    offered = action in control["actions"]
                    tile = control.get("tile")
                    # Identical icon buttons share a coarse DOM signature.
                    # The tile order plus the original handle and a second
                    # pixel comparison must all agree on the same button.
                    if image is not None and tile:
                        index = next(i for i, original in enumerate(items) if original is item)
                        equivalent = ([latest[index]] if list(map(_signature, items)) ==
                                      list(map(_signature, latest)) else [])
                    if len(equivalent) == 1 and offered and state == now:
                        with suppress(Error):
                            valid = await equivalent[0].locator.evaluate(
                                "(el, old) => el === old && el.isConnected", handle, timeout=500)
                if valid and image is not None and handle is not None:
                    # A framework may replace an icon inside the very same
                    # button while waiting for a remote decision.
                    from . import cycle_ui_control_vision
                    valid = image == await cycle_ui_control_vision.capture(page, scope, tiles)
                if not valid:
                    row["outcome"] = "changed"
                    feedback = "page_changed"
                    self.notify("页面在决策期间发生变化，丢弃旧目标，重新观察当前步骤。")
                    continue
                if action == "ready" and not await probe.pin(page, scope):
                    row["outcome"] = "changed"
                    feedback = "fresh_state_changed"
                    continue
                if action == "ready":
                    from . import cycle_first_turn
                    flags = ["ready", "empty_editor", "empty_surface", "stable"]
                    if probe.title_absent:
                        flags.append("title_absent")
                    if probe.env.first_turn:
                        if probe.before[0] == "starters":
                            flags.append("linked_starters")
                        if probe.before[0] in {"welcome", "starters"} or probe.title_absent:
                            probe.flexible = probe.transition = True
                            probe.before = ("confirmed", *probe.before[1:])
                            probe.route, probe.editor = page.url, await cycle_first_turn.editor_handle(page)
                        probe.decision = row
                        flags.append("pending_id")
                        row["diagnostic"] = "已核对独立空白页，提交首问后必须核实新的会话标识。"
                    else:
                        flags.extend(("fresh_id", "prebound_id"))
                        row["diagnostic"] = "已核对独立空白页及预分配的会话标识。"
                    row["evidence"] = flags
                if handle:
                    await cycle_targets.check_origin(handle, scope.url)
                    if await handle.evaluate(runner._SENSITIVE):
                        raise runner._Unavailable("当前控件受保护，未执行模型选择的操作。")
                if code and len(targets) > 1:
                    self.memory.learn_target(key, targets[code])
                self.recent.append(action)
                path.append(action)
                if action in _AUX:
                    if not handle or not scope.allow_writes or action not in item.actions:
                        raise runner._Unavailable("当前授权不允许这项页面辅助操作。")
                    tried.add((action, _signature(item)))
                    await _check(page, scope)
                    if kind == "new":
                        await self._ensure_no_draft(page)
                    if kind == "uncover" and action != "dismiss":
                        raise runner._Unavailable("新建后只允许处理可核实的非业务引导。")
                    if action == "hover":
                        await cycle_targets.activation(handle, writes=True)
                        await handle.hover(timeout=2000)
                    else:
                        await cycle_environment._click(page, scope, handle)
                    row["outcome"] = "applied"
                    self.notify(f"模型选择{_ACTIONS[action]}，已操作并重新观察页面。")
                    await asyncio.sleep(.25)
                    feedback = "observe_after_" + action
                    if kind == "uncover":
                        return None
                    continue
                row["outcome"] = "selected"
                self.memory.learn_route(kind, initial, path)
                self.notify(f"主控模型选择{_ACTIONS[action]}，已按当前页面复核。")
                if handle:
                    self._selected[kind] = _signature(pinned[code][0])
                    self._tiles.pop(kind, None)
                    if image is not None and tile:
                        self._tiles[kind] = cycle_ui_control_vision.tile_digest(image, tile)
                    del pinned[code]
                return handle
            finally:
                for _, handle in pinned.values():
                    with suppress(Error):
                        await handle.dispose()
        raise runner._Unavailable("当前步骤多次调整仍无进展，未重新执行已完成的操作。")


def covered(case, rows, *, provisional=False, title_steps=None):
    """Require a revalidated model decision at every modeled point of a successful case."""
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_CALLS:
        return False
    choices = {(r.get("step"), r.get("goal"), r.get("action")) for r in rows
               if isinstance(r, dict) and r.get("outcome") == "selected"
               and type(r.get("step")) is int and isinstance(r.get("goal"), str)
               and isinstance(r.get("action"), str)}

    selected = [r for r in rows if isinstance(r, dict) and r.get("outcome") == "selected"]
    ready = [r for r in selected if r.get("action") == "ready" and "evidence" in r]
    if ready:
        # Older stored cycles did not collect ready-page evidence.
        from .cycle_ui_goals import complete
        flags = ready[0]["evidence"]
        if (len(ready) != 1 or ready[0] is not selected[0] or not isinstance(flags, list)
                or not all(isinstance(k, str) for k in flags) or "ready" not in flags
                or not complete(set(flags), False)):
            return False
    decisions = [r for r in selected if r.get("goal") == "verify_new"]
    if provisional or decisions:
        if (len(decisions) != 1 or len(selected) < 3 or decisions[0] is not selected[1]
                or (selected[0].get("step"), selected[0].get("goal"), selected[0].get("action")) != (1, "new", "new")
                or decisions[0].get("step") != 1 or decisions[0].get("action") not in ("proceed", "confirm_fresh")
                or sum(r.get("goal") == "new" for r in selected) != 1):
            return False
        flags = decisions[0].get("evidence")
        if not isinstance(flags, list) or not all(isinstance(k, str) for k in flags):
            return False
        proof = set(flags)
        from .cycle_ui_goals import complete
        if not complete(proof, provisional):
            return False
        if (decisions[0]["action"] == "confirm_fresh") != ("model_confirmed" in proof):
            return False

    # Preserve the steps that required a dynamic target separately from
    # the decision list so a missing row cannot silently become a static hit.
    if title_steps is not None and (not isinstance(title_steps, list)
            or any(type(i) is not int for i in title_steps)
            or title_steps != [r.get("step") for r in selected if r.get("goal") == "locate_title"]):
        return False
    for index, row in enumerate(selected):
        if row.get("goal") != "locate_title":
            continue
        step = row.get("step")
        flags = row.get("evidence")
        if (type(step) is not int or not 1 <= step <= len(case["steps"])
                or case["steps"][step - 1]["action"] not in ("expect_changed", "expect_title", "expect_text",
                                                            "title_contains", "expect_length")
                or row.get("action") != "locate_title" or not isinstance(flags, list)
                or "dynamic_title" not in flags or "title_checked" not in flags
                or not any(r.get("goal") == "submit" and type(r.get("step")) is int and r["step"] < step
                           for r in selected[:index])):
            return False

    def sent(index):
        return ((index, "composer", "composer") in choices and
                any((index, "submit", action) in choices for action in ("submit", "enter")))

    mode = (case.get("environment") or {}).get("mode")
    if mode in ("fresh", "existing"):
        if not any((1, "new", action) in choices for action in ("new", "ready")):
            return False
        if mode == "existing" and not sent(1):
            return False
    modeled = mode in ("fresh", "existing")
    for index, step in enumerate(case["steps"], 1):
        action = step["action"]
        if action not in _SUPPORTED:
            continue
        modeled = True
        if action == "send":
            if not sent(index):
                return False
        elif action == "click":
            if not any((index, name, name) in choices for name in ("click", "agent", "option")):
                return False
        elif (index, action, action) not in choices:
            return False
    return modeled or (1, "inspect", "inspect") in choices


def report(assessed):
    from .cycle_quality import _row

    rows = [(case["number"], step) for case, result, *_ in assessed
            if result and isinstance(result.get("ui_decisions"), list)
            for step in result["ui_decisions"] if isinstance(step, dict)]
    if not rows:
        return []
    hints = sum(row.get("prior") is True for _, row in rows)
    lines = ["", "## UI 主控模型决策", "",
             f"共调用 {len(rows)} 次，{hints} 次有已验证的项目经验可参考。目标选择由浏览器复核，执行结果以步骤证据为准。",
             "", "| 用例 | 步骤 | 目标 | 观察控件数 | 模型选择 | 处理结果 | 状态证据 |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    tokens = [row["tokens"] for _, row in rows if type(row.get("tokens")) is int and row["tokens"] >= 0]
    if tokens:
        lines.insert(4, f"模型服务返回 {len(tokens)} 次用量记录，共 {sum(tokens)} Token。")
    for number, row in rows:
        labels = [_VISION.get(str(row.get("vision")))]
        if type(row.get("dom_nodes")) is int:
            labels.append(f"DOM 结构 · {row['dom_nodes']} 个控件")
        if row.get("model_role") == "visual":
            labels.append("独立视觉模型")
        labels.append({"ambiguous_dom": "多个候选需要区分", "insufficient_dom": "控件缺少语义",
                       "uncertain_reset": "会话重置依据不足"}.get(str(row.get("vision_reason"))))
        if isinstance(row.get("evidence"), list):
            labels.extend(_EVIDENCE.get(str(key)) for key in row["evidence"])
        if row.get("error_code"):
            labels.append(str(row["error_code"]))
        if row.get("json_mode") is False:
            labels.append("普通文本模式，本机严格校验 JSON")
        if row.get("correcting"):
            labels.append("重新观察后纠错")
        if row.get("local_review"):
            labels.append("本机只读复查")
        if row.get("output_limit", 0) == 1024:
            labels.append("扩展输出预算 1024 Token")
        if isinstance(row.get("diagnostic"), str):
            labels.append(row["diagnostic"])
        lines.append(_row(number, row.get("step", "—"), _GOALS.get(str(row.get("goal")), "—"),
                          row.get("candidates", "—"), _ACTIONS.get(str(row.get("action")), "—"),
                          _OUTCOMES.get(str(row.get("outcome")), "未确认"),
                          "、".join(filter(None, labels)) or "—"))
    return lines
