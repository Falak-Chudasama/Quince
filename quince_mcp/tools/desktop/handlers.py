"""Handlers wrapping Windows UIA desktop automation primitives for Quince MCP."""

from __future__ import annotations

from typing import Any

from quince_mcp.tools.desktop import uia


def _get_ui_tree(
    window_title: str | None = None,
    hwnd: int | None = None,
    max_depth: int = 4,
    max_elements: int = 120,
) -> dict[str, Any]:
    return uia.get_ui_tree(
        window_title=window_title,
        hwnd=hwnd,
        max_depth=max_depth,
        max_elements=max_elements,
    )


def _find_ui_elements(
    query: str | None = None,
    role: str | None = None,
    automation_id: str | None = None,
    window_title: str | None = None,
    hwnd: int | None = None,
    interactive_only: bool = False,
    max_results: int = 30,
) -> dict[str, Any]:
    return uia.find_ui_elements(
        query=query,
        role=role,
        automation_id=automation_id,
        window_title=window_title,
        hwnd=hwnd,
        interactive_only=interactive_only,
        max_results=max_results,
    )


def _get_ui_element(ref_id: str) -> dict[str, Any]:
    return uia.get_ui_element(ref_id=ref_id)


def _wait_for_element(
    query: str | None = None,
    role: str | None = None,
    automation_id: str | None = None,
    window_title: str | None = None,
    hwnd: int | None = None,
    timeout_seconds: float = 5.0,
) -> dict[str, Any]:
    return uia.wait_for_element(
        query=query,
        role=role,
        automation_id=automation_id,
        window_title=window_title,
        hwnd=hwnd,
        timeout_seconds=timeout_seconds,
    )


def _take_window_screenshot(
    window_title: str | None = None,
    hwnd: int | None = None,
    filename: str | None = None,
    include_base64: bool = False,
) -> dict[str, Any]:
    return uia.take_window_screenshot(
        window_title=window_title,
        hwnd=hwnd,
        filename=filename,
        include_base64=include_base64,
    )


def _invoke_element(ref_id: str) -> dict[str, Any]:
    return uia.invoke_element(ref_id=ref_id)


def _set_element_value(
    ref_id: str,
    value: str,
    clear_first: bool = True,
) -> dict[str, Any]:
    return uia.set_element_value(
        ref_id=ref_id,
        value=value,
        clear_first=clear_first,
    )


def _toggle_element(
    ref_id: str,
    target_state: str | None = None,
) -> dict[str, Any]:
    return uia.toggle_element(ref_id=ref_id, target_state=target_state)


def _select_element_option(
    ref_id: str,
    option_text: str | None = None,
    option_ref_id: str | None = None,
) -> dict[str, Any]:
    return uia.select_element_option(
        ref_id=ref_id,
        option_text=option_text,
        option_ref_id=option_ref_id,
    )


def _send_keys(
    keys: str,
    window_title: str | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    return uia.send_keys(keys=keys, window_title=window_title, hwnd=hwnd)


def _scroll_window(
    direction: str = "down",
    amount: int = 3,
    ref_id: str | None = None,
    window_title: str | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    return uia.scroll_window(
        direction=direction,
        amount=amount,
        ref_id=ref_id,
        window_title=window_title,
        hwnd=hwnd,
    )


def _focus_window(
    window_title: str | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    return uia.focus_window(window_title=window_title, hwnd=hwnd)


def _window_state(
    state: str,
    window_title: str | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    return uia.window_state(state=state, window_title=window_title, hwnd=hwnd)


def _move_resize_window(
    x: int | None = None,
    y: int | None = None,
    width: int | None = None,
    height: int | None = None,
    window_title: str | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    return uia.move_resize_window(
        x=x,
        y=y,
        width=width,
        height=height,
        window_title=window_title,
        hwnd=hwnd,
    )


def _close_window(
    window_title: str | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    return uia.close_window(window_title=window_title, hwnd=hwnd)
