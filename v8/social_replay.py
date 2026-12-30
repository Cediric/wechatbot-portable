"""Offline policy sketch. Semantic labels are simulated Hydrogen outputs.
Each snapshot is scoped to one verified account and conversation.
"""
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Snapshot:
    kind: str = "private"
    allowed: bool = True
    current: bool = True
    quiet: bool = False
    outcome: str = "reply"
    anchor: str = ""
    live_ids: tuple[str, ...] = ()
    addressed: bool = False
    mention_only: bool = False
    continuation: bool = False
    relevant: bool = False
    ambiguous: bool = False
    others_answered: bool = False
    floor_open: bool = True
    evidence: str = ""
    due: bool = True
    expired: bool = False
    unanswered: bool = False
    budget: int = 1
    confirmed: bool = False


def decide(s: Snapshot) -> str:
    if not s.allowed or not s.current or s.expired:
        return "drop"
    if s.kind == "work":
        return "work" if s.due else "wait"
    if s.kind in ("share", "reminder"):
        if not s.evidence or s.confirmed:
            return "drop"
        if not s.due or s.quiet:
            return "wait"
        if s.kind == "reminder":
            return "notify"
        if s.unanswered or s.budget <= 0 or not s.floor_open:
            return "hold"
        return "share" if s.outcome == "share" else "hold"
    if s.kind == "group":
        if s.mention_only and not s.addressed:
            return "observe"
        if s.anchor not in s.live_ids or not s.anchor or s.ambiguous:
            return "clarify" if s.addressed else "observe"
        if not s.addressed:
            if s.others_answered or not s.floor_open:
                return "observe"
            if not s.continuation and not (s.relevant and s.budget > 0):
                return "observe"
    elif s.kind != "private":
        return "drop"
    return s.outcome if s.outcome in ("reply", "react", "wait", "silent") else "silent"


def scenarios():
    p = Snapshot()
    g = Snapshot(kind="group", live_ids=("游戏1", "考试2", "图3"), anchor="考试2")
    a = Snapshot(kind="share", evidence="已看过的视频#7和约定#8", outcome="share")
    for base, cases in [
        (p, [
            ("行，晚安", "silent", dict(outcome="silent")),
            ("行，那你明早提醒我", "reply", {}),
            ("三条连发还没说完", "wait", dict(outcome="wait")),
            ("原稿被改口打断", "drop", dict(current=False)),
        ]),
        (g, [
            ("多人并聊默认旁观", "observe", {}),
            ("被点名回答考试问题", "reply", dict(addressed=True)),
            ("只接当前话题的引用", "reply", dict(continuation=True)),
            ("开了仅@，即使感兴趣也不插话", "observe", dict(mention_only=True, relevant=True)),
            ("已有人答完", "observe", dict(relevant=True, others_answered=True)),
            ("引用撤回", "observe", dict(live_ids=("图3",), continuation=True)),
            ("明确问我但指代不明", "clarify", dict(addressed=True, ambiguous=True)),
            ("难得有共同兴趣", "reply", dict(relevant=True)),
            ("群内连续发言后让出话轮", "observe", dict(relevant=True, floor_open=False)),
        ]),
        (a, [
            ("后台继续查资料", "work", dict(kind="work", quiet=True)),
            ("有新发现可以分享", "share", {}),
            ("仅仅很久没聊", "drop", dict(evidence="")),
            ("上次分享没人接", "hold", dict(unanswered=True)),
            ("没接闲聊但约好提醒", "notify", dict(kind="reminder", unanswered=True, budget=0)),
            ("对方说别再提", "drop", dict(allowed=False)),
            ("勿扰结束前推迟", "wait", dict(quiet=True)),
            ("已经过时", "drop", dict(expired=True)),
            ("已确认送达", "drop", dict(confirmed=True)),
        ]),
    ]:
        for name, expected, changes in cases:
            yield name, expected, replace(base, **changes)


if __name__ == "__main__":
    for i, (name, expected, snapshot) in enumerate(scenarios(), 1):
        actual = decide(snapshot)
        if actual != expected:
            raise AssertionError((name, expected, actual))
        print(i, name, actual)
    print(f"{i} passed")
