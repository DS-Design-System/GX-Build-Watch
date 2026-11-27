# GX Build Watch

Ventana de escritorio (Python + Flet) que muestra **qué procesos abre GeneXus mientras compila** y **cuáles quedan vivos al terminar**.

No usa la API de GeneXus ni toca la Knowledge Base: lee el log de build que GeneXus escribe solo, y muestrea la lista de procesos del sistema operativo.

---

## Por qué existe este programa

GeneXus 18 compila de una forma que es difícil de mirar desde afuera:

- **La mayor parte del trabajo lo hace el IDE en su propio proceso.** Al generar y especificar, el consumo de CPU está en `GeneXus.exe`, no en un hijo visible.
- **Los procesos hijos aparecen en ráfagas cortas.** Cuando toca compilar, arranca un `MSBuild.exe` o un `dotnet.exe` que vive unos segundos y desaparece.
- **MSBuild recicla nodos.** Con `/nodeReuse:true` quedan procesos `dotnet` escuchando entre builds, con PIDs que cambian de una compilación a otra.
- **Al terminar, no se sabe qué quedó colgado.** Un build puede dejar vivo un nodo, un proceso de ejecución o un servidor de pruebas, y no hay un lugar donde verlo junto.

La pregunta concreta que originó el programa fue: *¿qué está haciendo GeneXus cuando compila, y qué dejó abierto cuando terminó?*

### El síntoma que lo disparó

El caso concreto que llevó a escribirlo:

**El IDE decía `Build success` y el build no se había hecho.**

Los cambios no aparecían en la aplicación, o los binarios seguían viejos, sin un solo error en pantalla ni en el log. Todo en verde, y el resultado no estaba.

El motivo eran procesos `MSBuild` o `dotnet` que habían quedado colgados de una compilación anterior. Seguían vivos, enganchados al build, y la compilación nueva no los reemplazaba. El IDE informaba éxito, pero el paso que tenía que ejecutarse no se ejecutaba: el proceso que debía hacerlo estaba ocupado por el anterior, que nunca terminó.

Las dos salidas conocidas eran caras:

| Salida | Costo |
|---|---|
| `Rebuild All` completo | regenera todo desde cero; minutos de espera para lograr algo que debía tomar segundos |
| Cerrar el IDE | libera los procesos colgados, pero hay que volver a abrir la KB y retomar el trabajo |

Ninguna de las dos atacaba la raíz, porque no había forma de **ver** que un proceso estaba colgado. En el Administrador de tareas un `MSBuild` trabado se ve igual que un nodo reutilizable sano: mismo nombre, mismo aspecto, vivos los dos.

De ahí salen las dos columnas que responden justamente eso:

- **`Working`** — un proceso vivo con 0 de CPU entre dos muestreos no está compilando, aunque el IDE diga que sí.
- **`Seguían activos al terminar`** — un proceso `abierto en el build` que sigue vivo después del `Success` es el candidato a colgado, antes de que arruine la compilación siguiente.

La diferencia entre "el IDE dijo que compiló" y "el proceso efectivamente trabajó" es lo que el programa pone en pantalla.

Las herramientas habituales no la responden:

| Alternativa | Por qué no alcanza |
|---|---|
| Administrador de tareas | Muestra procesos sueltos, sin relación con la acción de GeneXus ni con la KB. |
| Consola de build del IDE | Muestra texto, no procesos ni CPU. Se pierde al cerrar. |
| Log del build | Dice qué objetos se compilaron, no qué procesos se abrieron. |

GX Build Watch cruza las dos fuentes que sí existen —**el log de build** y **la tabla de procesos**— y las presenta como una línea de tiempo por acción.

---

## Qué muestra

Dos tablas, lado a lado:

### Procesos activos ahora

Los procesos vivos en este instante, de los que el programa sigue.

| Columna | Qué es |
|---|---|
| Proceso | Nombre del ejecutable, sin `.exe`. |
| PID | Identificador del proceso. |
| Inicio | Hora de creación informada por Windows. |
| Duración | Tiempo desde que el monitor lo vio por primera vez. |
| CPU s | Segundos de CPU acumulados (`user` + `system`). |
| KB | KB a la que pertenece, deducida de su línea de comandos. |
| Estado | `activo` (la tabla solo lista vivos). |
| Working | `working` si consumió CPU desde el muestreo anterior; `no working` si está quieto. |

