# -*- coding: utf-8 -*-
"""delivery_receipts.py — 浮窗投递回执的纯读取 / 判定 / 文案（不碰 Tk）。

2026-12-24 从 `window.py` 的 `_load_delivered` / `_send_state` 抽出：
  - `delivered.jsonl` 每行 `{at, state, reason?, ok, t}`（旧行是 `{at, ok, t}`）；
  - 三态 `delivered / failed / unknown` 加上「发送中」的回退；
  - 原因文案的映射与截断。
抽出来是为了能离开整窗验（`scripts/check-delivery-receipts.py`），
也和 JS 侧 `src/chat.js` 的 `deliveryOutcome()` 保持同一套口径。
"""
import json

STATE_DELIVERED = "delivered"
STATE_FAILED = "failed"
STATE_UNKNOWN = "unknown"
STATES = (STATE_DELIVERED, STATE_FAILED, STATE_UNKNOWN)

# 界面文案与颜色（四态：发送中 / 已送达 / 发送失败 / 结果待核）
LABELS = {
    "sending": "发送中",
    STATE_DELIVERED: "已送达",
    STATE_FAILED: "发送失败",
    STATE_UNKNOWN: "结果待核",
}
COLORS = {
    "sending": "#f0a020",
    STATE_DELIVERED: "#3ddc84",
    STATE_FAILED: "#e05a5a",
    STATE_UNKNOWN: "#8e9db2",
}
SEND_STALE_SEC = 120.0

# 用户能直接看懂的短原因（2026-12-24 晚按设计复查改短句、加句号）；
# 已知文案按语义换行（`\n`），不让自动折行把「可能 / 已送达」拆开。
# 其余原因用截断后的原始字符串（不编造）。
_REASON_TEXT = {
    "timeout": "暂未收到确认，\n消息可能已送达。",
    "flush-failed": "消息已排队，\n保存结果未确认。",
    "resolve-failed": "找不到关联的会话\n请检查会话绑定。",
    "no-session-id": "找不到关联的会话\n请检查会话绑定。",
    "no-target": "找不到关联的会话\n请检查会话绑定。",
    "no-session-controller": "会话服务尚未就绪。",
    "unknown": "原因未知。",
}

# 可点胶囊右侧圆标里的符号：失败叹号、待核问号，颜色沿用状态色
TIP_GLYPH = {STATE_FAILED: "!", STATE_UNKNOWN: "?"}

# 提示卡按状态轻微染色（不给 unknown 用红色系）
TIP_FILL = {STATE_FAILED: "#211719", STATE_UNKNOWN: "#17212e"}
TIP_EDGE = {STATE_FAILED: "#5d3438", STATE_UNKNOWN: "#3c4d63"}
TIP_FALLBACK_FILL = "#16202c"
TIP_FALLBACK_EDGE = "#2a3546"


def wrap_lines(text, measure, max_width, max_lines=2):
    """按实际字体宽度折行：最多 max_lines 行，超出在末行截断加「…」。

    先尊重文案里的显式换行（`\\n`）：只要行数不超过 max_lines 且每行放得下，
    就原样按语义分行；否则退回按字宽贪心折行。
    """
    raw = str(text or "").replace("\r\n", "\n")
    units = [" ".join(block.split()) for block in raw.split("\n")]
    units = [u for u in units if u]
    if not units:
        return []
    if len(units) <= max_lines and all(measure(u) <= max_width for u in units):
        return units
    rest = "".join(units)
    lines = []
    while rest and len(lines) < max_lines:
        if len(lines) == max_lines - 1:
            if measure(rest) <= max_width:
                lines.append(rest)
            else:
                cut = rest
                while len(cut) > 1 and measure(cut + "…") > max_width:
                    cut = cut[:-1]
                lines.append(cut.rstrip() + "…")
            rest = ""
            break
        n = 0
        while n < len(rest) and measure(rest[:n + 1]) <= max_width:
            n += 1
        if n <= 0:
            n = 1
        lines.append(rest[:n])
        rest = rest[n:]
    return lines


def _rect_overlap(a, b):
    dx = min(a[2], b[2]) - max(a[0], b[0])
    dy = min(a[3], b[3]) - max(a[1], b[1])
    return float(dx) * float(dy) if dx > 0 and dy > 0 else 0.0


