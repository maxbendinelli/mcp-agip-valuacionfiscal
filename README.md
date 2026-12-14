# Servidor MCP AGIP — Valuación Fiscal Homogénea (VFH) e Inmobiliario / ABL (CABA)

Servidor **Model Context Protocol (MCP)** en Python para que asistentes de IA (**Antigravity**, **Claude Desktop / Claude Code**, **Cursor**, etc.) puedan consultar en los portales oficiales de **AGIP (Ciudad Autónoma de Buenos Aires)**:

1. **Valuación Fiscal Homogénea (VFH)**: `https://lb.agip.gob.ar/impInmobiliario/`
2. **Inmobiliario / ABL (Boletas, Saldos, Deuda y PDFs/QR)**: `https://lb.agip.gob.ar/ConsultaABL/`
3. **Dígito Verificador (DV) Oficial y Referencias Tributarias Offline**: cálculo/validación exacta de partidas CABA (`dvValidator.getABL`), cálculo de **`VFH × USC (4)`** y **caché local persistente en SQLite**.

---

## 🚀 Todo lo que hace este MCP

### 1. Valuación Fiscal Homogénea (`impInmobiliario`)
- **Consulta por partida y año fiscal** (`2011` hasta el año en curso), **por rango histórico de años** (`anio_desde`..`anio_hasta`) o **por lote** de múltiples partidas/años reutilizando una única ventana del navegador.
- **Extracción completa del padrón oculto en el JSON oficial**: además del monto de VFH que muestra la web de AGIP, captura y normaliza todos los metadatos devueltos por el backend (`/impInmobiliario/json/captcha/Consulta`):
  - **Titular empadronado** (`Apellido, Nombre`)
  - **Partida Matriz** y **Partida Horizontal normalizada con DV** (`XXXXXXX-YY`)
  - **Tipo y subcaracterística constructiva** (ej. `PH - PARTIDA HORIZONTAL > 27 MTS`)
  - **Ubicación física del inmueble** (calle, puerta, piso, depto, CPA) y **Domicilio fiscal**
  - **Fecha de alta**, estado y porcentaje de **Exención**, y adhesión a **Boleta Electrónica** / **Débito Automático**.
- **Cálculo impositivo automático**:
  - **`VFH × USC (4)`**: referencia tributaria con la Unidad de Sustentabilidad Contributiva vigente en CABA (utilizada habitualmente como referencia de base imponible / Bienes Personales).
  - **`5 × VFH`**: piso implícito de valor de mercado (dado que por ley en CABA la VFH no puede superar el 20% del valor real de mercado).

### 2. Consulta Integral de Inmobiliario / ABL (`ConsultaABL`)
Con **un solo tilde de reCAPTCHA** por sesión de partida (ingresando automáticamente con el **DV oficial calculado** para desbloquear titular y calle completa sin ocultamiento), ejecuta en cadena:
- **Padrón y Medios de Pago (`GetDatos`)**: obtiene el **Código de Pago Electrónico Link / Banelco** (ej. `007-000916099-8`) para Home Banking / PagoMisCuentas, la VFH vigente (sincronizándola además en la caché de VFH) y el estado de adhesiones.
- **Estado de Cuenta y Grilla de Boletas (`GetDeudaGrilla`)**: clasifica las posiciones pendientes en **Mes en curso**, **Boletas a vencer**, **Boletas vencidas** y **Cuota Anual / Saldo Anual** (`cuotas 13, 219, 512, 912`), sumando importes nominales y actualizados sin duplicar las cuotas anuales agrupadoras con las mensuales.
- **Árbol de Deuda Exigible (`GetDeuda`)**: procesa la contabilidad oficial de AGIP (`concepto 5211`) desglosando:
  - **Deuda Administrativa** (nominal y actualizada)
  - **Deuda Judicial** (nominal, actualizada y sección / mandatario asignado)
  - **Planes de Facilidades** vigentes
  - **Alerta de CUIT genérico / falta de titularización** de la partida.
- **Descarga de Comprobantes Oficiales en PDF (`descargas/`)**: reutilizando las cookies de la sesión abierta (sin pedir un nuevo CAPTCHA) permite bajar a disco:
  - **`constancia_deuda`**: planilla oficial de Estado de Deuda ABL (`ESTADO-DEUDA-ABL-*.pdf`, cuando la partida registra deuda).
  - **`qr_pago`**: comprobante PDF con **Código QR** listo para escanear y pagar una cuota con billetera virtual (MODO, MercadoPago, apps bancarias).
  - **`boleta`**: boleta de pago en PDF para un año y cuota determinados (`BOLETAS-SELECCIONADAS-*.pdf`).

