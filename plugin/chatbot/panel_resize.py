import logging

from dataclasses import dataclass
from typing import Any

from plugin.framework.errors import best_effort, uno_read
from plugin.framework.uno_listeners import BaseWindowListener

log = logging.getLogger(__name__)

_STRETCH_CONTROLS = frozenset({"response", "query", "status", "chat_mode_selector", "model_selector", "agent_selector", "image_model_selector", "aspect_ratio_selector"})

# Completion menu overlays the transcript; do not park it in the bottom band.
_OVERLAY_CONTROLS = frozenset({"slash_popup", "response_rich"})

_INDICATOR_GAP = 4

# ChatPanelDialog.xdl: response top=16 height=110, status top=128 -> gap=2.
_XDL_GAP_BELOW_RESPONSE = 2
# 20 matches python_sidebar.py. 10 clips the Image-mode bottom row
# (base_size_input, aspect_ratio_selector, model_selector) under the deck
# border at 1x.
_BOTTOM_MARGIN = 20
_MIN_RESPONSE_HEIGHT = 30
_RIGHT_MARGIN = 4

# Send/Record, Stop, Clear share one row. XDL widths are AppFont: at 2x the
# three buttons need ~500px, more than a ~300px column, so the row is shared
# out in _share_button_row.
_BUTTON_ROW = ("send", "stop", "clear")

# Controls below the chat transcript — anchored as one block toward the panel bottom.
_BOTTOM_CLUSTER = frozenset(
    {"status", "query_label", "btn_ask_selection", "query", "send", "stop", "clear", "chat_mode_selector", "model_selector", "agent_selector", "btn_new_session", "reasoning_effort_selector", "image_model_selector", "base_size_label", "base_size_input", "aspect_ratio_selector"}
)


@dataclass(frozen=True)
class ControlRect:
    x: int
    y: int
    width: int
    height: int


def _cluster_metrics(snapshot: dict[str, tuple[int, int, int, int]]) -> tuple[int, int]:
    """Return (bottom_top_y, cluster_height) from the XDL snapshot."""
    bottoms = [snapshot[n] for n in _BOTTOM_CLUSTER if n in snapshot]
    if not bottoms:
        return snapshot["response"][1] + 112, 0
    bottom_top = min(rect[1] for rect in bottoms)
    bottom_bottom = max(rect[1] + rect[3] for rect in bottoms)
    return bottom_top, bottom_bottom - bottom_top


