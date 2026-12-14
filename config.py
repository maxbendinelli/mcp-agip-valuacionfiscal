"""
Configuración general del servidor MCP de Valuación Fiscal Homogénea (AGIP CABA).
"""
import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

AGIP_VFH_URL = os.getenv(
    "AGIP_VFH_URL",
    "https://lb.agip.gob.ar/impInmobiliario/",
)
AGIP_CONSULTA_ENDPOINT = "/impInmobiliario/json/captcha/Consulta"

AGIP_ABL_URL = os.getenv(
    "AGIP_ABL_URL",
    "https://lb.agip.gob.ar/ConsultaABL/",
)
AGIP_ABL_GET_DATOS_ENDPOINT = "/ConsultaABL/json/captcha/GetDatos"
AGIP_ABL_DEUDA_GRILLA_ENDPOINT = "/ConsultaABL/json/GetDeudaGrilla"
AGIP_ABL_DEUDA_DETALLE_ENDPOINT = "/ConsultaABL/json/GetDeuda"

# Carpeta local por defecto para descarga de boletas, QRs y constancias de deuda en PDF
DESCARGAS_DIR = Path(
    os.getenv("AGIP_DESCARGAS_DIR", str(BASE_DIR / "descargas"))
)

# Unidad de Sustentabilidad Contributiva (USC) vigente en CABA (establecida por ley en 4)
AGIP_USC_DEFAULT = float(os.getenv("AGIP_USC", "4"))

# Año mínimo admitido por el aplicativo oficial de AGIP (consultaDatos.js valida >= 2011)
AGIP_ANIO_MINIMO = 2011

# Ruta de la base SQLite de caché local de valuaciones consultadas
CACHE_DB_PATH = Path(
    os.getenv("AGIP_CACHE_DB_PATH", str(BASE_DIR / "cache_vfh.db"))
)

# Canal preferido de navegador visible para Playwright:
# "auto" intenta Google Chrome ("chrome"), luego Microsoft Edge ("msedge"), y finalmente Chromium de Playwright.
BROWSER_CHANNEL = os.getenv("AGIP_BROWSER_CHANNEL", "auto").strip().lower()

# Tiempo máximo por defecto (en segundos) esperando que el usuario complete el reCAPTCHA en la ventana visible
CAPTCHA_TIMEOUT_SECONDS = int(os.getenv("AGIP_CAPTCHA_TIMEOUT", "180"))

# Directorio opcional de perfil persistente del navegador (mejora la experiencia visual del usuario)
BROWSER_PROFILE_DIR = Path(
    os.getenv("AGIP_BROWSER_PROFILE_DIR", str(BASE_DIR / ".browser_profile"))
)