### 3. Utilidades Offline y Manejo Seguro de reCAPTCHA v2 + Caché SQLite
- **Dígito Verificador ABL Offline (`dv_abl.py`)**: réplica exacta de `dvValidator.getABL` (`/libFe/js/dv.js` de AGIP). Acepta formatos como `916099`, `0916099`, `916.099` o `0916099-08` y detecta errores de tipeo antes de abrir el navegador.
- **Human-in-the-Loop en ventana visible (Playwright)**: los portales de AGIP exigen **Google reCAPTCHA v2**. El MCP jamás intenta saltear ni resolver automáticamente el CAPTCHA: abre una ventana visible de **Google Chrome / Microsoft Edge / Chromium**, la eleva automáticamente al **primer plano en Windows** (encima del IDE), precarga los datos, protege contra doble envío del token *single-use* y captura la respuesta oficial apenas tildás *"No soy un robot"*.
- **Caché SQLite Persistente (`cache_vfh.db`)**: todas las VFH por `(partida, año)` y el último resumen de `ConsultaABL` por `partida` quedan almacenados localmente para responder futuras consultas en **`0 ms`** sin abrir navegador.

---

## 🤖 Instalación rápida con un Agente de IA (Copy & Paste)

Copiá y pegá el siguiente prompt en tu agente (**Antigravity**, **Claude Code**, **Cursor**, **Codex**, etc.) para que instale, valide y registre el servidor MCP automáticamente:

```markdown
Necesito que instales, verifiques y registres el servidor MCP `agip-valuacion-fiscal` ubicado en esta carpeta (o clonándolo primero si te pasé la URL del repositorio). Seguí exactamente estos pasos:

1. **Entorno virtual y dependencias**:
   - Creá un entorno virtual Python 3.11+ en `.venv` dentro del directorio del proyecto (si `uv` está disponible usá `uv venv .venv` y `uv pip install --python .venv/Scripts/python.exe -r requirements.txt` en Windows o `.venv/bin/python` en Linux/macOS; si no, usá `python -m venv .venv` y `pip install -r requirements.txt`).
   - Verificá si Google Chrome o Microsoft Edge están instalados en el sistema (el MCP los usa automáticamente con `AGIP_BROWSER_CHANNEL=auto`). Solo si no hay ningún navegador basado en Chromium instalado, ejecutá `playwright install chromium` con el Python de `.venv`.

2. **Validación con tests**:
   - Ejecutá `pytest -v` usando el ejecutable de `.venv` y verificá que los 12 tests unitarios pasen sin errores.
   - Verificá que `server.py` cargue correctamente las 11 herramientas MCP (`agip_*`).

3. **Registro en mi configuración MCP**:
   - Agregá (sin borrar ni sobrescribir mis otros servidores existentes) la entrada `"agip-valuacion-fiscal"` en mi archivo de configuración MCP activo:
     - En **Antigravity**: `~/.gemini/config/mcp_config.json`
     - En **Claude Desktop**: `%APPDATA%\Claude\claude_desktop_config.json` (Windows) o `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS)
     - En **Cursor**: `~/.cursor/mcp.json`
   - Configurá `"command"` con la ruta absoluta al ejecutable Python dentro de `.venv` (`.../.venv/Scripts/python.exe` en Windows o `.../.venv/bin/python` en Linux/macOS), `"args"` con la ruta absoluta a `server.py`, y `"env": { "PYTHONUNBUFFERED": "1" }`.

4. Confirmame cuando quede instalado y probá la herramienta offline `agip_calcular_dv_partida` con la partida `"0916099"` (debe devolver DV `"08"`).
```

---

## 📦 Instalación Manual

```powershell
# Opción A: con uv (recomendado, más rápido)
uv venv .venv
uv pip install --python .venv\Scripts\python.exe -r requirements.txt

# Opción B: con venv + pip estándar
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

> **Navegador visible**: por defecto (`AGIP_BROWSER_CHANNEL=auto`), Playwright reutiliza **Google Chrome** o **Microsoft Edge** instalado en Windows sin descargar binarios extra. Si preferís usar el Chromium empaquetado por Playwright:
> ```powershell
> .\.venv\Scripts\playwright.exe install chromium
> ```

---

## 🔌 Configuración en Clientes MCP (`mcp_config.json`)

Agregá el bloque de `config_mcp.json` en tu archivo de configuración MCP (por ejemplo `~/.gemini/config/mcp_config.json` en Antigravity o `claude_desktop_config.json` en Claude Desktop):