### Seguían activos al terminar

La foto de lo que estaba vivo en el instante en que la acción cerró.

| Columna | Qué es |
|---|---|
| Proceso / PID / CPU s / KB | Igual que arriba. |
| Origen | `previo al build` si ya existía cuando arrancó la acción; `abierto en el build` si apareció durante ella. |

Esta tabla es la que sirve para detectar residuos: un proceso `abierto en el build` que sigue vivo después de que GeneXus terminó es, casi siempre, algo que quedó colgado. Los `previo al build` son los permanentes de la instalación (el IDE, su daemon de MSBuild, los nodos reutilizables).

Cada fila `abierto en el build` trae un botón en la última columna para **terminar ese proceso**. No aparece en las filas `previo al build`: esos son los permanentes, y matarlos deja la instalación a medias.

---

## La configuración recomendada de GeneXus, y por qué

El panel derecho de la ventana repite estas indicaciones. Acá está el motivo de cada una.

### Rutas

| Qué | Dónde |
|---|---|
| KB | La carpeta de la Knowledge Base. Se usa para etiquetar cada proceso con su KB. |
| Log de build | `<carpeta de la KB>\OutputLogs\Build.log` |

El log **vive dentro de la KB**: no hay que buscarlo en otro lado. Con `MGJoyas` es `C:\PROYECTOS\KBs\MGJoyas\OutputLogs\Build.log`.

Por qué importa cada una:

- **El log** es la única fuente de los marcadores de inicio y fin. Si la ruta no existe, la ventana no detecta ninguna acción: se queda en "Esperando un build de GeneXus…".
- **La KB** no interviene en la detección, pero sin ella la columna `KB` queda vacía en los procesos cuya línea de comandos no menciona la ruta.

### En GeneXus: Tools → Options → Build

| Propiedad | Valor | Por qué |
|---|---|---|
| **Close Generator** | `True` | Si el generador queda abierto entre builds, el proceso nunca muere y la tabla "Seguían activos al terminar" siempre tiene filas. Cerrándolo, cada build tiene un ciclo de vida visible: aparece, trabaja y termina. |
| **Close Specifier** | `True` | Mismo motivo con el especificador. Sin esto, los procesos de especificación sobreviven a la acción y se mezclan con los del build siguiente. |
| **Build With This Only** | `Force Generation` | Con generación forzada, un "Build With This Only" genera de verdad y escribe los marcadores en el log. Sin forzar, GeneXus puede saltear la generación y la acción no aparece: la ventana no ve nada. |
| **Concurrent Generation** | `False` | Con generación concurrente se ejecutan varios MSBuild a la vez. Los procesos se solapan, la CPU se reparte entre varios y deja de poder atribuirse a una acción concreta. En serie, cada proceso tiene dueño. |

**Nota:** estos valores no son un requisito de GeneXus. Son la decisión del equipo para que la observación sea **reproducible**: una acción a la vez, con procesos que nacen y mueren dentro de ella. Con otra configuración el programa sigue funcionando, pero las tablas mezclan procesos de builds distintos y dejan de ser concluyentes.

---

## Requisitos

- Windows (el icono de ventana y la medición de procesos usan API de Win32).
- Python 3.10 o superior. Probado con 3.14.6.
- `flet==1.1.2` y `psutil==7.2.2`, declarados en `requirements.txt`.

**Las dependencias se instalan solas.** Al arrancar, `bootstrap.py` lee `requirements.txt`, compara lo declarado contra lo instalado y, si falta un paquete o la versión no coincide, ejecuta:

```
python -m pip install --upgrade -r requirements.txt
```

usando el mismo intérprete que corre el programa. Después de instalar vuelve a verificar; si algo quedó sin cumplir, corta con un mensaje claro en vez de fallar con un `ImportError`.

Eso hace que la carpeta sea portable: se copia a otra PC con Python instalado, se ejecuta `run.cmd`, y la primera corrida resuelve todo. No hace falta `pip install` manual salvo que pip no tenga salida a internet.

