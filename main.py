"""
gxbuildwatch
============

Ventana que muestra, mientras GeneXus compila (Build All, Rebuild All,
Build With This Only o F5), qué procesos se abren y se ejecutan, y al
terminar cuáles quedaron activos.

Ejecutar:  python main.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

# Antes de importar flet o psutil: si faltan, este paso los instala.
from bootstrap import ensure_requirements

if not ensure_requirements():
    raise SystemExit(
        "Faltan dependencias y no se pudieron instalar. "
        "Ejecutá a mano: pip install -r requirements.txt"
    )

import flet as ft
import psutil

from monitor import DEFAULT_CONFIG, Monitor, kill_process

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
REPORTS_DIR = BASE_DIR / "reports"
ICON_PNG = BASE_DIR / "gxbuildwatch.png"
ICON_ICO = BASE_DIR / "gxbuildwatch.ico"

BG_KEY = "bg_color"
DEFAULT_BG = "#ffffff"

APP_VERSION = "1.0.0"
DEVELOPER = "Design System"

# Medidas del armado, en píxeles lógicos.
CONFIG_WIDTH = 330
GAP = 10
PAGE_PADDING = 12

# Ancho útil de la ventana en píxeles lógicos, medido por Win32. `page.width`
# no sirve: a veces informa el tamaño anterior al que Flet aplica, y de ahí
# salía la franja blanca a la derecha del panel.
WIN_METRICS = {"units": 0.0}

# Nombre y color de fondo que ofrece la paleta.
PALETTE: list[tuple[str, str]] = [
    ("Blanco", "#ffffff"),
    ("Gris claro", "#f2f4f7"),
    ("Crema", "#fbf6e9"),
    ("Celeste", "#e9f1f8"),
    ("Grafito", "#1e1e1e"),
    ("Azul noche", "#0f172a"),
    ("Nord", "#2e3440"),
    ("Verde profundo", "#10231c"),
]

# Indicaciones de configuración que muestra la columna derecha.
ROUTE_HINTS: list[tuple[str, str]] = [
    (
        "Log de build",
        "de ahí se leen los marcadores de inicio y fin de cada acción. "
        "Si el archivo no existe, la ventana no detecta nada.",
    ),
    (
        "KB",
        "se usa para etiquetar cada proceso con la KB a la que pertenece: "
        "compara /p:KBPath= y la carpeta KBs\\<nombre> de su línea de comandos.",
    ),
    (
        "Ubicación del log",
        "el log está dentro de la carpeta de la KB, en OutputLogs\\Build.log.",
    ),
]

GENEXUS_STEPS: list[str] = [
    "Tools → Options",
    "Pestaña Build",
]

CONFIG_PROPERTIES: list[tuple[str, str]] = [
    ("Close Generator", "True"),
    ("Close Specifier", "True"),
    ("Build With This Only", "Force Generation"),
    ("Concurrent Generation", "False"),
]


# ---------------------------------------------------------------------------
# Color
# ---------------------------------------------------------------------------


def _rgb(value: str) -> tuple[int, int, int]:
    text = value.strip().lstrip("#")
    if len(text) == 3:
        text = "".join(char * 2 for char in text)
    if len(text) != 6:
        raise ValueError(f"color inválido: {value!r}")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % rgb


def _valid_hex(value: str) -> bool:
    try:
        _rgb(value)
    except ValueError:
        return False
    return True


def _luminance(value: str) -> float:
    def channel(raw: int) -> float:
        level = raw / 255
        return level / 12.92 if level <= 0.03928 else ((level + 0.055) / 1.055) ** 2.4

    red, green, blue = _rgb(value)
    return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)


def _contrast(first: str, second: str) -> float:
    light_a, light_b = _luminance(first), _luminance(second)
    high, low = max(light_a, light_b), min(light_a, light_b)
    return (high + 0.05) / (low + 0.05)


def _mix(base: str, toward: str, amount: float) -> str:
    """Mezcla `base` con `toward`: 0 devuelve base, 1 devuelve toward."""
    base_rgb, toward_rgb = _rgb(base), _rgb(toward)
    return _hex(
        tuple(
            round(b + (t - b) * amount)
            for b, t in zip(base_rgb, toward_rgb)
        )
    )


def _readable_on(background: str) -> str:
    """Negro o blanco: el que tenga mayor contraste sobre el fondo."""
    dark, light = "#111827", "#ffffff"
    return dark if _contrast(background, dark) >= _contrast(background, light) else light


def _theme(background: str) -> dict:
    text = _readable_on(background)
    dark_background = _luminance(background) < 0.45
    return {
        "bg": background,
        "text": text,
        "muted": _mix(text, background, 0.36),
        "panel": _mix(background, text, 0.06),
        "panel_alt": _mix(background, text, 0.11),
        "border": _mix(background, text, 0.17),
        "ok": "#4ade80" if dark_background else "#146c2e",
        "err": "#f87171" if dark_background else "#b42318",
        "info": "#60a5fa" if dark_background else "#0550ae",
        "warn": "#fbbf24" if dark_background else "#8a6100",
        "on_accent": "#0b1220" if dark_background else "#ffffff",
    }


# ---------------------------------------------------------------------------
# Icono de la ventana
# ---------------------------------------------------------------------------


def stamp_window_icon(window_title: str, icon_path: Path, attempts: int = 60) -> None:
    """Pone el icono en la ventana nativa.

    Flet 1.1.2 no aplica `page.window.icon` sobre el marco de la ventana: el
    icono del título y de la barra de tareas sale del ejecutable del cliente.
    Mientras la ventana exista en el escritorio, se lo estampa por Win32.
    """
    if sys.platform != "win32" or not icon_path.exists():
        return

    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return

    user32 = ctypes.WinDLL("user32", use_last_error=True)

    WM_SETICON = 0x0080
    ICON_SMALL, ICON_BIG = 0, 1
    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x0010
    LR_DEFAULTSIZE = 0x0040

    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SendMessageW.restype = ctypes.c_void_p
    user32.SendMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]

    big = user32.LoadImageW(
        None, str(icon_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE
    )
    small = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
    if not big:
        return

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    handles: list[int] = []

    def collect(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length:
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if buffer.value == window_title:
                handles.append(hwnd)
        return True

    callback = enum_proc(collect)
    for _ in range(attempts):
        handles.clear()
        user32.EnumWindows(callback, 0)
        if handles:
            for hwnd in handles:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, big)
                if small:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, small)
            return
        time.sleep(0.5)


def watch_window_size(window_title: str, attempts: int = 60) -> None:
    """Mide la ventana cada segundo y guarda su ancho en unidades lógicas.

    Se mide con Win32 en vez de leer `page.width`: el valor que informa Flet
    puede quedar con el tamaño anterior al que el cliente aplica, y con ese
    dato el layout queda corto y aparece una franja vacía a la derecha.
    """
    if sys.platform != "win32":
        return

    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetDpiForWindow.restype = wintypes.UINT

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    handles: list[int] = []

    def collect(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length:
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if buffer.value == window_title:
                handles.append(hwnd)
        return True

    callback = enum_proc(collect)
    hwnd = 0
    for _ in range(attempts):
        handles.clear()
        user32.EnumWindows(callback, 0)
        if handles:
            hwnd = handles[0]
            break
        time.sleep(0.5)
    if not hwnd:
        return

    rect = wintypes.RECT()
    while True:
        try:
            if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
                time.sleep(1.0)
                continue
            width = rect.right - rect.left
            dpi = user32.GetDpiForWindow(hwnd) or 96
            if width > 0:
                WIN_METRICS["units"] = width / (dpi / 96.0)
        except Exception:
            return
        time.sleep(1.0)


# ---------------------------------------------------------------------------
# Configuración
# ---------------------------------------------------------------------------


def load_config() -> dict:
    config = dict(DEFAULT_CONFIG)
    saved: dict = {}
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                config.update({k: v for k, v in saved.items() if k in DEFAULT_CONFIG})
        except (json.JSONDecodeError, OSError):
            saved = {}
    saved_bg = saved.get(BG_KEY) if isinstance(saved, dict) else None
    config[BG_KEY] = saved_bg if isinstance(saved_bg, str) and _valid_hex(saved_bg) else DEFAULT_BG
    return config


def save_config(config: dict) -> None:
    CONFIG_PATH.write_text(
        json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------


def main(page: ft.Page) -> None:
    page.title = "GX Build Watch"
    page.window.width = 1320
    page.window.height = 820
    page.window.min_width = 1060
    page.window.min_height = 600
    page.padding = ft.Padding(12, 12, 12, 12)
    page.spacing = 8
    page.horizontal_alignment = ft.CrossAxisAlignment.STRETCH
    page.window.icon = str(ICON_ICO if ICON_ICO.exists() else ICON_PNG)
    threading.Thread(
        target=stamp_window_icon,
        args=(page.title, ICON_ICO),
        daemon=True,
    ).start()
    threading.Thread(
        target=watch_window_size,
        args=(page.title,),
        daemon=True,
    ).start()

    config = load_config()
    monitor = Monitor(config)

    theme = _theme(config[BG_KEY])

    # --- encabezado --------------------------------------------------------

    app_icon = ft.Image(
        src=str(ICON_PNG),
        width=30,
        height=30,
        fit=ft.BoxFit.CONTAIN,
        border_radius=6,
    )
    title = ft.Text("GX Build Watch", size=18, weight=ft.FontWeight.BOLD, color=theme["text"])
    subtitle = ft.Text("procesos que abre GeneXus al compilar", size=11, color=theme["muted"])

    report_button = ft.IconButton(
        icon=ft.Icons.SAVE_ALT,
        icon_color=theme["text"],
        icon_size=20,
        tooltip="Guardar el informe y abrirlo",
    )

    palette_button = ft.IconButton(
        icon=ft.Icons.PALETTE,
        icon_color=theme["text"],
        icon_size=20,
        tooltip="Color de fondo",
    )

    header_divider = ft.Divider(height=1, thickness=1, color=theme["border"])

    # --- rutas y acciones --------------------------------------------------

    picker = ft.FilePicker()
    page.services.append(picker)

    async def pick_kb(_=None) -> None:
        path = await picker.get_directory_path(dialog_title="Elegí la carpeta de la KB")
        if path:
            kb_field.value = path
            status_detail.value = "Carpeta de KB seleccionada."
            page.update()

    async def pick_log(_=None) -> None:
        files = await picker.pick_files(
            dialog_title="Elegí el log de build",
            allowed_extensions=["log", "txt"],
            allow_multiple=False,
        )
        if files:
            log_field.value = files[0].path or ""
            status_detail.value = "Log de build seleccionado."
            page.update()

    kb_open = ft.IconButton(
        icon=ft.Icons.FOLDER_OPEN,
        icon_color=theme["text"],
        icon_size=18,
        tooltip="Elegir la carpeta de la KB",
        on_click=pick_kb,
    )
    log_open = ft.IconButton(
        icon=ft.Icons.FOLDER_OPEN,
        icon_color=theme["text"],
        icon_size=18,
        tooltip="Elegir el archivo de log",
        on_click=pick_log,
    )

    kb_field = ft.TextField(
        label="KB",
        value=config["kb_path"],
        dense=True,
        expand=True,
    )
    log_field = ft.TextField(
        label="Log de build",
        value=config["log_path"],
        dense=True,
        expand=True,
    )

    kb_row = ft.Row(
        controls=[kb_field, kb_open],
        spacing=6,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
    log_row = ft.Row(
        controls=[log_field, log_open],
        spacing=6,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    status_text = ft.Text(value="Iniciando…", size=15, weight=ft.FontWeight.BOLD)
    status_detail = ft.Text(value="", size=11, color=theme["muted"])

    status_card = ft.Container(
        content=ft.Column(controls=[status_text, status_detail], spacing=2),
        padding=10,
        bgcolor=theme["panel"],
        border=ft.Border.all(1, theme["border"]),
        border_radius=6,
    )

    btn_start = ft.FilledButton("Iniciar", icon=ft.Icons.PLAY_ARROW)
    btn_paths = ft.OutlinedButton("Aplicar rutas", icon=ft.Icons.REFRESH)
    btn_clear = ft.OutlinedButton("Limpiar", icon=ft.Icons.DELETE_SWEEP)
    buttons = [btn_start, btn_paths, btn_clear]

    # --- tablas ------------------------------------------------------------

    def columns_activos() -> list[ft.DataColumn]:
        return [
            ft.DataColumn(ft.Text(name, size=11, color=theme["muted"]))
            for name in ("Proceso", "PID", "Inicio", "Duración", "CPU s", "KB", "Estado", "Working")
        ]

    def columns_survivors() -> list[ft.DataColumn]:
        return [
            ft.DataColumn(ft.Text(name, size=11, color=theme["muted"]))
            for name in ("Proceso", "PID", "CPU s", "KB", "Origen", "")
        ]

    events_table = ft.DataTable(
        columns=columns_activos(),
        rows=[],
        column_spacing=10,
        heading_row_color=theme["panel_alt"],
        heading_row_height=28,
        data_row_min_height=28,
        divider_thickness=0.5,
    )

    survivors_table = ft.DataTable(
        columns=columns_survivors(),
        rows=[],
        column_spacing=10,
        heading_row_color=theme["panel_alt"],
        heading_row_height=28,
        data_row_min_height=28,
        divider_thickness=0.5,
    )

    events_empty = ft.Text("Sin procesos activos.", size=11, color=theme["muted"], visible=False)
    log_text = ft.Text(value="", size=10, color=theme["muted"], selectable=True)

    events_title = ft.Text("Procesos activos ahora", size=12, weight=ft.FontWeight.BOLD, color=theme["text"])
    survivors_title = ft.Text("Seguían activos al terminar", size=12, weight=ft.FontWeight.BOLD, color=theme["text"])

    def table_panel(
        title: ft.Text, table: ft.DataTable, extra: ft.Control | None
    ) -> ft.Container:
        controls: list[ft.Control] = [title]
        if extra is not None:
            controls.append(extra)
        # El Row con scroll acota el ancho de la tabla al panel: si no, la tabla
        # impone su ancho natural y empuja la columna de configuración fuera.
        controls.append(ft.Row(controls=[table], scroll=ft.ScrollMode.AUTO))
        return ft.Container(
            content=ft.Column(
                controls=controls,
                spacing=4,
                scroll=ft.ScrollMode.AUTO,
                expand=True,
            ),
            padding=8,
            border=ft.Border.all(1, theme["border"]),
            border_radius=6,
        )

    events_panel = table_panel(events_title, events_table, events_empty)
    survivors_panel = table_panel(survivors_title, survivors_table, None)
    events_panel.expand = 3
    survivors_panel.expand = 2

    tables_row = ft.Row(
        controls=[events_panel, survivors_panel],
        spacing=8,
        expand=True,
        vertical_alignment=ft.CrossAxisAlignment.STRETCH,
    )

    log_box = ft.Container(
        content=log_text,
        padding=8,
        bgcolor=theme["panel"],
        border=ft.Border.all(1, theme["border"]),
        border_radius=6,
    )

    # --- columna derecha: configuración recomendada ------------------------

    config_title = ft.Text("Configuración recomendada", size=12, weight=ft.FontWeight.BOLD, color=theme["text"])
    config_hint = ft.Text(
        "Antes de usar la ventana, indicá la KB y el archivo de log de esa KB.",
        size=10,
        color=theme["muted"],
    )

    panel_strong: list[ft.Text] = [config_title]
    panel_soft: list[ft.Text] = [config_hint]

    def strong_label(value: str, size: int = 11) -> ft.Text:
        label = ft.Text(value, size=size, weight=ft.FontWeight.BOLD, color=theme["text"])
        panel_strong.append(label)
        return label

    def soft_label(value: str, size: int = 10) -> ft.Text:
        label = ft.Text(value, size=size, color=theme["muted"])
        panel_soft.append(label)
        return label

    routes_block: list[ft.Control] = [strong_label("1. Rutas: KB y log")]
    for route_name, reason in ROUTE_HINTS:
        routes_block.append(soft_label(f"• {route_name}: {reason}"))

    genexus_block: list[ft.Control] = [strong_label("2. En GeneXus")]
    for step in GENEXUS_STEPS:
        genexus_block.append(soft_label(f"• {step}"))

    prop_texts: list[tuple[ft.Text, ft.Text]] = []
    prop_rows: list[ft.Control] = []
    for name, value in CONFIG_PROPERTIES:
        name_text = ft.Text(name, size=11, color=theme["text"], expand=True)
        value_text = ft.Text(value, size=11, weight=ft.FontWeight.BOLD, color=theme["ok"])
        prop_texts.append((name_text, value_text))
        prop_rows.append(ft.Row(controls=[name_text, value_text], spacing=6))

    config_panel = ft.Container(
        content=ft.Column(
            controls=[
                config_title,
                config_hint,
                ft.Divider(height=12, color=theme["border"]),
                *routes_block,
                ft.Divider(height=10, color=theme["border"]),
                *genexus_block,
                ft.Text("Propiedades", size=10, color=theme["muted"]),
                *prop_rows,
            ],
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
        ),
        padding=12,
        width=CONFIG_WIDTH,
        bgcolor=theme["panel"],
        border=ft.Border.all(1, theme["border"]),
        border_radius=6,
    )

    # --- armado ------------------------------------------------------------

    left_column = ft.Column(
        controls=[
            status_card,
            ft.Column(
                controls=[kb_row, log_row],
                spacing=6,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            ft.Row(controls=buttons, spacing=8, wrap=True),
            tables_row,
            log_box,
        ],
        spacing=8,
        expand=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )

    info_button = ft.IconButton(
        icon=ft.Icons.INFO_OUTLINE,
        icon_color=theme["text"],
        icon_size=20,
        tooltip="Acerca de GX Build Watch",
    )

    header_spacer = ft.Container(expand=True)

    header_row = ft.Row(
        controls=[
            app_icon,
            title,
            subtitle,
            header_spacer,
            report_button,
            palette_button,
            info_button,
        ],
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    body_row = ft.Row(
        controls=[left_column, config_panel],
        spacing=GAP,
        expand=True,
        vertical_alignment=ft.CrossAxisAlignment.STRETCH,
    )

    page.add(header_row, header_divider, body_row)

    # --- acciones ----------------------------------------------------------

    def apply_config(_=None) -> None:
        was_running = monitor.running
        monitor.stop()
        config["kb_path"] = kb_field.value.strip()
        config["log_path"] = log_field.value.strip()
        save_config(config)
        monitor.config.update(
            {"kb_path": config["kb_path"], "log_path": config["log_path"]}
        )
        monitor.log_path = Path(config["log_path"])
        monitor.reset_log_position()
        # No se arranca solo: si estaba corriendo se reanuda, si no, queda
        # esperando a que el usuario apriete Iniciar.
        if was_running:
            monitor.start()
        sync_start_button()
        status_detail.value = "Configuración aplicada."
        page.update()

    button_state = {"running": None}

    def sync_start_button(force: bool = False) -> None:
        """Un solo botón: Iniciar si el monitor está parado, Detener si corre."""
        running = monitor.running
        if not force and button_state["running"] == running:
            return
        button_state["running"] = running
        btn_start.content = "Detener" if running else "Iniciar"
        btn_start.icon = ft.Icons.STOP if running else ft.Icons.PLAY_ARROW
        btn_start.style = ft.ButtonStyle(
            color=theme["on_accent"],
            bgcolor=theme["err"] if running else theme["info"],
        )

    def toggle_monitor(_=None) -> None:
        if monitor.running:
            monitor.stop()
            status_detail.value = "Monitor detenido."
        else:
            monitor.start()
            status_detail.value = "Monitor iniciado."
        sync_start_button()
        page.update()

    def clear_all(_=None) -> None:
        with monitor._lock:
            monitor.runs.clear()
            monitor.history.clear()
            monitor.open_events.clear()
            monitor.current = None
            monitor._run_seq = 0
            monitor.log_tail.clear()
        monitor.reset_log_position()
        status_detail.value = "Historial borrado."
        page.update()

    def save_report(_=None) -> None:
        REPORTS_DIR.mkdir(exist_ok=True)
        target = REPORTS_DIR / f"informe_{datetime.now():%Y%m%d_%H%M%S}.txt"
        target.write_text(monitor.report_text(), encoding="utf-8")
        status_detail.value = f"Informe guardado en {target}"
        page.update()
        try:
            os.startfile(target)  # type: ignore[attr-defined]
        except OSError as error:
            status_detail.value = f"Informe guardado, pero no se pudo abrir: {error}"
            page.update()

    btn_start.on_click = toggle_monitor
    btn_paths.on_click = apply_config
    report_button.on_click = save_report
    btn_clear.on_click = clear_all

    # --- paleta ------------------------------------------------------------

    state = {"signature": ""}

    def apply_palette(background: str) -> None:
        theme.update(_theme(background))
        config[BG_KEY] = background
        save_config(config)
        state["signature"] = ""

        page.bgcolor = theme["bg"]

        title.color = theme["text"]
        subtitle.color = theme["muted"]
        palette_button.icon_color = theme["text"]
        report_button.icon_color = theme["text"]
        info_button.icon_color = theme["text"]
        kb_open.icon_color = theme["text"]
        log_open.icon_color = theme["text"]
        header_divider.color = theme["border"]

        for field in (kb_field, log_field):
            field.color = theme["text"]
            field.label_style = ft.TextStyle(color=theme["muted"], size=11)
            field.border = {
                ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                    side=ft.BorderSide(1, theme["border"])
                ),
                ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                    side=ft.BorderSide(1, theme["info"])
                ),
            }
            field.cursor_color = theme["info"]

        sync_start_button(force=True)
        for button in buttons[1:]:
            button.style = ft.ButtonStyle(
                color=theme["text"],
                side=ft.BorderSide(1, theme["border"]),
            )

        status_card.bgcolor = theme["panel"]
        status_card.border = ft.Border.all(1, theme["border"])
        status_detail.color = theme["muted"]

        events_title.color = theme["text"]
        survivors_title.color = theme["text"]
        events_empty.color = theme["muted"]
        log_text.color = theme["muted"]
        log_box.bgcolor = theme["panel"]
        log_box.border = ft.Border.all(1, theme["border"])
        for panel in (events_panel, survivors_panel):
            panel.border = ft.Border.all(1, theme["border"])

        events_table.columns = columns_activos()
        events_table.heading_row_color = theme["panel_alt"]
        survivors_table.columns = columns_survivors()
        survivors_table.heading_row_color = theme["panel_alt"]

        config_panel.bgcolor = theme["panel"]
        config_panel.border = ft.Border.all(1, theme["border"])
        for text in panel_strong:
            text.color = theme["text"]
        for text in panel_soft:
            text.color = theme["muted"]
        for name_text, value_text in prop_texts:
            name_text.color = theme["text"]
            value_text.color = theme["ok"]

        page.update()

    def open_palette(_=None) -> None:
        swatches: list[ft.Control] = []
        for name, background in PALETTE:
            def pick(_event, value: str = background) -> None:
                apply_palette(value)
                page.pop_dialog()

            swatches.append(
                ft.Container(
                    width=34,
                    height=34,
                    bgcolor=background,
                    border=ft.Border.all(1, theme["border"]),
                    border_radius=17,
                    tooltip=name,
                    on_click=pick,
                )
            )

        page.show_dialog(
            ft.AlertDialog(
                title=ft.Text("Color de fondo", size=15, color=theme["text"]),
                content=ft.Row(
                    controls=swatches, wrap=True, spacing=10, run_spacing=10, width=200
                ),
                actions=[
                    ft.TextButton("Cerrar", on_click=lambda _e: page.pop_dialog())
                ],
                bgcolor=theme["panel"],
            )
        )

    palette_button.on_click = open_palette

    def open_info(_=None) -> None:
        icon = ft.Image(src=str(ICON_PNG), width=56, height=56, border_radius=14)
        version_chip = ft.Container(
            content=ft.Text(f"v{APP_VERSION}", size=10, color=theme["muted"]),
            padding=ft.Padding.symmetric(horizontal=9, vertical=2),
            bgcolor=theme["panel_alt"],
            border_radius=20,
        )

        header = ft.Row(
            controls=[
                icon,
                ft.Column(
                    controls=[
                        ft.Text(
                            "GX Build Watch",
                            size=17,
                            weight=ft.FontWeight.BOLD,
                            color=theme["text"],
                        ),
                        version_chip,
                    ],
                    spacing=5,
                    tight=True,
                ),
            ],
            spacing=14,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        def field(label: str, value: str) -> ft.Column:
            return ft.Column(
                controls=[
                    ft.Text(
                        label.upper(),
                        size=9,
                        weight=ft.FontWeight.BOLD,
                        color=theme["muted"],
                    ),
                    ft.Text(value, size=12, color=theme["text"]),
                ],
                spacing=3,
                tight=True,
            )

        content = ft.Container(
            width=440,
            content=ft.Column(
                controls=[
                    header,
                    ft.Divider(height=1, thickness=1, color=theme["border"]),
                    field("Desarrollador", DEVELOPER),
                    field(
                        "Qué hace",
                        "Muestra qué procesos abre GeneXus al compilar y cuáles "
                        "quedan activos al terminar, leyendo el log de build y la "
                        "lista de procesos del sistema.",
                    ),
                ],
                spacing=16,
                tight=True,
            ),
        )

        page.show_dialog(
            ft.AlertDialog(
                content=content,
                content_padding=ft.Padding(24, 22, 24, 8),
                bgcolor=theme["panel"],
                shape=ft.RoundedRectangleBorder(radius=14),
                actions=[
                    ft.TextButton(
                        "Cerrar",
                        on_click=lambda _e: page.pop_dialog(),
                        style=ft.ButtonStyle(color=theme["info"]),
                    )
                ],
            )
        )

    info_button.on_click = open_info

    # Deja aplicado el color guardado (o el blanco) antes del primer refresco.
    apply_palette(config[BG_KEY])

    # --- refresco ----------------------------------------------------------

    def cell(value: str, color: str | None = None, size: int = 11) -> ft.DataCell:
        return ft.DataCell(ft.Text(value=value or "", size=size, color=color))

    def tag(value: str, color: str) -> ft.Control:
        """Etiqueta rellena con el color del acento, legible en cualquier tema."""
        return ft.Container(
            content=ft.Text(
                value,
                size=10,
                weight=ft.FontWeight.BOLD,
                color=_readable_on(color),
            ),
            bgcolor=color,
            padding=ft.Padding(9, 2, 9, 2),
            border_radius=11,
        )

    def block(value: str, color: str) -> ft.Control:
        """Celda resaltada: fondo pleno y claro, esquinas rectas, ocupa la celda."""
        fondo = _mix(color, "#ffffff", 0.20)
        return ft.Container(
            content=ft.Text(
                value,
                size=10,
                weight=ft.FontWeight.BOLD,
                color=_readable_on(fondo),
                text_align=ft.TextAlign.CENTER,
            ),
            bgcolor=fondo,
            width=112,
            height=27,
            expand=True,
            alignment=ft.Alignment.CENTER,
            border_radius=0,
        )

    def do_kill(event: dict) -> None:
        page.pop_dialog()
        result = kill_process(event["pid"], event.get("started_ts", 0.0))
        status_detail.value = f"{event['name']} ({event['pid']}): {result}"
        state["signature"] = ""
        page.update()

    def ask_kill(event: dict) -> None:
        page.show_dialog(
            ft.AlertDialog(
                title=ft.Text("Terminar proceso", size=15, color=theme["text"]),
                content=ft.Column(
                    controls=[
                        ft.Text(
                            f"{event['name']}  —  PID {event['pid']}",
                            size=12,
                            weight=ft.FontWeight.BOLD,
                            color=theme["text"],
                        ),
                        ft.Text(
                            "Se cierra el proceso ahora. Lo que estuviera haciendo "
                            "a medias se pierde.",
                            size=11,
                            color=theme["muted"],
                        ),
                    ],
                    spacing=8,
                    tight=True,
                ),
                actions=[
                    ft.TextButton(
                        "Cancelar",
                        on_click=lambda _e: page.pop_dialog(),
                        style=ft.ButtonStyle(color=theme["muted"]),
                    ),
                    ft.FilledButton(
                        "Terminar",
                        on_click=lambda _e: do_kill(event),
                        style=ft.ButtonStyle(
                            bgcolor=theme["err"], color=theme["on_accent"]
                        ),
                    ),
                ],
                bgcolor=theme["panel"],
                shape=ft.RoundedRectangleBorder(radius=14),
            )
        )

    def accion_celda(event: dict) -> ft.Control:
        # Los que ya existían antes del build son los permanentes de la
        # instalación (el IDE, su daemon de MSBuild): no se ofrecen.
        if event["preexisting"]:
            return ft.Container()
        return ft.IconButton(
            icon=ft.Icons.CLOSE,
            icon_size=14,
            icon_color=theme["err"],
            tooltip="Terminar este proceso",
            style=ft.ButtonStyle(padding=2),
            on_click=lambda _e, ev=event: ask_kill(ev),
        )

    def render(data: dict) -> None:
        sync_start_button()
        run = data["run"]
        if run["active"]:
            status_text.value = f"{run['kind']} — en curso — {run['elapsed']}"
            status_text.color = theme["info"]
        elif run["kind"]:
            if run["result"] == "OK":
                status_text.color = theme["ok"]
            elif run["result"] == "ERROR":
                status_text.color = theme["err"]
            else:
                status_text.color = theme["warn"]
            status_text.value = f"{run['kind']} — {run['result']} — duró {run['elapsed']}"
        else:
            status_text.value = "Esperando un build de GeneXus…"
            status_text.color = theme["muted"]

        live = [event for event in data["events"] if event["alive"]]
        live_survivors = [event for event in data["survivors"] if event["alive"]]

        survivors_note = (
            f"{len(live_survivors)} seguían activos al terminar" if run["kind"] else ""
        )
        detail_parts = [
            f"{len(live)} proceso(s) activo(s) ahora",
            f"{data['open_count']} en el sistema",
        ]
        if survivors_note:
            detail_parts.append(survivors_note)
        if data["last_error"]:
            detail_parts.append(data["last_error"])
        status_detail.value = " · ".join(detail_parts)
        events_empty.visible = not live

        signature = json.dumps(
            [theme["bg"], live, live_survivors[:40], run], sort_keys=True, default=str
        )
        if signature != state["signature"]:
            state["signature"] = signature
            events_table.rows = [
                ft.DataRow(
                    cells=[
                        cell(event["name"], theme["text"]),
                        cell(str(event["pid"]), theme["muted"]),
                        cell(event["start"], theme["muted"]),
                        cell(event["duration"], theme["text"]),
                        cell(event["cpu"], theme["text"]),
                        cell(event["kb"], theme["muted"]),
                        ft.DataCell(tag("activo", theme["ok"])),
                        ft.DataCell(
                            tag("working", theme["info"])
                            if event["busy"]
                            else block("no working", theme["err"])
                        ),
                    ]
                )
                for event in live
            ]
            survivors_table.rows = [
                ft.DataRow(
                    cells=[
                        cell(event["name"], theme["text"]),
                        cell(str(event["pid"]), theme["muted"]),
                        cell(event["cpu"], theme["text"]),
                        cell(event["kb"], theme["muted"]),
                        cell(
                            "previo al build" if event["preexisting"] else "abierto en el build",
                            theme["muted"] if event["preexisting"] else theme["warn"],
                        ),
                        ft.DataCell(accion_celda(event)),
                    ]
                )
                for event in live_survivors
            ]
        log_text.value = "\n".join(data["log_tail"][-4:])
        page.update()

    async def refresh_loop() -> None:
        while True:
            try:
                render(monitor.snapshot())
            except Exception as exc:  # la ventana se cerró: terminamos el bucle
                traceback.print_exc()
                status_detail.value = f"UI detenida: {type(exc).__name__}: {exc}"
                return
            await asyncio.sleep(0.7)

    page.run_task(refresh_loop)


if __name__ == "__main__":
    if sys.version_info < (3, 10):
        raise SystemExit("Se requiere Python 3.10 o superior.")
    ft.run(main)