def _clamp(v, lo, hi):
    return max(lo, min(v, hi))


def choose_tip_position(card_w, card_h, capsule_rect, bounds, bubbles=(), primary=None,
                        gap=8.0):
    """给提示卡选一个不挡消息正文的位置（纯函数，2026-12-24 晚）。

    候选：左侧贴胶囊、上方三对齐、下方三对齐、左侧留白列（dock_left）、右侧贴胶囊。
    每个候选先限制在 bounds 内、且不许盖住胶囊本身；再按与可见气泡（`bubbles`，
    每项 `(x0,y0,x1,y1)`）的重叠面积打分（`primary` = 本条消息气泡，额外计一次，
    权重更高）。取重叠最少者；同分按候选顺序（左侧优先，其次上方，再下方…）。
    放不下 / 所有候选都会盖住胶囊时返回 fallback（左上角）。

    返回 dict：x0/y0/x1/y1、placement、pointer（right / down / up / left）、
    connector（是否需要用细线把 dock_left 卡片连到胶囊）、score。
    """
    ax0, ay0, ax1, ay1 = [float(v) for v in capsule_rect]
    bx0, by0, bx1, by1 = [float(v) for v in bounds]
    cw, ch = float(card_w), float(card_h)
    if cw <= 0 or ch <= 0:
        return None
    max_x = bx1 - cw
    max_y = by1 - ch
    if max_x < bx0:
        max_x = bx0
    if max_y < by0:
        max_y = by0
    ax_c, ay_c = (ax0 + ax1) / 2.0, (ay0 + ay1) / 2.0
    cap = (ax0, ay0, ax1, ay1)
    ordered = []

    def add(name, x0, y0, pointer):
        if (x0 < bx0 - 0.01 or y0 < by0 - 0.01
                or x0 + cw > bx1 + 0.01 or y0 + ch > by1 + 0.01):
            return
        rect = (x0, y0, x0 + cw, y0 + ch)
        if _rect_overlap(rect, cap) > 0:       # 不许盖住胶囊本身
            return
        ordered.append((name, float(x0), float(y0), pointer))

    # 1) 贴胶囊左侧（垂直居中，必要时钳在视口内）
    add("left", ax0 - gap - cw, _clamp(ay_c - ch / 2.0, by0, max_y), "right")
    # 2) 上方：左对胶囊 / 右对胶囊 / 水平居中
    y_above = ay0 - gap - ch
    add("above_left", _clamp(ax0, bx0, max_x), y_above, "down")
    add("above_right", _clamp(ax1 - cw, bx0, max_x), y_above, "down")
    add("above_center", _clamp(ax_c - cw / 2.0, bx0, max_x), y_above, "down")
    # 3) 下方：同上三种对齐
    y_below = ay1 + gap
    add("below_left", _clamp(ax0, bx0, max_x), y_below, "up")
    add("below_right", _clamp(ax1 - cw, bx0, max_x), y_below, "up")
    add("below_center", _clamp(ax_c - cw / 2.0, bx0, max_x), y_below, "up")
    # 4) 左侧留白列（dock）：整张卡贴在视口左边；居中 / 顶对齐胶囊 / 底对齐胶囊
    #    （居中可能压到上方助手气泡；顶对齐常能落到它下面与右侧气泡左侧之间的空白里）
    add("dock_left", bx0, _clamp(ay_c - ch / 2.0, by0, max_y), "right")
    add("dock_left_top", bx0, _clamp(ay0, by0, max_y), "right")
    add("dock_left_bottom", bx0, _clamp(ay1 - ch, by0, max_y), "right")
    # 5) 右侧贴胶囊（极少用上，留给左侧没位置的极端）
    add("right", ax1 + gap, _clamp(ay_c - ch / 2.0, by0, max_y), "left")

    if not ordered:
        x0 = bx0
        y0 = by0
        return {"x0": x0, "y0": y0, "x1": x0 + cw, "y1": y0 + ch,
                "placement": "fallback", "pointer": "right",
                "connector": False, "score": 0.0}

    def score(item):
        _name, x0, y0, _p = item
        rect = (x0, y0, x0 + cw, y0 + ch)
        s = 0.0
        for b in bubbles or ():
            s += _rect_overlap(rect, b)
        if primary:
            s += _rect_overlap(rect, primary)
        return s

    best = min(range(len(ordered)), key=lambda i: (score(ordered[i]), i))
    name, x0, y0, pointer = ordered[best]
    x1, y1 = x0 + cw, y0 + ch
    connector = bool(pointer == "right" and (ax0 - x1) > 18.0)
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1,
            "placement": name, "pointer": pointer,
            "connector": connector, "score": float(score(ordered[best]))}


