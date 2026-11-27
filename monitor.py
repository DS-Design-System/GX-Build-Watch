"""
gxbuildwatch.monitor
====================

Motor de observación de builds de GeneXus.

Hace dos cosas en paralelo, cada `poll_ms` milisegundos:

1. Lee lo nuevo que se escribió en el log de build de GeneXus
   (`OutputLogs\\Build.log`) y detecta cuándo arranca y cuándo termina una
   acción: Build All, Rebuild All, Build With This (These) Only, Run/F5.

2. Muestrea los procesos del sistema (psutil) y registra los que se abren,
   los que se cierran, su CPU y de qué KB son (según la línea de comandos).

Con eso el UI puede mostrar, para cada acción: qué procesos se abrieron
mientras corría y cuáles quedaron vivos al terminar.

No usa la API de GeneXus ni toca la KB: solo lee el log y el listado de
procesos del sistema operativo.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import psutil

# ---------------------------------------------------------------------------
# Configuración por defecto
# ---------------------------------------------------------------------------

DEFAULT_CONFIG: dict = {
    # KB que se está observando (solo se usa para etiquetar procesos).
    # Vacía: la elige el usuario con el botón de carpeta.
    "kb_path": "",
    # Log que escribe GeneXus al compilar. Vacío hasta que se elija.
    "log_path": "",
    # Cada cuántos ms se muestrean procesos y se relee el log.
    "poll_ms": 1000,
    # Segundos sin escritura en el log, después de ver el marcador final,
    # para dar por cerrada la acción.
    "quiet_seconds": 12,
    # Si nunca aparece marcador final, se cierra por inactividad.
    "stale_seconds": 900,
    # Nombres de proceso a seguir (regex, case-insensitive).
    # Ojo: "^GeneXus$" es el IDE; el MCP server queda excluido a propósito.
    "patterns": [
        r"^GeneXus$",
        r"^MSBuild$",
        r"^msbuild$",
        r"^gx$",
        r"^dotnet$",
        r"^java$",
        r"^javaw$",
        r"^adb$",
        r"^gradle$",
    ],
    # Tope de eventos guardados en memoria.
    "max_events": 500,
    # CPU (en segundos) que un proceso tiene que consumir entre dos muestreos
    # para considerarlo "working".
    "busy_cpu_seconds": 0.05,
}

# ---------------------------------------------------------------------------
# Detección de acciones en el log
# ---------------------------------------------------------------------------

# Línea de arranque, por ejemplo:
#   2026-11-27 02:35:17,433: INFO  ? ========== Build With These Only started ==========
_START_RE = re.compile(
    r"=+\s*(?P<kind>Build All|Rebuild All|Build With Th[ie]s[eo]? Only|"
    r"Run Home|Rebuild|Build|Run|Execution|Deployment|Publish|Specification)"
    r"\s+started\s*=*",
    re.IGNORECASE,
)

# Acciones que siempre abren una acción nueva (aunque haya otra en curso).
_BUILD_KINDS = re.compile(
    r"^(Build All|Rebuild All|Build With Th[ie]s[eo]? Only)$", re.IGNORECASE
)

# Línea final, por ejemplo:
#   2026-11-27 02:45:11,519: INFO  ? Success: Build With These Only
_END_RE = re.compile(
    r"(?P<result>Success|Failed)\s*:\s*(?P<kind>.+?)\s*$",
    re.IGNORECASE,
)

# Los finales que cierran una acción completa (no una fase interna).
_TERMINAL_KINDS = re.compile(
    r"^(Build All|Rebuild All|Build With Th[ie]s[eo]? Only|Rebuild|Build|"
    r"Run Home|Execution|Run|Deployment|Publish|Specification)$",
    re.IGNORECASE,
)

_ERROR_RE = re.compile(r"\b(error|failed|exception)\b", re.IGNORECASE)

_KB_PATH_RE = re.compile(r'/p:KBPath=(?:"([^"]+)"|(\S+))', re.IGNORECASE)
_KB_FOLDER_RE = re.compile(r"KBs[\\/]([^\\/\"]+)", re.IGNORECASE)


def _now() -> datetime:
    return datetime.now()


def _fmt_hms(value: datetime | None) -> str:
    return value.strftime("%H:%M:%S") if value else ""


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    seconds = max(0.0, float(seconds))
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def kill_process(pid: int, expected_start: float = 0.0) -> str:
    """Termina un proceso verificando antes que sea el mismo que se observó.

    El PID solo no identifica: si el proceso original murió y Windows reusó el
    número, mataríamos otro. Por eso se compara `create_time` contra el que
    registró el monitor. Devuelve un texto listo para mostrar.
    """
    try:
        proc = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return "ya no existía"
    except psutil.AccessDenied:
        return "sin permisos"

    if expected_start:
        try:
            if abs(proc.create_time() - expected_start) > 1.0:
                return "el PID ahora es de otro proceso; no se tocó"
        except psutil.Error:
            pass

    try:
        proc.kill()
        proc.wait(timeout=3)
    except psutil.NoSuchProcess:
        return "ya no existía"
    except psutil.TimeoutExpired:
        return "no terminó en 3 s"
    except psutil.AccessDenied:
        return "sin permisos"
    return "terminado"


def _kb_hint(cmdline: str, kb_path: str) -> str:
    """Devuelve el nombre corto de la KB a la que pertenece el proceso."""
    if not cmdline:
        return ""
    match = _KB_PATH_RE.search(cmdline)
    if match:
        raw = match.group(1) or match.group(2) or ""
        return Path(raw.strip('"')).name
    match = _KB_FOLDER_RE.search(cmdline)
    if match:
        return match.group(1)
    if kb_path and kb_path.lower() in cmdline.lower():
        return Path(kb_path).name
    return ""


# ---------------------------------------------------------------------------
# Modelo
# ---------------------------------------------------------------------------


@dataclass
class ProcEvent:
    """Un proceso observado, desde que apareció hasta que desapareció."""

    pid: int
    name: str
    started: datetime | None          # creation time informado por Windows
    first_seen: datetime              # cuándo lo vio este monitor
    cmdline: str = ""
    kb: str = ""
    preexisting: bool = False         # ya estaba vivo cuando arrancó la acción
    ended: datetime | None = None
    cpu_start: float = 0.0
    cpu_last: float = 0.0
    run_id: int = 0
    busy: bool = False                # consumió CPU entre los dos últimos muestreos

    @property
    def alive(self) -> bool:
        return self.ended is None

    @property
    def duration(self) -> float | None:
        if self.ended is None:
            return (_now() - self.first_seen).total_seconds()
        return (self.ended - self.first_seen).total_seconds()

    @property
    def cpu_used(self) -> float:
        return max(0.0, self.cpu_last - self.cpu_start)


@dataclass
class Run:
    """Una acción de GeneXus (build, rebuild, F5) detectada en el log."""

    id: int
    kind: str
    started: datetime
    ended: datetime | None = None
    result: str = "en curso"
    phases: list[str] = field(default_factory=list)
    baseline_pids: set[int] = field(default_factory=set)
    events: list[ProcEvent] = field(default_factory=list)
    survivors: list[ProcEvent] = field(default_factory=list)
    terminal_seen: datetime | None = None
    last_log_write: datetime | None = None

    @property
    def active(self) -> bool:
        return self.ended is None

    @property
    def elapsed(self) -> float:
        end = self.ended or _now()
        return (end - self.started).total_seconds()


# ---------------------------------------------------------------------------
# Monitor
# ---------------------------------------------------------------------------


class Monitor:
    def __init__(self, config: dict | None = None) -> None:
        self.config = {**DEFAULT_CONFIG, **(config or {})}
        self._patterns = [
            re.compile(p, re.IGNORECASE) for p in self.config["patterns"]
        ]
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

        self.log_path = Path(self.config["log_path"])
        self._log_pos = 0
        self._log_initialized = False

        self.runs: list[Run] = []
        self.current: Run | None = None
        self._run_seq = 0

        self.open_events: dict[int, ProcEvent] = {}
        self.history: list[ProcEvent] = []
        self.log_tail: list[str] = []
        self.last_error: str = ""

    # -- ciclo de vida ------------------------------------------------------

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="gxbuildwatch-monitor", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def reset_log_position(self) -> None:
        """Vuelve a empezar a leer el log desde su final actual."""
        with self._lock:
            self._log_initialized = False

    def _loop(self) -> None:
        poll = max(0.2, float(self.config["poll_ms"]) / 1000.0)
        while not self._stop.is_set():
            try:
                self._poll_log()
                self._poll_procs()
                self._maybe_close_run()
            except Exception as exc:  # nunca cortar el hilo por un error puntual
                self.last_error = f"{type(exc).__name__}: {exc}"
            self._stop.wait(poll)

    # -- log ----------------------------------------------------------------

    def _poll_log(self) -> None:
        if not str(self.log_path).strip() or not self.log_path.is_file():
            return
        size = self.log_path.stat().st_size
        if not self._log_initialized:
            # Arrancamos desde el final: solo interesa lo que pase de ahora.
            self._log_pos = size
            self._log_initialized = True
            return
        if size == self._log_pos:
            return
        if size < self._log_pos:  # log truncado o recreado
            self._log_pos = 0
        with self.log_path.open("rb") as handle:
            handle.seek(self._log_pos)
            chunk = handle.read()
            self._log_pos = handle.tell()
        text = chunk.decode("utf-8", "replace")
        with self._lock:
            for line in text.splitlines():
                self._handle_line(line)
            stamp = _now()
            if self.current:
                self.current.last_log_write = stamp

    def _handle_line(self, line: str) -> None:
        clean = line.strip()
        if not clean:
            return
        self.log_tail.append(clean)
        if len(self.log_tail) > 400:
            del self.log_tail[:-200]

        start = _START_RE.search(clean)
        if start:
            kind = start.group("kind").strip()
            if _BUILD_KINDS.match(kind):
                # Build All / Rebuild All / Build With This(These) Only:
                # siempre es una acción nueva.
                if self.current is not None:
                    prev = self.current.result
                    self._close_run(prev if prev != "en curso" else "sin marcador final")
                self._open_run(kind)
            elif self.current is None:
                self._open_run(kind)
            else:
                self.current.phases.append(kind)
            return

        end = _END_RE.search(clean)
        if end:
            kind = end.group("kind").strip()
            if _TERMINAL_KINDS.match(kind) and self.current is not None:
                self.current.terminal_seen = _now()
                self.current.result = (
                    "OK" if end.group("result").lower() == "success" else "ERROR"
                )
            elif self.current is not None:
                self.current.phases.append(kind)
            return

        if self.current is not None and _ERROR_RE.search(clean):
            self.current.phases.append(clean[-160:])

    def _open_run(self, kind: str) -> None:
        self._run_seq += 1
        with self._lock:
            run = Run(
                id=self._run_seq,
                kind=kind,
                started=_now(),
                baseline_pids=set(self.open_events.keys()),
                last_log_write=_now(),
            )
            for event in self.open_events.values():
                event.preexisting = True
            run.events = list(self.open_events.values())
            self.runs.append(run)
            self.current = run
        self._trim_runs()

    def _trim_runs(self) -> None:
        limit = int(self.config["max_events"])
        if len(self.runs) > 30:
            self.runs = self.runs[-30:]
        for run in self.runs:
            if len(run.events) > limit:
                run.events = run.events[-limit:]
            if len(run.phases) > 200:
                run.phases = run.phases[-200:]

    # -- procesos -----------------------------------------------------------

    def _matches(self, name: str) -> bool:
        return any(p.search(name or "") for p in self._patterns)

    @staticmethod
    def _clean_name(raw: str) -> str:
        """psutil en Windows devuelve 'dotnet.exe'; los patrones usan 'dotnet'."""
        name = (raw or "").strip()
        if name.lower().endswith(".exe"):
            name = name[:-4]
        return name

    def _poll_procs(self) -> None:
        attrs = ["pid", "name", "create_time", "cpu_times", "cmdline"]
        seen: dict[int, psutil.Process] = {}
        for proc in psutil.process_iter(attrs):
            name = self._clean_name(proc.info.get("name") or "")
            if self._matches(name):
                seen[proc.info["pid"]] = proc

        now = _now()
        busy_threshold = float(self.config.get("busy_cpu_seconds", 0.05))
        with self._lock:
            for pid, proc in seen.items():
                event = self.open_events.get(pid)
                if event is None:
                    self._register(pid, proc, now)
                else:
                    current_cpu = self._cpu(proc)
                    if current_cpu is not None:
                        event.busy = (current_cpu - event.cpu_last) >= busy_threshold
                        event.cpu_last = max(event.cpu_last, current_cpu)
            for pid in list(self.open_events.keys()):
                if pid not in seen:
                    event = self.open_events.pop(pid)
                    event.ended = now
                    event.busy = False
                    event.cpu_last = max(event.cpu_last, event.cpu_start)

    @staticmethod
    def _cpu(proc: psutil.Process) -> float | None:
        try:
            times = proc.cpu_times()
            return float(times.user) + float(times.system)
        except (psutil.NoSuchProcess, psutil.AccessDenied, AttributeError):
            return None

    def _register(self, pid: int, proc: psutil.Process, now: datetime) -> None:
        info = proc.info
        try:
            cmdline = " ".join(info.get("cmdline") or [])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            cmdline = ""
        created = None
        if info.get("create_time"):
            try:
                created = datetime.fromtimestamp(info["create_time"])
            except (OverflowError, OSError, ValueError):
                created = None
        cpu = self._cpu(proc) or 0.0
        event = ProcEvent(
            pid=pid,
            name=self._clean_name(info.get("name") or "") or f"pid {pid}",
            started=created,
            first_seen=now,
            cmdline=cmdline,
            kb=_kb_hint(cmdline, self.config["kb_path"]),
            preexisting=bool(self.current and pid in self.current.baseline_pids),
            cpu_start=cpu,
            cpu_last=cpu,
            run_id=self.current.id if self.current else 0,
        )
        self.open_events[pid] = event
        self.history.append(event)
        if self.current is not None:
            self.current.events.append(event)

    # -- cierre de la acción ------------------------------------------------

    def _maybe_close_run(self) -> None:
        with self._lock:
            run = self.current
            if run is None:
                return
            now = _now()
            quiet = float(self.config["quiet_seconds"])
            stale = float(self.config["stale_seconds"])
            reference = run.last_log_write or run.started

            if run.terminal_seen and (now - reference).total_seconds() >= quiet:
                self._close_run("OK" if run.result == "OK" else "ERROR")
                return
            if (now - reference).total_seconds() >= stale:
                self._close_run("SIN MARCADOR FINAL" if run.result == "en curso" else run.result)

    def _close_run(self, result: str) -> None:
        run = self.current
        if run is None:
            return
        run.ended = _now()
        run.result = result
        run.survivors = list(self.open_events.values())
        self.current = None

    # -- lectura para el UI -------------------------------------------------

    def snapshot(self) -> dict:
        with self._lock:
            run = self.current or (self.runs[-1] if self.runs else None)
            events = list(run.events) if run else list(self.open_events.values())
            survivors = list(run.survivors) if run else []
            return {
                "monitor_running": self.running,
                "last_error": self.last_error,
                "run": {
                    "id": run.id if run else 0,
                    "kind": run.kind if run else "",
                    "started": _fmt_hms(run.started) if run else "",
                    "elapsed": _fmt_duration(run.elapsed) if run else "",
                    "active": run.active if run else False,
                    "result": run.result if run else "",
                },
                "events": [self._event_dict(e) for e in events],
                "survivors": [self._event_dict(e) for e in survivors],
                "open_count": len(self.open_events),
                "runs": [
                    {
                        "id": r.id,
                        "kind": r.kind,
                        "started": _fmt_hms(r.started),
                        "elapsed": _fmt_duration(r.elapsed),
                        "result": r.result,
                        "new_procs": len(r.events),
                        "survivors": len(r.survivors),
                    }
                    for r in self.runs
                ],
                "log_tail": self.log_tail[-6:],
            }

    @staticmethod
    def _event_dict(event: ProcEvent) -> dict:
        return {
            "pid": event.pid,
            "name": event.name,
            "start": _fmt_hms(event.started),
            "started_ts": event.started.timestamp() if event.started else 0.0,
            "end": _fmt_hms(event.ended),
            "duration": _fmt_duration(event.duration),
            "cpu": f"{event.cpu_used:.1f}",
            "kb": event.kb,
            "preexisting": event.preexisting,
            "alive": event.alive,
            "busy": event.busy,
            "cmdline": event.cmdline,
        }

    # -- informe ------------------------------------------------------------

    def report_text(self, run_id: int | None = None) -> str:
        with self._lock:
            if not self.runs:
                return "Todavía no se detectó ninguna acción de GeneXus."
            run = self.runs[-1]
            if run_id:
                run = next((r for r in self.runs if r.id == run_id), run)
            lines = [
                "INFORME DE BUILD - GeneXus",
                f"KB            : {self.config['kb_path']}",
                f"Log           : {self.config['log_path']}",
                "",
                f"Acción        : {run.kind}",
                f"Inicio        : {run.started.strftime('%d/%m/%Y %H:%M:%S')}",
                f"Fin           : {run.ended.strftime('%d/%m/%Y %H:%M:%S') if run.ended else 'en curso'}",
                f"Duración      : {_fmt_duration(run.elapsed)}",
                f"Resultado     : {run.result}",
                "",
                "PROCESOS ABIERTOS DURANTE LA ACCIÓN",
                "-" * 96,
                f"{'PROCESO':<28}{'PID':>7}  {'INICIO':>8}  {'FIN':>8}  {'DUR':>7}  {'CPU':>6}  {'KB':<14}{'ORIGEN'}",
            ]
            for event in run.events:
                lines.append(
                    f"{event.name[:27]:<28}{event.pid:>7}  {_fmt_hms(event.started):>8}  "
                    f"{_fmt_hms(event.ended):>8}  {_fmt_duration(event.duration):>7}  "
                    f"{event.cpu_used:>6.1f}  {(event.kb[:13] or '-'):<14}"
                    f"{'previo' if event.preexisting else 'nuevo'}"
                )
            if not run.events:
                lines.append("(sin procesos nuevos)")

            lines += [
                "",
                "QUEDARON ACTIVOS AL TERMINAR",
                "-" * 96,
            ]
            if run.survivors:
                for event in run.survivors:
                    lines.append(
                        f"{event.name[:27]:<28}{event.pid:>7}  {(event.kb[:13] or '-'):<14}"
                        f"{'previo al build' if event.preexisting else 'abierto en el build'}"
                    )
            else:
                lines.append("(ninguno)" if run.ended else "(la acción sigue en curso)")
            return "\n".join(lines)