El chequeo corre **antes** de importar `flet` y `psutil` —que son justamente lo que puede faltar— y no agrega tiempo perceptible cuando ya está todo en orden.

---

## Puesta en marcha

```
run.cmd
```

o

```
python main.py
```

La ventana arranca **detenida** y con los dos campos de ruta **vacíos**: el programa no trae ninguna KB ni ningún log predefinido.

1. **Elegí la KB**: botón de carpeta al lado del campo `KB` → selector de carpetas.
2. **Elegí el log**: botón de carpeta al lado de `Log de build` → selector de archivos, filtrado a `.log` y `.txt`. Apuntá a `OutputLogs\Build.log`.
3. **Aplicar rutas**: guarda ambas rutas en `config.json`.
4. **Iniciar**: el botón pasa a `Detener` y el monitor empieza a leer.
5. En GeneXus, ejecutá `Build`, `Rebuild All`, `Build with this only` o `F5`.
6. Mirá las dos tablas.

Las rutas quedan guardadas al aplicar: la próxima vez aparecen cargadas, pero el monitor sigue arrancando detenido. Si elegís una ruta y cerrás sin aplicarla, se pierde.

---

## Cómo detecta el inicio y el fin de una acción

Lee `Build.log` **desde el final**, así que no reprocesa builds viejos.

**Inicio** — una línea con el marcador:

```
2026-11-27 02:35:17,433: INFO  ? ========== Build All started ==========
```

Reconoce: `Build All`, `Rebuild All`, `Build With This Only` (el log lo escribe también como `Build With These Only`), `Run`, `Execution`, `Deployment`, `Publish`, `Specification`, `Rebuild`, `Build`.

**Fin** — una línea con el resultado:

```
2026-11-27 02:45:11,519: INFO  ? Success: Build All
```

`Success` → OK, `Failed` → ERROR.

Como el marcador final puede llegar antes que las últimas escrituras, la acción no se cierra en ese instante: se espera `quiet_seconds` (12 s por defecto) sin escrituras en el log. Si nunca aparece marcador final, cierra por inactividad a los `stale_seconds` (900 s por defecto).

---

## Botones

| Botón | Qué hace |
|---|---|
| **Iniciar / Detener** | Un solo botón. Arranca o para el monitor; cambia de texto, icono y color según el estado. |
| **Aplicar rutas** | Guarda la KB y el log en `config.json`. Si el monitor estaba corriendo lo reanuda; si estaba detenido, lo deja detenido. |
| **Limpiar** | Borra historial, acciones y procesos en memoria. |
| **Icono de disquete** (encabezado) | Guarda el informe en `reports\` y lo abre. |
| **Icono de paleta** (encabezado) | Elige el color de fondo entre 8 opciones. |
| **Icono de información** (encabezado) | Ficha del programa: nombre, versión, desarrollador y qué hace. |
| **Botón de cada fila** (tabla de residuos) | Termina ese proceso. Solo aparece en filas `abierto en el build`. |

### Paleta y contraste

Ocho fondos: Blanco, Gris claro, Crema, Celeste, Grafito, Azul noche, Nord y Verde profundo.

Al cambiar el fondo no se elige el color de la letra a mano: se calcula la luminancia del fondo y se usa negro (`#111827`) o blanco, el que dé mayor contraste. Los acentos (`ok`, `err`, `info`, `warn`) también cambian de variante: tonos oscuros sobre fondos claros y claros sobre fondos oscuros. Las relaciones medidas van de 12.5:1 a 17.9:1 en el texto principal.

La elección se guarda en `bg_color` y se aplica al arrancar.

---

## El informe