```json
{
  "mcpServers": {
    "agip-valuacion-fiscal": {
      "command": "C:/Ruta/Al/Proyecto/mcp-agip-valuacionfiscal/.venv/Scripts/python.exe",
      "args": [
        "C:/Ruta/Al/Proyecto/mcp-agip-valuacionfiscal/server.py"
      ],
      "env": {
        "PYTHONUNBUFFERED": "1"
      }
    }
  }
}
```

### Variables de entorno opcionales (`.env`)

Podés copiar `.env.example` a `.env` si querés personalizar algún parámetro:

```ini
# URLs oficiales de AGIP
AGIP_VFH_URL=https://lb.agip.gob.ar/impInmobiliario/
AGIP_ABL_URL=https://lb.agip.gob.ar/ConsultaABL/

# Unidad de Sustentabilidad Contributiva vigente en CABA (fijada por ley en 4)
AGIP_USC=4

# Canal del navegador visible: auto (prueba chrome -> msedge -> chromium), chrome, msedge o chromium
AGIP_BROWSER_CHANNEL=auto

# Tiempo máximo (en segundos) aguardando que el usuario marque el reCAPTCHA en pantalla
AGIP_CAPTCHA_TIMEOUT=180

# Rutas locales opcionales
# AGIP_CACHE_DB_PATH=cache_vfh.db
# AGIP_DESCARGAS_DIR=descargas
```

---

## 🛠️ Herramientas MCP Expuestas (11 Tools)

| Categoría | Herramienta | Requiere navegador / CAPTCHA | Descripción |
|---|---|---|---|
| **DV y USC (Offline)** | `agip_calcular_dv_partida` | No | Calcula el Dígito Verificador oficial de 2 dígitos (`00`..`09`) de una partida de CABA. |
| | `agip_validar_dv_partida` | No | Verifica si un DV coincide con el calculado oficialmente por AGIP (`0916099-08`). |
| | `agip_calcular_referencia_usc` | No | Calcula `VFH × USC (4)` y el piso implícito de valor de mercado (`5 × VFH`) dado un monto de VFH. |
| **Valuación Fiscal (VFH)** | `agip_consultar_vfh` | Solo si no está en caché | Consulta VFH, titular, matriz, ubicación y `VFH × USC` para una partida y año (`2011`..actual). |
| | `agip_consultar_vfh_rango_anios` | Solo años no cacheados | Consulta una serie de años (`anio_desde`..`anio_hasta`) para una partida en la misma ventana. |
| | `agip_consultar_vfh_lote` | Solo ítems no cacheados | Consulta múltiples pares `{"partida": "...", "anio": ...}` reutilizando caché y ventana. |
| | `agip_listar_cache_vfh` | No | Lista y filtra las valuaciones VFH ya guardadas en `cache_vfh.db`. |
| **Inmobiliario / ABL** | `agip_consultar_abl` | 1 reCAPTCHA por sesión | Consulta código Link/Banelco, padrón, boletas (mes en curso, a vencer, vencidas) y deuda administrativa/judicial. |
| | `agip_descargar_comprobante_abl` | Reutiliza sesión abierta | Descarga PDF oficial en `descargas/`: `constancia_deuda`, `qr_pago` o `boleta` (por año y cuota). |
| | `agip_obtener_ultimo_abl_cache` | No | Recupera offline el último estado de cuenta y deuda ABL guardado en SQLite para una partida. |
| **Navegador** | `agip_cerrar_navegador` | No | Cierra prolijamente la ventana visible del navegador abierta por el MCP. |

---

## 📁 Estructura del Proyecto

- `server.py`: Punto de entrada `FastMCP` (`stdio`) con la definición de las 11 herramientas.
- `agip_client.py`: Cliente asíncrono Playwright (ventana visible con foco frontal en Windows, protección anti-doble-envío de reCAPTCHA, sesión reutilizable en `ConsultaABL` y descarga de PDFs/QR).
- `dv_abl.py`: Algoritmo oficial `dvValidator.getABL`, normalización de partidas, parseo monetario y enriquecimiento con `USC` y metadatos catastrales.
- `abl_parser.py`: Clasificador de padrón, código Link/Banelco, grilla de boletas y contabilidad de deuda administrativa/judicial (`concepto 5211`).
- `cache_db.py`: Persistencia local en SQLite (`valuaciones_vfh` y `consultas_abl`).
- `config.py` / `config_mcp.json` / `.env.example` / `requirements.txt`: Configuración y dependencias fijadas.
- `tests/test_agip_mcp.py`: Suite de 12 tests unitarios (`pytest` + `pytest-asyncio`).

---

## 🧪 Ejecución de Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```
