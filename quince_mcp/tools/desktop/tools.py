"""MCP tool tree definitions for native Windows UI Automation (`root--desktop`)."""

from quince_mcp.schemas.tool import QuinceTool

from .handlers import (
    _close_window,
    _find_ui_elements,
    _focus_window,
    _get_ui_element,
    _get_ui_tree,
    _invoke_element,
    _move_resize_window,
    _scroll_window,
    _select_element_option,
    _send_keys,
    _set_element_value,
    _take_window_screenshot,
    _toggle_element,
    _wait_for_element,
    _window_state,
)

base_tool_id = "root--desktop"

get_ui_tree = QuinceTool(
    tool_id=f"{base_tool_id}--get-ui-tree",
    description=(
        "RETRIEVE THE ACCESSIBILITY TREE OF A NATIVE WINDOWS APPLICATION WINDOW. "
        "Returns session-scoped element ref_ids (e.g. 'd1', 'd2') with roles, names, "
        "automation_ids, enabled states, values, and supported UIA patterns."
    ),
    handler=_get_ui_tree,
    arguments={
        "window_title": {"type": "string", "description": "Optional window title substring. Defaults to foreground window."},
        "hwnd": {"type": "integer", "description": "Optional exact HWND window handle."},
        "max_depth": {"type": "integer", "description": "Tree traversal depth (1-10, default 4)."},
        "max_elements": {"type": "integer", "description": "Maximum elements returned (1-300, default 120)."},
    },
)

find_ui_elements = QuinceTool(
    tool_id=f"{base_tool_id}--find-ui-elements",
    description=(
        "FIND UI CONTROLS IN A WINDOWS APPLICATION BY NAME, ROLE, OR AUTOMATION_ID. "
        "Returns session-scoped element ref_ids for subsequent desktop actions."
    ),
    handler=_find_ui_elements,
    arguments={
        "query": {"type": "string", "description": "Substring to match against control name or AutomationId."},
        "role": {"type": "string", "description": "Control role such as Button, Edit, CheckBox, ComboBox, MenuItem, TabItem, ListItem, Document."},
        "automation_id": {"type": "string", "description": "Exact UIA AutomationId."},
        "window_title": {"type": "string", "description": "Optional window title substring. Defaults to foreground window."},
        "hwnd": {"type": "integer", "description": "Optional HWND window handle."},
        "interactive_only": {"type": "boolean", "description": "Return only interactive controls."},
        "max_results": {"type": "integer", "description": "Max matches (default 30)."},
    },
)

get_ui_element = QuinceTool(
    tool_id=f"{base_tool_id}--get-ui-element",
    description="INSPECT ONE PREVIOUSLY REFERENCED DESKTOP ELEMENT'S CURRENT STATE AND PATTERNS.",
    handler=_get_ui_element,
    arguments={
        "ref_id": {"type": "string", "description": "Element reference ID (e.g. 'd12')."},
    },
    required_arguments=["ref_id"],
)

wait_for_element = QuinceTool(
    tool_id=f"{base_tool_id}--wait-for-element",
    description="WAIT UNTIL A MATCHING UI CONTROL APPEARS IN A WINDOWS APPLICATION.",
    handler=_wait_for_element,
    arguments={
        "query": {"type": "string", "description": "Control name or AutomationId substring."},
        "role": {"type": "string", "description": "Optional UIA role (e.g. Button, Edit)."},
        "automation_id": {"type": "string", "description": "Optional exact AutomationId."},
        "window_title": {"type": "string", "description": "Optional target window title."},
        "hwnd": {"type": "integer", "description": "Optional HWND window handle."},
        "timeout_seconds": {"type": "number", "description": "Max seconds to wait (default 5.0)."},
    },
)

take_window_screenshot = QuinceTool(
    tool_id=f"{base_tool_id}--take-window-screenshot",
    description="CAPTURE A PNG SCREENSHOT OF A SPECIFIC APPLICATION WINDOW AS FALLBACK WHEN UIA IS INSUFFICIENT.",
    handler=_take_window_screenshot,
    arguments={
        "window_title": {"type": "string", "description": "Optional target window title."},
        "hwnd": {"type": "integer", "description": "Optional HWND handle."},
        "filename": {"type": "string", "description": "Optional PNG filename."},
        "include_base64": {"type": "boolean", "description": "Whether to return base64 PNG payload."},
    },
)

invoke_element = QuinceTool(
    tool_id=f"{base_tool_id}--invoke-element",
    description="INVOKE A BUTTON, MENU ITEM, TAB, OR SELECTABLE CONTROL BY ITS REF_ID.",
    handler=_invoke_element,
    arguments={
        "ref_id": {"type": "string", "description": "Element ref_id returned by get-ui-tree or find-ui-elements."},
    },
    required_arguments=["ref_id"],
)

set_element_value = QuinceTool(
    tool_id=f"{base_tool_id}--set-element-value",
    description="SET TEXT IN AN EDITABLE TEXT FIELD BY REF_ID (REFUSES PASSWORD FIELDS).",
    handler=_set_element_value,
    arguments={
        "ref_id": {"type": "string", "description": "Target Edit/Document element ref_id."},
        "value": {"type": "string", "description": "Text value to enter."},
        "clear_first": {"type": "boolean", "description": "Clear existing text first (default true)."},
    },
    required_arguments=["ref_id", "value"],
)

toggle_element = QuinceTool(
    tool_id=f"{base_tool_id}--toggle-element",
    description="TOGGLE A CHECKBOX OR SWITCH ELEMENT, OR SET IT TO 'on' OR 'off'.",
    handler=_toggle_element,
    arguments={
        "ref_id": {"type": "string", "description": "Target toggleable element ref_id."},
        "target_state": {"type": "string", "description": "Optional target state: 'on' or 'off'."},
    },
    required_arguments=["ref_id"],
)