El botón de disquete escribe un `.txt` en `reports\`:

```
informe_20261127_131041.txt
```

Incluye la acción detectada, inicio, fin, duración, resultado, la tabla completa de procesos abiertos durante la acción y la lista de los que quedaron activos, con su origen. Se abre solo después de generarlo.

---

## Configuración (`config.json`)

| Clave | Qué es | Por defecto |
|---|---|---|
| `kb_path` | Carpeta de la KB observada. | vacío |
| `log_path` | Archivo de log que escribe GeneXus. | vacío |
| `poll_ms` | Cada cuántos ms muestrea procesos y relee el log. | `1000` |
| `quiet_seconds` | Segundos sin escrituras tras el marcador final para cerrar la acción. | `12` |
| `stale_seconds` | Cierre por inactividad si nunca llega el marcador final. | `900` |
| `patterns` | Regex de nombres de proceso a seguir. | ver abajo |
| `max_events` | Tope de eventos guardados por acción. | `500` |
| `busy_cpu_seconds` | CPU (en segundos) que debe consumir un proceso entre dos muestreos para considerarse `working`. | `0.05` |
| `bg_color` | Color de fondo elegido en la paleta. | `#ffffff` |

Patrones por defecto:

```
^GeneXus$  ^MSBuild$  ^msbuild$  ^gx$  ^dotnet$  ^java$  ^javaw$  ^adb$  ^gradle$
```

`GeneXus.PIA.McpServer` queda excluido a propósito: es el servidor del MCP, no participa de la compilación.

Si agregás `^GxWebStartup$`, también se sigue la aplicación web que lanza F5.

---

## Límites conocidos

- **Sigue nombres, no causalidad.** Un proceso entra en la tabla porque su nombre coincide con un patrón y está vivo, no porque GeneXus lo haya lanzado. La columna `Origen` ayuda, pero un proceso colgado de un build anterior figura como `previo al build`.
- **La foto de "Seguían activos" es del momento de cierre.** Si después uno de esos procesos muere, sale de la tabla pero sigue en `run.survivors` y en el informe.
- **No ve lo que no coincide con los patrones.** La app lanzada con F5 se llama `GxWebStartup` y no está en la lista por defecto.
- **No lanza builds ni toca la KB ni el log.** La única escritura sobre el sistema es el botón de terminar proceso de la tabla de residuos: solo se ofrece en filas `abierto en el build`, pide confirmación, y antes de matar compara el `create_time` con el que registró el monitor, para no alcanzar a un proceso distinto si Windows reutilizó el PID.
- **Windows.** El icono de la ventana se estampa por Win32 porque Flet 1.1.2 no aplica `page.window.icon` al marco.

---

## Referencias

Búsqueda hecha sobre este problema antes de escribir el programa. **No existe un reporte público del síntoma exacto** —"GeneXus informa Build success y en realidad no compiló"— pero sí están documentadas las piezas que lo explican, y las soluciones que se proponen en otros entornos coinciden con lo que terminamos configurando.

### Por qué el IDE puede reportar éxito sin haber compilado