def column_right_margin(snapshot: dict[str, tuple[int, int, int, int]]) -> int:
    """Right inset of the column, as wide as the left inset.

    Mirror the left inset (already DPI-mapped) plus a pixel of slack per
    AppFont unit of rounding, so the request fits the viewport. A fixed 4px
    right margin against a 4 AppFont left inset (7px at 1x, 13px at 2x)
    makes the panel wider than the deck (the window asks for the children's
    extent plus the left inset) and the deck shows a horizontal scrollbar.
    """
    left = snapshot["response"][0]
    return max(_RIGHT_MARGIN, left + max(1, left // 4))


def compute_chat_panel_layout(width: int, height: int, snapshot: dict[str, tuple[int, int, int, int]], *, preferred: dict[str, tuple[int, int]] | None = None, split_acp_row: bool = False) -> dict[str, ControlRect]:
    """Pure layout: bottom band anchored near the bottom, transcript fills the rest.

    *preferred* holds measured (width, height) of controls whose text sets their
    size (``base_size_input``); it is optional so the pure layout still works
    without a peer.
    """
    if width <= 0 or height <= 0 or not snapshot or "response" not in snapshot:
        return {}
    right_margin = column_right_margin(snapshot)

    bottom_top_initial, cluster_height = _cluster_metrics(snapshot)
    response_y = snapshot["response"][1]
    bottom_top_new = height - _BOTTOM_MARGIN - cluster_height
    cluster_delta = bottom_top_new - bottom_top_initial
    response_h = max(_MIN_RESPONSE_HEIGHT, bottom_top_new - _XDL_GAP_BELOW_RESPONSE - response_y)

    # Fill the column and move X as well as width: shrinking width alone
    # leaves the HiDPI Clear button and indicator past the viewport and the
    # deck shows a horizontal scrollbar.
    layouts: dict[str, ControlRect] = {}
    for name, (ox, oy, ow, oh) in snapshot.items():
        if name in _OVERLAY_CONTROLS or name == "backend_indicator":
            continue

        if name in _STRETCH_CONTROLS:
            new_w = max(20, width - ox - right_margin)
        else:
            new_w = ow

        ox, new_w = _clamp_to_column(ox, new_w, width, right_margin)
        new_y = oy + cluster_delta if name in _BOTTOM_CLUSTER else oy
        new_h = response_h if name == "response" else oh
        layouts[name] = ControlRect(ox, new_y, new_w, new_h)

    if "backend_indicator" in snapshot:
        _ix, iy, _iw, ih = snapshot["backend_indicator"]
        hamb = layouts.get("btn_hamburger")
        if hamb is not None:
            ind_x = hamb.x + hamb.width + _INDICATOR_GAP
        else:
            ind_x = _ix + _INDICATOR_GAP
        col_right = width - right_margin
        ind_w = col_right - ind_x
        if ind_w < 8:
            ind_w = 0
            ind_x = min(ind_x, col_right)
        layouts["backend_indicator"] = ControlRect(ind_x, iy, ind_w, ih)
    _share_button_row(layouts, snapshot, width, right_margin)
    _fit_base_size_row(layouts, snapshot, width, right_margin, (preferred or {}).get("base_size_input"))
    _fit_model_selector_row(layouts, snapshot, width, right_margin, split_acp_row=split_acp_row)
    return layouts


def _share_button_row(layouts: dict[str, ControlRect], snapshot: dict[str, tuple[int, int, int, int]], width: int, right_margin: int) -> None:
    """Split the row from Send's left edge to the column edge between the buttons.

    Equal shares with the XDL gap fill the column at any DPI, so every
    button stays visible and its right edge matches the stretch controls.
    XDL widths (AppFont) need ~500px at 2x; in a ~300px column Stop shrinks
    and Clear clamps to a sliver under it.
    """
    names = [n for n in _BUTTON_ROW if n in layouts and n in snapshot]
    if len(names) < 2:
        return
    x0 = snapshot[names[0]][0]
    gaps = [snapshot[b][0] - (snapshot[a][0] + snapshot[a][2]) for a, b in zip(names, names[1:])]
    gap = max(1, min(gaps))
    avail = width - right_margin - x0
    each = (avail - gap * (len(names) - 1)) // len(names)
    if each < 20:
        return
    x = x0
    for i, name in enumerate(names):
        rect = layouts[name]
        w = each if i < len(names) - 1 else (width - right_margin) - x
        layouts[name] = ControlRect(x, rect.y, w, rect.height)
        x += w + gap


def _fit_base_size_row(layouts: dict[str, ControlRect], snapshot: dict[str, tuple[int, int, int, int]], width: int, right_margin: int, base_pref: tuple[int, int] | None) -> None:
    """Image mode: size box at its measured width, aspect box takes the rest.

    The peer's preferred width covers the text and the dropdown button
    at any DPI; the XDL width stays the upper bound and the XDL gap is kept.
    A fixed 40 AppFont (131px at 2x) for "1024" leaves the aspect box ~60px,
    which reads "Squa".
    """
    if not base_pref or base_pref[0] <= 0:
        return
    base = layouts.get("base_size_input")
    aspect = layouts.get("aspect_ratio_selector")
    if base is None or aspect is None:
        return
    bx, _by, bw, _bh = snapshot["base_size_input"]
    gap = max(1, snapshot["aspect_ratio_selector"][0] - (bx + bw))
    new_bw = min(bw, base_pref[0])
    layouts["base_size_input"] = ControlRect(base.x, base.y, new_bw, base.height)
    ax = base.x + new_bw + gap
    aw = (width - right_margin) - ax
    if aw >= 20:
        layouts["aspect_ratio_selector"] = ControlRect(ax, aspect.y, aw, aspect.height)


def _fit_model_selector_row(layouts: dict[str, ControlRect], snapshot: dict[str, tuple[int, int, int, int]], width: int, right_margin: int, *, split_acp_row: bool = False) -> None:
    """Split the model row between model_selector and reasoning_effort dropdown.

    With *split_acp_row* (external ACP backend with both Agent and Model
    selectors populated), the row instead carries agent_selector | model_selector
    | btn_new_session side by side; reasoning_effort stays parked in its slot,
    hidden. Without it, the Agent dropdown shares the model selector's fitted
    rect and the New session button shares the reasoning slot on its right.
    """
    ms = layouts.get("model_selector")
    re_name = "reasoning_effort_selector"
    if ms is None or re_name not in layouts:
        return
    re_w = snapshot[re_name][2]
    col_right = width - right_margin
    gap = 3
    snap_re_x = snapshot[re_name][0]
    snap_ms_x = snapshot["model_selector"][0]
    snap_ms_w = snapshot["model_selector"][2]
    calc_gap = snap_re_x - (snap_ms_x + snap_ms_w)
    if calc_gap > 0:
        gap = calc_gap
    re_x = col_right - re_w
    if re_x < ms.x + 20:
        re_x = ms.x + 20
    if split_acp_row and "agent_selector" in layouts and "btn_new_session" in layouts:
        new_w = snapshot.get("btn_new_session", (0, 0, re_w, 0))[2] or re_w
        avail = col_right - ms.x - 2 * gap
        new_w = max(20, min(new_w, max(20, avail // 3)))
        remaining = avail - new_w
        agent_w = max(20, remaining * 2 // 5)
        model_x = ms.x + agent_w + gap
        model_w = max(20, (col_right - new_w - gap) - model_x)
        if model_w <= 20 and agent_w > 20:
            agent_w = max(20, col_right - new_w - 2 * gap - 20)
            model_x = ms.x + agent_w + gap
            model_w = max(20, (col_right - new_w - gap) - model_x)
        layouts["agent_selector"] = ControlRect(ms.x, ms.y, agent_w, ms.height)
        layouts["model_selector"] = ControlRect(model_x, ms.y, model_w, ms.height)
        layouts["btn_new_session"] = ControlRect(col_right - new_w, ms.y, new_w, ms.height)
        layouts[re_name] = ControlRect(re_x, ms.y, re_w, ms.height)
        return
    mw = max(20, re_x - gap - ms.x)
    layouts["model_selector"] = ControlRect(ms.x, ms.y, mw, ms.height)
    layouts[re_name] = ControlRect(re_x, ms.y, re_w, ms.height)
    # The Agent dropdown shares the model selector's fitted rect, and the New
    # session button shares the reasoning slot on its right.
    if "agent_selector" in layouts:
        layouts["agent_selector"] = layouts["model_selector"]
    if "btn_new_session" in layouts:
        layouts["btn_new_session"] = layouts[re_name]


def fit_snapshot_min_heights(snapshot: dict[str, tuple[int, int, int, int]], min_heights: dict[str, int]) -> dict[str, tuple[int, int, int, int]]:
    """Grow controls to their measured minimum height; push the band below down.

    Take the peer's minimum height and move the rows under it down by
    the same amount; the transcript gives up the space. The status box is
    10 AppFont (16px at 1x). An edit field needs the font height plus its
    frame (21px at 1x, 33px at 2x). AppFont scales the box with the font;
    the frame does not, so at 1x "Ready" touches the top border.
    """
    out = dict(snapshot)
    for name, min_h in min_heights.items():
        rect = out.get(name)
        if rect is None or min_h <= rect[3]:
            continue
        x, y, w, h = rect
        dh = min_h - h
        bottom = y + h
        for other, (ox, oy, ow, oh) in list(out.items()):
            if other != name and other in _BOTTOM_CLUSTER and oy >= bottom:
                out[other] = (ox, oy + dh, ow, oh)
        out[name] = (x, y, w, min_h)
    return out


def _clamp_to_column(x: int, w: int, width: int, right_margin: int) -> tuple[int, int]:
    """Keep a control inside the column. Shrink width, then slide X if needed."""
    max_right = width - right_margin
    if max_right <= 0:
        return 0, max(20, width)
    if x + w > max_right:
        w = max(20, max_right - x)
    if x + w > max_right:
        w = min(w, max(20, max_right))
        x = max(0, max_right - w)
    if x < 0:
        x = 0
    return x, w


def _measure(ctrl: Any, method: str) -> tuple[int, int] | None:
    """(width, height) from XLayoutConstrains on a control, or None when the control is absent or the read fails."""
    if ctrl is None:
        return None
    size = uno_read(getattr(ctrl, method), None)
    if size is None:
        return None
    w, h = size.Width, size.Height
    if not isinstance(w, int) or not isinstance(h, int) or w <= 0 or h <= 0:
        return None
    return w, h


def set_pos_size_if_changed(ctrl: Any, x: int, y: int, w: int, h: int) -> None:
    cur = ctrl.getPosSize()
    if (cur.X, cur.Y, cur.Width, cur.Height) != (x, y, w, h):
        ctrl.setPosSize(x, y, w, h, 15)


class PanelResizeListener(BaseWindowListener):
    """Repositions sidebar controls when the panel root is resized.

    Layout policy: XDL snapshot defines control sizes and bottom-band spacing;
    runtime anchors the bottom band and stretches the transcript to fill the column.
    """

    _c: dict[str, Any]
    _on_dispose: Any
    _in_relayout: bool
    _parent_window: Any
    _viewport_w: int
    _restore_focus: Any
    _pending_win: Any
    # Set by the panel factory when an ACP backend populates both the Agent
    # and Model selectors, so the selector row splits three ways.
    acp_split_row: bool
    last_response_rect: tuple[int, int, int, int] | None
    on_control_replaced: Any

    def __init__(self, controls: dict[str, Any], on_dispose: Any = None, restore_focus: Any = None) -> None:
        self._c = controls
        self._on_dispose = on_dispose
        self._restore_focus = restore_focus
        self._snapshot: dict[str, tuple[int, int, int, int]] | None = None
        self._preferred: dict[str, tuple[int, int]] = {}
        self._in_relayout = False
        self._pending_win = None
        self._parent_window = None
        self._viewport_w = 0
        self.acp_split_row = False
        self.last_response_rect = None
        self.on_control_replaced = None

    def set_windows(self, parent: Any) -> None:
        self._parent_window = parent

    def set_control(self, name: str, ctrl: Any) -> None:
        self._c[name] = ctrl

    def invalidate_measurements(self) -> None:
        self._snapshot = None
        self._preferred.clear()

    def disposing(self, Source: Any) -> None:
        # VCL calls this on deck close. ChatPanelElement.disposing is not
        # invoked then, so this callback is what stops an in-flight send. Do
        # not removeWindowListener here: this listener is already disposing.
        callback = self._on_dispose
        self._on_dispose = None
        if callable(callback):
            try:
                callback()
            except Exception:
                log.exception("sidebar window dispose callback failed")

    def relayout_now(self, win: Any, viewport_w: int = 0) -> None:
        if not win:
            return
        # Do not wait for deck negotiation: initial root width with
        # wider child bounds seeds the horizontal scrollbar until the first widen.
        if viewport_w > 0:
            self._viewport_w = viewport_w
        if self._in_relayout:
            self._pending_win = win
            return
        try:
            self._in_relayout = True
            self._relayout(win)
            if self._pending_win is not None:
                self._relayout(self._pending_win)
        except Exception:
            log.exception("relayout_now failed")
        finally:
            self._in_relayout = False
            self._pending_win = None

    def on_window_resized(self, rEvent: Any) -> None:
        # Do not setPosSize the dialog here. windowResized can beat
        # getHeightForWidth on a widen drag (1x: 465 then hfw 465); snapping
        # back to last deck_hint would fight the splitter.
        self.relayout_now(rEvent.Source)

    def _capture_snapshot(self, win: Any) -> None:
        r = win.getPosSize()
        if r.Width <= 0 or r.Height <= 0:
            return

        snapshot: dict[str, tuple[int, int, int, int]] = {}
        for name, ctrl in self._c.items():
            if not ctrl:
                continue
            cr = ctrl.getPosSize()
            snapshot[name] = (cr.X, cr.Y, cr.Width, cr.Height)

        if "response" not in snapshot:
            return
        min_heights: dict[str, int] = {}
        status = self._c.get("status")
        min_size = _measure(status, "getMinimumSize")
        if min_size is not None:
            min_heights["status"] = min_size[1]
        size = _measure(self._c.get("base_size_input"), "getPreferredSize")
        if size is not None:
            self._preferred["base_size_input"] = size
        self._snapshot = fit_snapshot_min_heights(snapshot, min_heights)

    def _relayout(self, win: Any) -> None:
        r = win.getPosSize()
        w, h = r.Width, r.Height
        if w <= 0 or h <= 0:
            return
        # Cap h against the parent window height (getPosSize().Height) and
        # 3000px. In Calc's sidebar, moving bottom controls down resizes the
        # container, which fires windowResized with a larger height and
        # repeats in Calc dual-panel resize loops.
        if self._parent_window is not None:
            pr = uno_read(self._parent_window.getPosSize, None)
            if pr is not None and pr.Height > 0 and h > pr.Height:
                h = int(pr.Height)
        if h > 3000:
            h = 3000
        # Column is last getHeightForWidth. Before the first hfw, the first
        # layout width (320) is the column so a GTK jump (320→383) is not filled.
        # A windowResized grow without a new deck_hint is GTK, not a drag.
        # Do not setPosSize the dialog here; that can beat hfw on a widen.
        if self._viewport_w <= 0:
            self._viewport_w = w
        elif w > self._viewport_w:
            w = self._viewport_w

        if self._snapshot is None:
            self._capture_snapshot(win)
        snapshot = self._snapshot
        if not snapshot:
            log.warning("_relayout: no snapshot, skip")
            return

        layouts = compute_chat_panel_layout(w, h, snapshot, preferred=self._preferred, split_acp_row=self.acp_split_row)

        for name, rect in layouts.items():
            ctrl = self._c.get(name)
            if ctrl is not None:
                set_pos_size_if_changed(ctrl, rect.x, rect.y, rect.width, rect.height)

        response = layouts["response"]
        self.last_response_rect = (response.x, response.y, response.width, response.height)
        rich = self._c.get("response_rich")
        if rich is not None:

            def _sync_rich() -> None:
                # Lazy: UNO-free boundary (rich_text_control imports UNO).
                from plugin.chatbot.rich_text_control import log_rich_scroll, sync_rich_control_bounds

                log_rich_scroll("relayout", root_w=w, root_h=h)
                new_rich = sync_rich_control_bounds(rich, win, self._c.get("response"), placeholder_rect=self.last_response_rect, restore_focus=self._restore_focus)
                if new_rich is not rich:
                    self.set_control("response_rich", new_rich)
                    if self.on_control_replaced is not None:
                        self.on_control_replaced(new_rich)

            best_effort(_sync_rich, "response_rich sync after relayout")