def clip_reason(reason, limit=48):
    """把原因压成一行、限长；空值返回空串。"""
    text = "" if reason is None else str(reason).strip()
    if not text:
        return ""
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: max(1, limit - 1)] + "…"
    return text


def reason_text(reason):
    """原因 → 给用户看的一句短文案（未知原因截断原串）。"""
    key = "" if reason is None else str(reason).strip()
    if not key:
        return ""
    mapped = _REASON_TEXT.get(key)
    if mapped:
        return mapped
    return clip_reason(key)


def parse_record(rec):
    """一条 JSON 记录 → `(key, state, reason)`；坏行 / 坏字段 → None。

    读取规则：
      - 新行（`state` 在白名单里）按 `state`，原因只认非空字符串；
      - 旧行（没有 `state`）按 `ok`：True → delivered，False → failed，无原因；
      - `delivered` 不要原因；旧行 / 缺 reason 不强行编原因（reason 为空串，
        窗口据此不给提示卡入口）。
    """
    if not isinstance(rec, dict):
        return None
    at = rec.get("at")
    if not at:
        return None
    try:
        at_num = int(at)
    except (TypeError, ValueError):
        return None
    if at_num <= 0:
        return None

    state = rec.get("state")
    raw_reason = rec.get("reason")
    reason = raw_reason.strip()[:160] if isinstance(raw_reason, str) else ""
    if isinstance(state, str) and state in STATES:
        pass
    elif "ok" in rec:
        # 没有合法 state 的旧行（或写了坏 state 的行）：按旧布尔口径兜底
        state = STATE_DELIVERED if bool(rec.get("ok")) else STATE_FAILED
        if state == STATE_DELIVERED:
            reason = ""
    else:
        return None
    if state == STATE_DELIVERED:
        reason = ""
    return (str(at_num), state, reason)


def parse_lines(lines):
    """按文件顺序读，同 `at` 后写覆盖先写；坏行跳过。"""
    out = {}
    for line in lines or ():
        if not isinstance(line, str):
            continue
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        got = parse_record(rec)
        if got:
            out[got[0]] = (got[1], got[2])
    return out


def send_view(record, at, now, stale_sec=SEND_STALE_SEC):
    """回执记录 + 时间 → 显示视图。

    `record`：`(state, reason)` 或 None；`now` / `at` 用秒 / 毫秒。
    返回 dict：`state`（含回退 "sending"）、`label`、`color`、`reason`、`tip`
    （= 是否能点开提示卡：只有 failed / unknown 且带原因时才为 True）。
    """
    if record:
        try:
            state, reason = record[0], (record[1] if len(record) > 1 else "")
        except Exception:
            state, reason = STATE_FAILED, ""
        if state not in STATES:
            state, reason = STATE_FAILED, ""
        reason = reason if isinstance(reason, str) else ""
        if state == STATE_DELIVERED:
            reason = ""
        return {
            "state": state,
            "label": LABELS[state],
            "color": COLORS[state],
            "reason": reason,
            "tip": bool(reason) and state in (STATE_FAILED, STATE_UNKNOWN),
        }
    try:
        age = float(now) - float(at) / 1000.0
    except (TypeError, ValueError):
        age = 0.0
    if age > stale_sec:
        return {
            "state": STATE_UNKNOWN,
            "label": LABELS[STATE_UNKNOWN],
            "color": COLORS[STATE_UNKNOWN],
            "reason": "",
            "tip": False,
        }
    return {
        "state": "sending",
        "label": LABELS["sending"],
        "color": COLORS["sending"],
        "reason": "",
        "tip": False,
    }