**GeneXus — Build All/Rebuild All** ([page 5691](https://docs.genexus.com/en/wiki?5691,Build+All/Rebuild+All))

La tabla de pasos del build dice, para Specify, Generate y Compile:

> *This step does not stop on errors*

Los pasos posteriores al guardado y la reorganización **no abortan ante error**. Un fallo de compilación queda registrado pero el proceso continúa, y el IDE puede terminar informando éxito.

La misma página confirma el efecto del workaround: `Build All` *"specify only objects that have changed"*, `Rebuild All` *"force the specification of all objects"*.

### Por qué hay procesos MSBuild y dotnet de por medio

**GeneXus — Compile using MSBuild instead of CSC** ([page 42661](https://docs.genexus.com/en/wiki?42661,Compile+using+MSBuild+instead+of+CSC))

> *Enhanced build & compile performance thanks to parallel compilation.*
> *MSBuild options property: contains the flags that are passed as parameters to msbuild.exe.*
> *`-m` => To compile in parallel using all the processors available.*

El generador .NET *"already uses this mechanism as the only one suitable"*. De ahí salen los `MSBuild.exe` y `dotnet.exe` que el programa sigue.

### El reporte más cercano, específico de GeneXus

**[Concurrent Access Issue during .NET Build in KB with GeneXus 18 Upgrade 5](https://stackoverflow.com/questions/77091121/)** (Stack Overflow)

KB .NET chica, con GAM, y en `build all` de forma intermitente:

> `error MSB4018: System.IO.IOException: The process cannot access the file '...\web\bin\Microsoft.Identity.Client.dll' because it is being used by another process`
> *Repeating the 'build all' operation sometimes resolves the error temporarily. It feels like there's some concurrency issue with multiple dotnet tasks being run by Genexus.*

**Respuesta aceptada:**

> *You could try changing parallel compilation to serial using parameter `/m:1`*

### La raíz en MSBuild: nodos que sobreviven al build

| Fuente | Qué reporta |
|---|---|
| [SO 13510465 — "The mystery of stuck inactive msbuild.exe processes, locked DLLs"](https://stackoverflow.com/questions/13510465/) | Los nodos de `-m` quedan vivos tras el build y se reutilizan; causan DLLs bloqueadas. **Fix: `set MSBUILDDISABLENODEREUSE=1` o `/m:4 /nr:false`** |
| [SO 79254571 — "Multiple MSBuild leftover processes"](https://stackoverflow.com/questions/79254571/) | Procesos sobrantes; propone `taskkill /F /im msbuild.exe` o desactivar node reuse |
| [Disabling MSBuild Node Reuse to Avoid File Locking Issues](https://awakecoding.com/posts/disabling-msbuild-node-reuse-to-avoid-file-locking-issues/) | Procesos .NET que bloquean los binarios; `MSBUILDDISABLENODEREUSE` corrige fallos esporádicos |
| [Developer Community — "Build Fail: MSBuild spawns dozens of new processes"](https://developercommunity.visualstudio.com/t/Build-Fail-MSBuild-spawns-dozens-of-new-processes/856701) | "Build failed" sin información, con decenas de procesos MSBuild vivos |
| [dotnet/msbuild#2269](https://github.com/dotnet/msbuild/issues/2269) | El build termina en segundos pero el proceso tarda diez minutos en salir |
| [dotnet/sdk#40930](https://github.com/dotnet/sdk/issues/40930) | Aun con `--nodereuse:false` queda un `dotnet.exe` vivo |

### Qué está documentado y qué es inferencia

| Afirmación | Estado |
|---|---|
| Los pasos de Specify/Generate/Compile no abortan ante error | **Documentado** (page 5691) |
| El generador .NET compila con MSBuild en paralelo por defecto | **Documentado** (page 42661) |
| Un archivo bloqueado por otro proceso hace fallar el build en una KB GeneXus 18 | **Documentado** (SO 77091121) |
| Desactivar la reutilización de nodos evita bloqueos y procesos sobrantes en MSBuild | **Documentado** (SO 13510465 y otros) |
| Que `Concurrent Generation = False` equivalga a `-m:1` | **Inferencia** — no hay documentación pública que lo mapee |
| Que `Close Generator` / `Close Specifier` correspondan a `/nr:false` | **Inferencia** — no hay documentación pública de esas propiedades |
| Que esta configuración elimine el síntoma "success sin compilar" | **Inferencia** — es la hipótesis de trabajo, y es lo que el programa permite verificar |

Un dato accionable que salió de la búsqueda: si `Concurrent Generation = False` no alcanzara, la doc indica que los flags de MSBuild se pueden fijar a mano en la propiedad **MSBuild options**, agregando `/nr:false` explícito.

---

## Estructura del proyecto

```
gxbuildwatch\
├── main.py              # ventana, temas, paleta, informe
├── monitor.py           # motor: lee el log y muestrea procesos
├── bootstrap.py         # instala/actualiza las dependencias al arrancar
├── config.json          # rutas, patrones, umbrales (se guarda solo)
├── requirements.txt     # flet, psutil
├── run.cmd              # lanzador
├── reports\             # informes .txt generados
├── gxbuildwatch.png     # icono del programa y del encabezado
├── gxbuildwatch.ico     # mismo icono, para el marco de la ventana
├── LICENSE              # MIT
├── .gitignore
└── README.md
```

Separación de responsabilidades: `monitor.py` no sabe nada de la interfaz (expone `snapshot()` y `report_text()`), y `main.py` no sabe nada de procesos ni de logs (consume ese snapshot cada 0,7 s).

---

## Licencia

MIT. Ver [LICENSE](LICENSE) — Copyright (c) 2026 Claudio Silveira.
