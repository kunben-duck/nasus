"""Bounded navigation through visible business menus, without browser or model I/O."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from typing import TYPE_CHECKING
import unicodedata

if TYPE_CHECKING:
    from .cycle_perception import Control, Scene

MAX_NAVIGATIONS = 10
MAX_DEPTH = 5
MAX_RESETS = 2
MAX_DISCLOSURES = 2
_ROLES = {"link", "button", "tab", "menuitem", "summary"}

# Perception has already checked visibility, origins, form semantics and roles.
# Only menu nouns and read-only destinations related to this case may be ranked.
_RISK = re.compile(
    r"登录|登陆|登出|退出|注销|认证|验证码|密码|权限|用户管理|安全中心|账户|账号|授权|设置|配置|"
    r"重置|删除|清空|禁用|解锁|撤销|取消|确认|提交|发布|发送|执行|重试|启用|停用|保存|添加|"
    r"新建|创建|新增|编辑|修改|变更|批量|申请|录入|激活|绑定|订阅|上传|下载|导入|导出|"
    r"发起|办理|接收|同意|拒绝|审批|审核|结算|支付|结账|付款|转账|退款|下单|购买|领取|忽略|指令|命令|"
    r"\b(?:login|logout|sign\s*(?:in|out)|password|account|auth|settings|admin|permission|reset|"
    r"delete|remove|clear|cancel|submit|send|confirm|run|publish|save|add|edit|create|change|enable|"
    r"disable|upload|download|import|export|approve|pay|buy|order now|checkout|refund|ignore)\b|"
    r"[\x00-\x1f<>/@=:：?#]|[0-9]{4}", re.I)
_HUB = re.compile(
    r"(?:展开|打开|查看|显示)?(?:更多|全部|所有|常用|快捷|我的|主|其他|综合|业务|服务|功能|应用|系统|工作|"
    r"工具|产品|业务服务|业务功能|快速)?(?:应用|功能|菜单|服务|业务|导航|入口|大厅|中心|平台|工作台)|"
    r"更多|展开|工作台|菜单栏|应用列表|服务列表|服务大厅|应用中心|"
    r"(?:all |more |main )?(?:apps|applications|services|menu|modules|tools|navigation)|more|dashboard", re.I)
_PROHIBITED = re.compile(r"禁止|不得|不要|请勿|无需|不允许|不能|避免|排除|不(?:应|可)?(?:进入|访问|点击|使用|打开|选择)|"
                         r"\b(?:never|avoid|not|skip|exclude|without)\b", re.I)
# Generic interface words give no evidence that a particular business area is in scope.
_GENERIC = re.compile(
    r"查询|搜索|查找|检索|查看|显示|预期|结果|输入|点击|选择|功能|管理|服务|中心|信息|业务|入口|"
    r"操作|模块|菜单|系统|详情|列表|页面|界面|按钮|输入框|条件|数据|内容|状态|"
    r"\b(?:search|find|view|list|lookup|query|show|page|menu|status|details|manage|service|center)\b", re.I)
_QUERY = re.compile(r"查询|搜索|查找|检索|\b(?:search|find|lookup|query)\b", re.I)
_TOPICS = (
    ("配送", "物流", "快递", "运单", "delivery", "shipping", "logistics", "shipment"),
    ("订单", "order", "orders"), ("发票", "开票", "invoice", "invoices"),
    ("库存", "仓储", "inventory", "stock"), ("客户", "customer", "customers"),
    ("商品", "产品", "product", "products"), ("运费", "freight"),
    ("城市", "city", "cities"), ("报表", "report", "reports"),
    ("工单", "报修", "ticket", "tickets"), ("合同", "contract", "contracts"),
    ("报销", "费用", "expense", "expenses"),
)


def _norm(value):
    name = " ".join(unicodedata.normalize("NFKC", value).casefold().split())
    return re.sub(r"(?<=[\u3400-\u9fff]) (?=[\u3400-\u9fff])", "", name)


def _tokens(text):
    """Short Chinese phrases and whole Latin words, excluding form vocabulary."""
    words = set()
    for part in re.findall(r"[a-z]{2,}|[\u3400-\u9fff]{2,}", _GENERIC.sub(" ", text)):
        if part.isascii():
            words.add(part)
        else:
            words.update(part[i:i + 2] for i in range(len(part) - 1))
    return words


def _topics(tokens):
    return {i for i, names in enumerate(_TOPICS) if tokens.intersection(names)}


@dataclass(frozen=True)
class Decision:
    kind: str
    control: Control | None
    candidates: tuple[Control, ...]
    reason: str


@dataclass(frozen=True)
class _Hop:
    source: str
    name: str
    alternatives: tuple[str, ...]


class Navigator:
    """One case, one path. Never navigate a URL, infer a business action or change an assertion."""

    def __init__(self, brief: str, *, memory: list[str], in_place: bool = False):
        self._brief = _norm(brief)
        self._in_place = in_place
        self._memory = [_norm(name) for name in memory[:MAX_DEPTH]]
        self._exclusions = [s for s in re.split(r"[。，,;；.!！？?]", self._brief) if _PROHIBITED.search(s)]
        self._trail: list[_Hop] = []
        self._tried: set[tuple[str, str]] = set()
        self._routes: set[tuple[str, ...]] = set()
        self._resets: set[tuple[str, str]] = set()
        self._replay: list[_Hop] = []
        self._return: tuple[list[_Hop], tuple[str, str]] | None = None
        self._attempts = 0
        self._offered: tuple[Control, ...] = ()
        self._scene = ""

    @property
    def path(self):
        return [hop.name for hop in self._trail]

    def _rank(self, scene, step):
        from . import cycle_memory
        labels = [_norm(c.name) for c in scene.controls]
        duplicates = Counter(labels)
        context = self._brief + " " + _norm(step.get("selector", ""))
        tokens = _tokens(context)
        topics = _topics(tokens)
        query = bool(_QUERY.search(context))
        prefix = [_norm(name) for name in self.path]
        ranked = []
        for item, name in zip(scene.controls, labels):
            if (not item.nav or item.role not in _ROLES or item.disabled or item.expanded is True
                    or not name or len(name) > 48
                    or _QUERY.fullmatch(name.removeprefix("立即"))
                    or duplicates[name] != 1 or name in prefix
                    or any(_RISK.search(_norm(text)) for text in (item.name, *item.aliases))
                    or any(name in clause for clause in self._exclusions)):
                continue
            parts = _tokens(name)
            shared = len(tokens & parts)
            related = bool(topics & _topics(parts))
            exact = bool(parts and name in context)
            # After any business action, disallow links and generic hubs even
            # when they appeared in a previous successful run. Only an inactive
            # disclosure associated with this business goal can be opened.
            if self._in_place and (not item.disclosure or item.role not in {"tab", "summary", "button"}):
                continue
            if not (exact or shared or related or (not self._in_place and _HUB.fullmatch(name))):
                continue
            score = shared * 10 + 15 * exact + 5 * related + 3 * (query and bool(_QUERY.search(name)))
            if cycle_memory.matches(self._memory, [*prefix, name]):
                score += 1000
            ranked.append((score, item))
        # Stable DOM order is a tiebreak only for distinct, read-only menu destinations.
        return [item for _, item in sorted(ranked, key=lambda pair: -pair[0])]

    def plan(self, scene: Scene, step: dict) -> Decision:
        from . import cycle_memory
        self._offered, self._return = (), None
        if step["action"] not in {"fill", "select", "click", "check", "uncheck"}:
            return Decision("stop", None, (), "不为满足断言切换业务页面。")
        if self._in_place and self._attempts >= MAX_DISCLOSURES:
            return Decision("stop", None, (), "当前步骤的局部展开次数已用完，保留已完成操作。")
        if self._attempts >= MAX_NAVIGATIONS:
            return Decision("stop", None, (), "已达到本用例的导航次数上限。")
        self._scene = scene.fingerprint
        # No-op, dynamic collapse or a cycle: use the shortest known prefix and
        # never select the same link twice from an identical page state.
        for depth, hop in enumerate(self._trail):
            if hop.source == self._scene:
                del self._trail[depth:]
                self._replay.clear()
                break
        ranked = self._rank(scene, step)
        if self._replay:
            hop = self._replay[0]
            chosen = next((item for item in ranked if _norm(item.name) == _norm(hop.name)), None)
            if self._scene == hop.source and chosen:
                self._offered = (chosen,)
                return Decision("navigate", chosen, self._offered, "重新核对已走过的菜单，返回上一个分支。")
            self._replay.clear()
        if len(self._trail) < MAX_DEPTH:
            # A clock, banner or heading may have changed after a reset. The
            # same menu path still cannot be tried twice under a new fingerprint.
            prefix = tuple(_norm(n) for n in self.path)
            self._offered = tuple(c for c in ranked if (self._scene, _norm(c.name)) not in self._tried
                                  and (*prefix, _norm(c.name)) not in self._routes)[:8]
            if self._offered:
                chosen = self._offered[0]
                if self._in_place:
                    reason = "未找到下一项目标，尝试展开当前页面内与业务相关的区域，保留已完成操作。"
                elif self._resets or any(source == self._scene for source, _ in self._tried):
                    reason = "原路径未找到目标，改走当前页面的其他入口。"
                elif cycle_memory.matches(self._memory, [*prefix, _norm(chosen.name)]):
                    reason = "上轮成功的入口仍可见，已按当前页面重新核对。"
                else:
                    reason = "根据业务目标和可见菜单选择下一步。"
                return Decision("navigate", chosen, self._offered, reason)
        # Reopen only the authorized entry and replay only the prefix that
        # leads to an untried sibling. Never use browser history or arbitrary URLs.
        if self._in_place:
            return Decision("stop", None, (), "没有可安全展开的相关区域，未离开当前页面或重放业务操作。")
        if len(self._resets) < MAX_RESETS:
            for depth in range(len(self._trail) - 1, -1, -1):
                hop = self._trail[depth]
                for label in hop.alternatives:
                    key = (hop.source, label)
                    if key not in self._tried and key not in self._resets:
                        self._return = (self._trail[:depth], key)
                        return Decision("reset", None, (), "当前分支没有目标，回到入口尝试另一条已观察到的路径。")
        return Decision("stop", None, (), "未找到其他与本用例相关且可安全访问的菜单。")

    def taken(self, scene: Scene, control: Control):
        """Account for a navigation attempt even if the page does not change."""
        if self._scene != scene.fingerprint or control not in self._offered:
            raise ValueError("导航候选已失效，请重新观察页面。")
        if self._replay:
            hop = self._replay.pop(0)
        else:
            alternatives = tuple(_norm(c.name) for c in self._offered if c != control)
            hop = _Hop(self._scene, control.name, alternatives)
        self._tried.add((self._scene, _norm(control.name)))
        self._trail.append(hop)
        self._routes.add(tuple(_norm(name) for name in self.path))
        self._attempts += 1
        self._offered = ()

    def reset(self):
        if not self._return:
            raise ValueError("没有可回退的导航路径。")
        self._replay, key = self._return
        self._resets.add(key)
        self._trail.clear()
        self._return = None