select_element_option = QuinceTool(
    tool_id=f"{base_tool_id}--select-element-option",
    description="SELECT AN OPTION IN A COMBOBOX, LIST, OR TAB CONTROL.",
    handler=_select_element_option,
    arguments={
        "ref_id": {"type": "string", "description": "Container or SelectionItem ref_id."},
        "option_text": {"type": "string", "description": "Option text to select inside container."},
        "option_ref_id": {"type": "string", "description": "Optional direct option element ref_id."},
    },
    required_arguments=["ref_id"],
)

send_keys = QuinceTool(
    tool_id=f"{base_tool_id}--send-keys",
    description="SEND KEYBOARD SHORTCUT CHORDS (e.g. 'Ctrl+S', 'Alt+Tab', 'Enter') OR TEXT TO A WINDOW.",
    handler=_send_keys,
    arguments={
        "keys": {"type": "string", "description": "Key chord or text to send."},
        "window_title": {"type": "string", "description": "Optional window to focus first."},
        "hwnd": {"type": "integer", "description": "Optional HWND window handle."},
    },
    required_arguments=["keys"],
)

scroll_window = QuinceTool(
    tool_id=f"{base_tool_id}--scroll-window",
    description="SCROLL AN APPLICATION WINDOW OR ACCESSIBLE CONTAINER.",
    handler=_scroll_window,
    arguments={
        "direction": {"type": "string", "description": "'up', 'down', 'left', or 'right'."},
        "amount": {"type": "integer", "description": "Scroll steps (default 3)."},
        "ref_id": {"type": "string", "description": "Optional scrollable container ref_id."},
        "window_title": {"type": "string", "description": "Optional window title substring."},
        "hwnd": {"type": "integer", "description": "Optional HWND handle."},
    },
)

focus_window = QuinceTool(
    tool_id=f"{base_tool_id}--focus-window",
    description="BRING A WINDOWS APPLICATION WINDOW TO THE FOREGROUND AND RESTORE IF MINIMIZED.",
    handler=_focus_window,
    arguments={
        "window_title": {"type": "string", "description": "Window title substring."},
        "hwnd": {"type": "integer", "description": "Optional HWND window handle."},
    },
)

window_state = QuinceTool(
    tool_id=f"{base_tool_id}--window-state",
    description="MAXIMIZE, MINIMIZE, OR RESTORE AN APPLICATION WINDOW.",
    handler=_window_state,
    arguments={
        "state": {"type": "string", "description": "'maximize', 'minimize', or 'restore'."},
        "window_title": {"type": "string", "description": "Optional target window title."},
        "hwnd": {"type": "integer", "description": "Optional HWND window handle."},
    },
    required_arguments=["state"],
)

move_resize_window = QuinceTool(
    tool_id=f"{base_tool_id}--move-resize-window",
    description="MOVE OR RESIZE AN APPLICATION WINDOW TO SPECIFIC SCREEN COORDINATES AND DIMENSIONS.",
    handler=_move_resize_window,
    arguments={
        "x": {"type": "integer", "description": "New X coordinate."},
        "y": {"type": "integer", "description": "New Y coordinate."},
        "width": {"type": "integer", "description": "New width in pixels."},
        "height": {"type": "integer", "description": "New height in pixels."},
        "window_title": {"type": "string", "description": "Optional target window title."},
        "hwnd": {"type": "integer", "description": "Optional HWND handle."},
    },
)

close_window = QuinceTool(
    tool_id=f"{base_tool_id}--close-window",
    description="CLOSE A SPECIFIC APPLICATION WINDOW SAFELY VIA WM_CLOSE.",
    handler=_close_window,
    arguments={
        "window_title": {"type": "string", "description": "Target window title substring."},
        "hwnd": {"type": "integer", "description": "Exact HWND window handle."},
    },
)

desktop = QuinceTool(
    tool_id=base_tool_id,
    description=(
        "NATIVE WINDOWS DESKTOP UI AUTOMATION (ACCESSIBILITY-FIRST). "
        "Inspect UI trees, find controls, read values, invoke buttons, type into fields, "
        "toggle switches, select options, send shortcuts, capture window screenshots, and manage windows "
        "for desktop apps like VS Code, File Explorer, Notepad, Windows Settings, and Terminal."
    ),
    kind="category",
    children=[
        get_ui_tree,
        find_ui_elements,
        get_ui_element,
        wait_for_element,
        take_window_screenshot,
        invoke_element,
        set_element_value,
        toggle_element,
        select_element_option,
        send_keys,
        scroll_window,
        focus_window,
        window_state,
        move_resize_window,
        close_window,
    ],
)

desktop_tool_tree = {
    base_tool_id: desktop,
    f"{base_tool_id}--get-ui-tree": get_ui_tree,
    f"{base_tool_id}--find-ui-elements": find_ui_elements,
    f"{base_tool_id}--get-ui-element": get_ui_element,
    f"{base_tool_id}--wait-for-element": wait_for_element,
    f"{base_tool_id}--take-window-screenshot": take_window_screenshot,
    f"{base_tool_id}--invoke-element": invoke_element,
    f"{base_tool_id}--set-element-value": set_element_value,
    f"{base_tool_id}--toggle-element": toggle_element,
    f"{base_tool_id}--select-element-option": select_element_option,
    f"{base_tool_id}--send-keys": send_keys,
    f"{base_tool_id}--scroll-window": scroll_window,
    f"{base_tool_id}--focus-window": focus_window,
    f"{base_tool_id}--window-state": window_state,
    f"{base_tool_id}--move-resize-window": move_resize_window,
    f"{base_tool_id}--close-window": close_window,
}
