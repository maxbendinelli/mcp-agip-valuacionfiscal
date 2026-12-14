"""
Cliente asíncrono para consultar la Valuación Fiscal Homogénea (VFH) en el portal oficial de AGIP CABA
(`https://lb.agip.gob.ar/impInmobiliario/`).

Arquitectura:
1. Valida formato de partida, año fiscal (2011..año actual) y Dígito Verificador ABL oficial (`dv_abl.py`).
2. Consulta primero la caché local SQLite (`cache_db.py`) para responder en 0 ms si el par (partida, año) ya fue consultado.
3. Si no está en caché, abre/reutiliza una ventana VISIBLE del navegador (Chrome / Edge / Chromium vía Playwright async),
   precarga `Partida` y `Año`, y espera a que la persona usuaria complete manualmente el Google reCAPTCHA v2 en la UI visible
   (sin interactuar jamás por código con el widget/iframe del CAPTCHA).
4. Una vez que la persona completa el reCAPTCHA, envía/intercepta la respuesta JSON oficial de
   `/impInmobiliario/json/captcha/Consulta`, calcula `VFH × USC (4)`, guarda en SQLite y retorna los datos estructurados.
"""
import asyncio
import ctypes
from datetime import datetime
import sys
from typing import Any, Dict, List, Optional

from playwright.async_api import BrowserContext, Page, Playwright, Response, async_playwright


def _elevar_ventana_agip_windows(fragmento_titulo: str = "AGIP") -> None:
    """
    En Windows, los procesos hijos lanzados por stdio (MCP) no siempre reciben foco frontal
    por la restricción de `SetForegroundWindow` del sistema operativo, quedando detrás del IDE.
    Este helper restaura y eleva la ventana del navegador de AGIP al frente sin dejarla fija (TOPMOST -> NOTOPMOST).
    """
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        SW_RESTORE = 9
        HWND_TOPMOST = -1
        HWND_NOTOPMOST = -2
        SWP_FLAGS = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _callback(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if fragmento_titulo.lower() in buf.value.lower():
                if user32.IsIconic(hwnd):
                    user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_FLAGS)
                user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_FLAGS)
                user32.SetForegroundWindow(hwnd)
                return False
            return True

        user32.EnumWindows(WNDENUMPROC(_callback), 0)
    except Exception:
        pass

from pathlib import Path
import random
from urllib.parse import quote, urlencode

from abl_parser import (
    procesar_detalle_deuda_abl,
    procesar_grilla_boletas_abl,
    procesar_padron_abl,
)
from cache_db import VFHCacheDB
from config import (
    AGIP_ABL_DEUDA_DETALLE_ENDPOINT,
    AGIP_ABL_DEUDA_GRILLA_ENDPOINT,
    AGIP_ABL_GET_DATOS_ENDPOINT,
    AGIP_ABL_URL,
    AGIP_ANIO_MINIMO,
    AGIP_CONSULTA_ENDPOINT,
    AGIP_USC_DEFAULT,
    AGIP_VFH_URL,
    BROWSER_CHANNEL,
    BROWSER_PROFILE_DIR,
    CAPTCHA_TIMEOUT_SECONDS,
    DESCARGAS_DIR,
)
from dv_abl import (
    PartidaABL,
    enriquecer_valuacion,
    normalizar_partida_abl,
    parsear_monto_agip,
)


def validar_anio_fiscal(anio: int) -> int:
    """Valida que el año fiscal esté dentro del rango admitido por AGIP (2011..año actual)."""
    try:
        anio_int = int(anio)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"El año '{anio}' no es un número entero válido.") from exc

    anio_actual = datetime.now().year
    if anio_int < AGIP_ANIO_MINIMO or anio_int > anio_actual:
        raise ValueError(
            f"El año seleccionado ({anio_int}) debe estar comprendido entre {AGIP_ANIO_MINIMO} y {anio_actual}."
        )
    return anio_int


class AgipVFHClient:
    """Cliente de consulta de Valuación Fiscal Homogénea (AGIP) con navegador visible asistido y caché SQLite."""

    def __init__(
        self,
        cache_db: Optional[VFHCacheDB] = None,
        usc: float = AGIP_USC_DEFAULT,
    ) -> None:
        self.cache = cache_db or VFHCacheDB()
        self.usc = float(usc)
        self._playwright: Optional[Playwright] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._browser_channel_activo: Optional[str] = None
        self._abl_sesion_activa: Optional[Dict[str, Any]] = None
        self._lock = asyncio.Lock()

    async def cerrar_navegador(self) -> Dict[str, Any]:
        """Cierra la ventana visible del navegador y libera los recursos de Playwright."""
        estaba_abierto = self._context is not None or self._playwright is not None
        self._abl_sesion_activa = None
        try:
            if self._context is not None:
                await self._context.close()
        except Exception:
            pass
        finally:
            self._context = None
            self._page = None

        try:
            if self._playwright is not None:
                await self._playwright.stop()
        except Exception:
            pass
        finally:
            self._playwright = None
            self._browser_channel_activo = None

        return {
            "exito": True,
            "navegador_cerrado": estaba_abierto,
            "mensaje": (
                "Ventana del navegador cerrada correctamente."
                if estaba_abierto
                else "No había ninguna ventana del navegador abierta."
            ),
        }

    async def _asegurar_pagina(self) -> Page:
        """Abre o reutiliza una ventana visible del navegador (headless=False)."""
        if self._page is not None and not self._page.is_closed():
            return self._page

        # Si había un contexto roto o cerrado manualmente por el usuario, limpiarlo primero
        if self._context is not None:
            await self.cerrar_navegador()

        self._playwright = await async_playwright().start()
        BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)

        if BROWSER_CHANNEL == "auto":
            canales_candidatos: List[Optional[str]] = ["chrome", "msedge", None]
        elif BROWSER_CHANNEL in ("chromium", "default", ""):
            canales_candidatos = [None]
        else:
            canales_candidatos = [BROWSER_CHANNEL, "chrome", "msedge", None]

        ultimo_error: Optional[Exception] = None
        for canal in canales_candidatos:
            try:
                kwargs: Dict[str, Any] = {
                    "user_data_dir": str(BROWSER_PROFILE_DIR),
                    "headless": False,
                    "viewport": {"width": 1100, "height": 820},
                }
                if canal is not None:
                    kwargs["channel"] = canal

                self._context = await self._playwright.chromium.launch_persistent_context(
                    **kwargs
                )
                self._browser_channel_activo = canal or "chromium"
                break
            except Exception as exc:
                ultimo_error = exc
                continue

        if self._context is None:
            await self.cerrar_navegador()
            raise RuntimeError(
                "No se pudo abrir un navegador visible (Chrome / Edge / Chromium). "
                f"Detalle: {ultimo_error}"
            )

        paginas = self._context.pages
        self._page = paginas[0] if paginas else await self._context.new_page()
        return self._page

    async def _preparar_formulario_consulta(
        self,
        page: Page,
        partida_obj: PartidaABL,
        anio: int,
        etiqueta_progreso: Optional[str] = None,
    ) -> None:
        """
        Navega a `https://lb.agip.gob.ar/impInmobiliario/` si es necesario, activa la vista `#consulta`,
        precarga `#partida` y `#anio` (cerrando el datepicker para no tapar el reCAPTCHA) y muestra un
        aviso visual claro para que la persona usuaria complete manualmente el reCAPTCHA.
        """
        if not page.url.startswith(AGIP_VFH_URL.rstrip("/")):
            await page.goto(AGIP_VFH_URL, wait_until="domcontentloaded", timeout=30000)

        await page.wait_for_function(
            "() => typeof window.jQuery !== 'undefined' && typeof window.views !== 'undefined'",
            timeout=20000,
        )

        progreso_txt = f" [{etiqueta_progreso}]" if etiqueta_progreso else ""
        mensaje_banner = (
            f"MCP AGIP{progreso_txt}: Partida {partida_obj.partida} (DV {partida_obj.dv}) — "
            f"Año {anio} precargados. Por favor, completá manualmente el reCAPTCHA ('No soy un robot') "
            "en esta pantalla para obtener la Valuación Fiscal Homogénea."
        )

        # Activar formulario de consulta, limpiar estado previo y precargar inputs (sin tocar el iframe de reCAPTCHA)
        await page.evaluate(
            """({ partida, anio, mensajeBanner }) => {
                const $ = window.jQuery;

                // Cerrar modal de alerta previo si quedó abierto
                if ($('#modalAlert').hasClass('in')) {
                    $('#modalAlert').modal('hide');
                }
                $('.modal-backdrop').remove();

                // Mostrar vista de formulario de consulta
                if ($('#consulta').hasClass('consultado')) {
                    window.views.volverAConsultar();
                } else if (!$('#consulta').is(':visible')) {
                    window.views.consulta();
                } else if (typeof window.grecaptcha !== 'undefined') {
                    try {
                        if (window.grecaptcha.getResponse && window.grecaptcha.getResponse().length > 0) {
                            window.grecaptcha.reset();
                        }
                    } catch (e) {}
                }

                // Asegurar que el widget de reCAPTCHA se haya renderizado (el HTML de AGIP carga api.js dos veces
                // y con caché tibia puede fallar el primer onload)
                if ($('#recaptcha_widget iframe').length === 0 &&
                    typeof window.grecaptcha !== 'undefined' &&
                    typeof window.grecaptcha.render === 'function' &&
                    typeof window.agipCaptcha !== 'undefined') {
                    try {
                        $('#recaptcha_widget').empty();
                        window.agipCaptcha.init('impInmobiliario/json');
                    } catch (e) {}
                }

                // Evitar doble envío simultáneo del mismo token single-use de reCAPTCHA
                if (window.consultaDatos && !window.consultaDatos.__mcpWrapped) {
                    const originalConsultar = window.consultaDatos.consultar;
                    window.consultaDatos.__mcpEnVuelo = false;
                    window.consultaDatos.consultar = function(ev) {
                        if (window.consultaDatos.__mcpEnVuelo) {
                            if (ev && ev.preventDefault) ev.preventDefault();
                            return false;
                        }
                        window.consultaDatos.__mcpEnVuelo = true;
                        setTimeout(() => { window.consultaDatos.__mcpEnVuelo = false; }, 6000);
                        return originalConsultar.apply(this, arguments);
                    };
                    window.consultaDatos.__mcpWrapped = true;
                } else if (window.consultaDatos) {
                    window.consultaDatos.__mcpEnVuelo = false;
                }
                $('#botonConsultar').unbind('click').click(window.consultaDatos.consultar);

                // Precargar Partida y Año
                $('#partida').prop('disabled', false).val(partida).trigger('input').trigger('change');
                $('#anio').prop('disabled', false).val(String(anio)).trigger('change');

                // Ocultar dropdown del datepicker de Bootstrap para que no tape el widget reCAPTCHA
                try {
                    if ($('#anio').data('datepicker')) {
                        $('#anio').datepicker('hide');
                    }
                } catch (e) {}
                $('.datepicker-dropdown').hide();
                if (document.activeElement && typeof document.activeElement.blur === 'function') {
                    document.activeElement.blur();
                }

                // Mostrar banner informativo propio del asistente arriba del formulario
                let banner = document.getElementById('mcp-agip-helper-banner');
                if (!banner) {
                    banner = document.createElement('div');
                    banner.id = 'mcp-agip-helper-banner';
                    banner.style.cssText = [
                        'background:#e8f4fd',
                        'border:2px solid #0b72b9',
                        'border-radius:6px',
                        'color:#083b66',
                        'padding:12px 16px',
                        'margin:12px auto 16px auto',
                        'max-width:760px',
                        'font-size:15px',
                        'font-weight:600',
                        'box-shadow:0 2px 6px rgba(0,0,0,0.08)'
                    ].join(';');
                    const contenedorConsulta = document.getElementById('consulta');
                    if (contenedorConsulta) {
                        contenedorConsulta.insertBefore(banner, contenedorConsulta.firstChild);
                    }
                }
                banner.textContent = mensajeBanner;
            }""",
            {
                "partida": partida_obj.partida,
                "anio": anio,
                "mensajeBanner": mensaje_banner,
            },
        )

        await page.wait_for_selector("#partida", state="visible", timeout=10000)
        try:
            await page.bring_to_front()
        except Exception:
            pass
        _elevar_ventana_agip_windows("AGIP")

    async def consultar_vfh(
        self,
        partida: str,
        anio: int,
        dv: Optional[str] = None,
        forzar_recarga: bool = False,
        timeout_segundos: int = CAPTCHA_TIMEOUT_SECONDS,
        etiqueta_progreso: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Consulta la Valuación Fiscal Homogénea (VFH) de una partida y año fiscal.
        Retorna desde la caché local SQLite si ya fue consultada (salvo `forzar_recarga=True`).
        """
        partida_obj = normalizar_partida_abl(partida, dv=dv, validar_dv_si_presente=True)
        anio_validado = validar_anio_fiscal(anio)

        if not forzar_recarga:
            en_cache = self.cache.obtener(partida_obj.partida, anio_validado)
            if en_cache is not None:
                return enriquecer_valuacion(
                    partida_obj=partida_obj,
                    anio=anio_validado,
                    vfh=en_cache["vfh"],
                    usc=en_cache.get("usc") or self.usc,
                    origen="cache_local",
                    fecha_consulta=en_cache.get("fecha_consulta"),
                    datos_crudos=en_cache.get("datos_crudos_agip"),
                )

        async with self._lock:
            # Re-chequear caché dentro del lock por si una llamada concurrente acaba de guardarla
            if not forzar_recarga:
                en_cache = self.cache.obtener(partida_obj.partida, anio_validado)
                if en_cache is not None:
                    return enriquecer_valuacion(
                        partida_obj=partida_obj,
                        anio=anio_validado,
                        vfh=en_cache["vfh"],
                        usc=en_cache.get("usc") or self.usc,
                        origen="cache_local",
                        fecha_consulta=en_cache.get("fecha_consulta"),
                        datos_crudos=en_cache.get("datos_crudos_agip"),
                    )

            return await self._consultar_en_navegador_visible(
                partida_obj=partida_obj,
                anio=anio_validado,
                timeout_segundos=timeout_segundos,
                etiqueta_progreso=etiqueta_progreso,
            )

    async def _consultar_en_navegador_visible(
        self,
        partida_obj: PartidaABL,
        anio: int,
        timeout_segundos: int,
        etiqueta_progreso: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Ejecuta el flujo asistido en navegador visible esperando la resolución humana del reCAPTCHA.
        """
        page = await self._asegurar_pagina()
        await self._preparar_formulario_consulta(
            page=page,
            partida_obj=partida_obj,
            anio=anio,
            etiqueta_progreso=etiqueta_progreso,
        )

        cola_respuestas: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()
        estado_peticion = {"en_vuelo": False, "ultimo_token_enviado": ""}

        def _on_request(request: Any) -> None:
            if AGIP_CONSULTA_ENDPOINT in request.url and request.method.upper() == "POST":
                estado_peticion["en_vuelo"] = True

        async def _procesar_response(response: Response) -> None:
            if AGIP_CONSULTA_ENDPOINT not in response.url:
                return
            try:
                texto = await response.text()
                import json

                payload = json.loads(texto)
            except Exception as exc:
                payload = {
                    "_parse_error": str(exc),
                    "_http_status": response.status,
                }
            finally:
                estado_peticion["en_vuelo"] = False
            await cola_respuestas.put(payload)

        def _on_response(response: Response) -> None:
            if AGIP_CONSULTA_ENDPOINT in response.url:
                asyncio.create_task(_procesar_response(response))

        page.on("request", _on_request)
        page.on("response", _on_response)

        timeout_efectivo = max(15, int(timeout_segundos))
        inicio = asyncio.get_running_loop().time()

        try:
            while (asyncio.get_running_loop().time() - inicio) < timeout_efectivo:
                if page.is_closed():
                    return {
                        "exito": False,
                        "partida": partida_obj.partida,
                        "dv": partida_obj.dv,
                        "anio": anio,
                        "error": "La ventana del navegador fue cerrada antes de completar el reCAPTCHA.",
                    }

                # 1) Revisar si ya llegó respuesta del endpoint /impInmobiliario/json/captcha/Consulta
                if not cola_respuestas.empty():
                    payload = await cola_respuestas.get()
                    resultado_procesado = self._interpretar_respuesta_agip(
                        payload=payload,
                        partida_obj=partida_obj,
                        anio=anio,
                    )
                    if resultado_procesado.get("_reintentar_captcha"):
                        # Si el token venció o fue rechazado, resetear el widget en la página para permitir nuevo intento
                        estado_peticion["ultimo_token_enviado"] = ""
                        try:
                            await page.evaluate(
                                """() => {
                                    const $ = window.jQuery;
                                    if (window.consultaDatos) window.consultaDatos.__mcpEnVuelo = false;
                                    if ($('#modalAlert').hasClass('in')) $('#modalAlert').modal('hide');
                                    $('.modal-backdrop').remove();
                                    if (typeof window.grecaptcha !== 'undefined' && window.grecaptcha.reset) {
                                        try { window.grecaptcha.reset(); } catch (e) {}
                                    }
                                }"""
                            )
                        except Exception:
                            pass
                        continue
                    # Esperar brevemente a que el callback jQuery de AGIP termine de actualizar la vista (#datosConsultados o #modalAlert)
                    try:
                        await page.wait_for_function(
                            "() => window.jQuery('#consulta').hasClass('consultado') || "
                            "window.jQuery('#datosConsultados').is(':visible') || "
                            "window.jQuery('#modalAlert').hasClass('in')",
                            timeout=2000,
                        )
                    except Exception:
                        await asyncio.sleep(0.25)
                    return resultado_procesado

                # 2) Verificar si la persona usuaria ya completó manualmente el reCAPTCHA en la UI visible.
                # IMPORTANTE: Nunca interactuamos con el widget ni el iframe del CAPTCHA; únicamente leemos
                # `grecaptcha.getResponse()` para disparar el botón 'Consultar' (#botonConsultar) de AGIP.
                if not estado_peticion["en_vuelo"]:
                    try:
                        token_actual = await page.evaluate(
                            """() => {
                                if (typeof window.grecaptcha !== 'undefined' &&
                                    typeof window.grecaptcha.getResponse === 'function') {
                                    try {
                                        return window.grecaptcha.getResponse() || '';
                                    } catch (e) {
                                        return '';
                                    }
                                }
                                return '';
                            }"""
                        )
                    except Exception:
                        token_actual = ""

                    if (
                        token_actual
                        and token_actual != estado_peticion["ultimo_token_enviado"]
                    ):
                        # Breve margen por si el usuario hace clic manual en 'Consultar' tras el tilde verde instantáneo
                        await asyncio.sleep(0.5)
                        if not estado_peticion["en_vuelo"] and cola_respuestas.empty():
                            estado_peticion["ultimo_token_enviado"] = token_actual
                            await page.evaluate(
                                """({ partida, anio }) => {
                                    const $ = window.jQuery;
                                    if (window.consultaDatos && window.consultaDatos.__mcpEnVuelo) return;
                                    if ($('#partida').val() !== partida) $('#partida').val(partida);
                                    if ($('#anio').val() !== String(anio)) $('#anio').val(String(anio));
                                    $('#botonConsultar').trigger('click');
                                }""",
                                {"partida": partida_obj.partida, "anio": anio},
                            )
                        else:
                            estado_peticion["ultimo_token_enviado"] = token_actual

                await asyncio.sleep(0.35)

            return {
                "exito": False,
                "bloqueado_por_captcha": True,
                "partida": partida_obj.partida,
                "dv": partida_obj.dv,
                "partida_completa": partida_obj.partida_completa,
                "anio": anio,
                "error": (
                    f"Tiempo de espera agotado ({timeout_efectivo}s) aguardando que se complete "
                    "manualmente el Google reCAPTCHA v2 en la ventana visible del navegador."
                ),
            }
        finally:
            try:
                page.remove_listener("request", _on_request)
                page.remove_listener("response", _on_response)
            except Exception:
                pass

    def _interpretar_respuesta_agip(
        self,
        payload: Dict[str, Any],
        partida_obj: PartidaABL,
        anio: int,
    ) -> Dict[str, Any]:
        """
        Interpreta el JSON devuelto por `POST /impInmobiliario/json/captcha/Consulta`
        siguiendo la convención de `ajaxDev.js` y `views.js` de AGIP.
        """
        if "_parse_error" in payload:
            return {
                "exito": False,
                "partida": partida_obj.partida,
                "dv": partida_obj.dv,
                "anio": anio,
                "error": f"Respuesta inválida del servidor AGIP (HTTP {payload.get('_http_status')}): {payload['_parse_error']}",
            }

        status_code = payload.get("statusCode", 0)
        success_flag = payload.get("success", True)

        if (status_code and int(status_code) != 0) or success_flag is False:
            mensaje_error = (
                payload.get("status")
                or payload.get("message")
                or f"AGIP devolvió un error (statusCode={status_code})."
            )
            msg_lower = str(mensaje_error).lower()
            if "captcha" in msg_lower or "verificador" in msg_lower and "digito" not in msg_lower:
                return {"_reintentar_captcha": True, "detalle": mensaje_error}

            return {
                "exito": False,
                "partida": partida_obj.partida,
                "dv": partida_obj.dv,
                "partida_completa": partida_obj.partida_completa,
                "anio": anio,
                "codigo_agip": status_code,
                "error": str(mensaje_error),
                "respuesta_agip": payload,
            }

        result = payload.get("result")
        if not isinstance(result, dict) or "vfh" not in result:
            return {
                "exito": False,
                "partida": partida_obj.partida,
                "dv": partida_obj.dv,
                "anio": anio,
                "error": "La respuesta de AGIP no incluyó el campo 'result.vfh'.",
                "respuesta_agip": payload,
            }

        vfh_monto = parsear_monto_agip(result["vfh"])
        ts = self.cache.guardar(
            partida=partida_obj.partida,
            dv=partida_obj.dv,
            anio=anio,
            vfh=vfh_monto,
            usc=self.usc,
            datos_crudos=result,
        )

        return enriquecer_valuacion(
            partida_obj=partida_obj,
            anio=anio,
            vfh=vfh_monto,
            usc=self.usc,
            origen="agip_online",
            fecha_consulta=ts,
            datos_crudos=result,
        )

    async def consultar_rango_anios(
        self,
        partida: str,
        anio_desde: int,
        anio_hasta: int,
        dv: Optional[str] = None,
        forzar_recarga: bool = False,
        timeout_segundos: int = CAPTCHA_TIMEOUT_SECONDS,
    ) -> Dict[str, Any]:
        """
        Consulta la VFH de una partida para todos los años comprendidos entre `anio_desde` y `anio_hasta`
        (ambos inclusive), reutilizando la caché local y una única ventana visible del navegador.
        """
        partida_obj = normalizar_partida_abl(partida, dv=dv, validar_dv_si_presente=True)
        desde = validar_anio_fiscal(anio_desde)
        hasta = validar_anio_fiscal(anio_hasta)
        if desde > hasta:
            desde, hasta = hasta, desde

        anios = list(range(desde, hasta + 1))
        resultados: List[Dict[str, Any]] = []
        errores: List[Dict[str, Any]] = []

        for idx, anio_actual in enumerate(anios, start=1):
            etiqueta = f"Año {idx}/{len(anios)}"
            res = await self.consultar_vfh(
                partida=partida_obj.partida,
                dv=partida_obj.dv,
                anio=anio_actual,
                forzar_recarga=forzar_recarga,
                timeout_segundos=timeout_segundos,
                etiqueta_progreso=etiqueta,
            )
            if res.get("exito"):
                resultados.append(res)
            else:
                errores.append(res)
                # Si se agotó el timeout del captcha o el usuario cerró la ventana, cortar el lote
                if res.get("bloqueado_por_captcha") or "ventana del navegador fue cerrada" in str(
                    res.get("error", "")
                ):
                    break

        return {
            "exito": len(errores) == 0,
            "partida": partida_obj.partida,
            "dv": partida_obj.dv,
            "partida_completa": partida_obj.partida_completa,
            "anio_desde": desde,
            "anio_hasta": hasta,
            "total_solicitados": len(anios),
            "total_exitosos": len(resultados),
            "total_errores": len(errores),
            "valuaciones": resultados,
            "errores": errores,
        }

    # =========================================================================
    # CONSULTA DE BOLETAS, SALDOS, DEUDA Y COMPROBANTES ABL (/ConsultaABL/)
    # =========================================================================

    async def _sesion_abl_vigente_en_pagina(self, partida_obj: PartidaABL) -> bool:
        """Verifica si la pestaña abierta ya tiene sesión autenticada en `/ConsultaABL/` para esa partida."""
        if (
            self._page is None
            or self._page.is_closed()
            or self._abl_sesion_activa is None
            or self._abl_sesion_activa.get("partida") != partida_obj.partida
        ):
            return False
        if not self._page.url.startswith(AGIP_ABL_URL.rstrip("/")):
            return False
        try:
            activa = await self._page.evaluate(
                """(partidaCorta) => {
                    if (typeof window.jQuery === 'undefined' || typeof window.consulta === 'undefined') {
                        return false;
                    }
                    const $ = window.jQuery;
                    if (!$('#containerDatos').is(':visible')) return false;
                    const pActiva = (
                        (window.views && window.views.partida) ||
                        (window.index && window.index.padron && window.index.padron.cabecera && window.index.padron.cabecera.partida) ||
                        (window.consulta && window.consulta.partida) ||
                        0
                    );
                    return String(Number(pActiva)) === String(Number(partidaCorta));
                }""",
                partida_obj.partida_corta,
            )
            return bool(activa)
        except Exception:
            return False

    async def _preparar_formulario_abl(
        self,
        page: Page,
        partida_obj: PartidaABL,
    ) -> None:
        """
        Navega a `https://lb.agip.gob.ar/ConsultaABL/`, precarga `#fldPartida` y `#fldPartida2`
        (Reingrese partida), muestra el banner guía y eleva la ventana al frente en Windows.
        """
        self._abl_sesion_activa = None
        await page.goto(AGIP_ABL_URL, wait_until="load", timeout=30000)

        await page.wait_for_function(
            "() => typeof window.jQuery !== 'undefined' && "
            "typeof window.views !== 'undefined' && "
            "typeof window.consulta !== 'undefined'",
            timeout=20000,
        )
        # Dar margen a que $(document).ready (views.asignoEventos) y agipInitCaptcha terminen su inicialización natural
        await asyncio.sleep(1.2)

        mensaje_banner = (
            f"MCP AGIP ABL: Partida {partida_obj.partida} (DV {partida_obj.dv}) precargada. "
            "Por favor, marcá manualmente el reCAPTCHA ('No soy un robot') en esta ventana para consultar "
            "boletas, saldos y deuda de Inmobiliario/ABL."
        )

        await page.evaluate(
            """({ partida, mensajeBanner }) => {
                const $ = window.jQuery;

                // Cerrar modales si hubiera alguno
                $('.modal.in').modal('hide');
                $('.modal-backdrop').remove();

                // Asegurar vista de login visible
                if ($('#containerLogin').hasClass('oculto') || !$('#containerLogin').is(':visible')) {
                    window.views.login();
                }

                // Asegurar render de reCAPTCHA si no cargó aún
                if ($('#recaptcha_widget iframe').length === 0 &&
                    typeof window.grecaptcha !== 'undefined' &&
                    typeof window.grecaptcha.render === 'function' &&
                    typeof window.agipCaptcha !== 'undefined') {
                    try {
                        $('#recaptcha_widget').empty();
                        window.agipCaptcha.init('ConsultaABL/json');
                    } catch (e) {}
                }

                // Protección contra doble envío simultáneo del mismo token single-use de reCAPTCHA
                if (window.consulta && !window.consulta.__mcpWrapped) {
                    const origDatosPadron = window.consulta.datosPadron;
                    window.consulta.__mcpEnVuelo = false;
                    window.consulta.datosPadron = function() {
                        if (window.consulta.__mcpEnVuelo) return false;
                        window.consulta.__mcpEnVuelo = true;
                        setTimeout(() => { window.consulta.__mcpEnVuelo = false; }, 6000);
                        return origDatosPadron.apply(this, arguments);
                    };
                    window.consulta.__mcpWrapped = true;
                } else if (window.consulta) {
                    window.consulta.__mcpEnVuelo = false;
                }
                $('#btnConsultar').unbind('click').click(window.consulta.datosPadron);

                // Ingresar con DV oficial calculado para desbloquear titular y domicilio completo en ConsultaABL
                $('#chkPartida2Dv').prop('disabled', false).prop('checked', true);
                $('#divPartida2').addClass('oculto');
                $('#divDv').removeClass('oculto');
                $('#fldPartida').prop('disabled', false).val(partida).trigger('input').trigger('change');
                $('#fldPartida2').prop('disabled', false).val(partida).trigger('input').trigger('change');
                $('#fldDv').prop('disabled', false).val(dv).trigger('input').trigger('change');

                let banner = document.getElementById('mcp-agip-helper-banner');
                if (!banner) {
                    banner = document.createElement('div');
                    banner.id = 'mcp-agip-helper-banner';
                    banner.style.cssText = [
                        'background:#e8f4fd',
                        'border:2px solid #0b72b9',
                        'border-radius:6px',
                        'color:#083b66',
                        'padding:12px 16px',
                        'margin:12px auto 16px auto',
                        'max-width:760px',
                        'font-size:15px',
                        'font-weight:600',
                        'box-shadow:0 2px 6px rgba(0,0,0,0.08)'
                    ].join(';');
                    const cont = document.getElementById('containerLogin');
                    if (cont) {
                        cont.insertBefore(banner, cont.firstChild);
                    }
                }
                banner.textContent = mensajeBanner;
            }""",
            {"partida": partida_obj.partida, "dv": partida_obj.dv, "mensajeBanner": mensaje_banner},
        )

        await page.wait_for_selector("#fldPartida", state="visible", timeout=10000)
        try:
            await page.bring_to_front()
        except Exception:
            pass
        _elevar_ventana_agip_windows("AGIP")

    async def _asegurar_sesion_abl(
        self,
        partida_obj: PartidaABL,
        timeout_segundos: int,
        forzar_nuevo_login: bool = False,
    ) -> Dict[str, Any]:
        """
        Garantiza una sesión activa en `/ConsultaABL/` para `partida_obj`.
        Si la ventana ya tiene esa partida abierta en `#containerDatos` (y `forzar_nuevo_login=False`),
        la reutiliza sin pedir otro reCAPTCHA.
        """
        if not forzar_nuevo_login and await self._sesion_abl_vigente_en_pagina(partida_obj):
            return self._abl_sesion_activa  # type: ignore[return-value]

        page = await self._asegurar_pagina()
        await self._preparar_formulario_abl(page, partida_obj)

        cola_padron: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()
        estado = {"en_vuelo": False, "ultimo_token": ""}

        def _on_req(request: Any) -> None:
            if AGIP_ABL_GET_DATOS_ENDPOINT in request.url and request.method.upper() == "POST":
                estado["en_vuelo"] = True

        async def _proc_resp(response: Response) -> None:
            if AGIP_ABL_GET_DATOS_ENDPOINT not in response.url:
                return
            try:
                import json

                texto = await response.text()
                payload = json.loads(texto)
            except Exception as exc:
                payload = {"_parse_error": str(exc), "_http_status": response.status}
            finally:
                estado["en_vuelo"] = False
            await cola_padron.put(payload)

        def _on_resp(response: Response) -> None:
            if AGIP_ABL_GET_DATOS_ENDPOINT in response.url:
                asyncio.create_task(_proc_resp(response))

        page.on("request", _on_req)
        page.on("response", _on_resp)

        timeout_efectivo = max(15, int(timeout_segundos))
        inicio = asyncio.get_running_loop().time()

        try:
            while (asyncio.get_running_loop().time() - inicio) < timeout_efectivo:
                if page.is_closed():
                    return {
                        "exito": False,
                        "error": "La ventana del navegador fue cerrada antes de completar el reCAPTCHA en ConsultaABL.",
                    }

                if not cola_padron.empty():
                    payload = await cola_padron.get()
                    if "_parse_error" in payload:
                        return {
                            "exito": False,
                            "error": f"Respuesta inválida de ConsultaABL (HTTP {payload.get('_http_status')}): {payload['_parse_error']}",
                        }

                    status_code = payload.get("statusCode", 0)
                    if status_code == 11:
                        # Código 11 en ConsultaABL = reCAPTCHA inválido o vencido -> resetear y seguir aguardando
                        estado["ultimo_token"] = ""
                        try:
                            await page.evaluate(
                                """() => {
                                    const $ = window.jQuery;
                                    if (window.consulta) window.consulta.__mcpEnVuelo = false;
                                    $('.modal.in').modal('hide');
                                    $('.modal-backdrop').remove();
                                    $('.form-control').prop('disabled', false);
                                    if (typeof window.grecaptcha !== 'undefined' && window.grecaptcha.reset) {
                                        try { window.grecaptcha.reset(); } catch (e) {}
                                    }
                                }"""
                            )
                        except Exception:
                            pass
                        continue

                    if (status_code and int(status_code) != 0) or payload.get("success") is False:
                        msg = (
                            payload.get("status")
                            or payload.get("message")
                            or f"AGIP ConsultaABL devolvió statusCode={status_code}"
                        )
                        return {
                            "exito": False,
                            "codigo_agip": status_code,
                            "error": str(msg),
                            "respuesta_agip": payload,
                        }

                    result_padron = payload.get("result") or {}
                    try:
                        await page.wait_for_function(
                            "() => window.jQuery('#containerDatos').is(':visible')",
                            timeout=5000,
                        )
                    except Exception:
                        await asyncio.sleep(0.4)

                    cab = (
                        result_padron.get("cabecera")
                        if isinstance(result_padron.get("cabecera"), dict)
                        else result_padron
                    )
                    partida_raw = (
                        result_padron.get("partida")
                        or cab.get("partida")
                        or int(partida_obj.partida_corta)
                    )
                    dv_raw = (
                        result_padron.get("dv")
                        if result_padron.get("dv") is not None
                        else (
                            cab.get("dv")
                            if cab.get("dv") is not None
                            else int(partida_obj.dv)
                        )
                    )

                    self._abl_sesion_activa = {
                        "exito": True,
                        "partida": partida_obj.partida,
                        "partida_raw": partida_raw,
                        "dv_raw": dv_raw,
                        "padron_result": result_padron,
                    }
                    return self._abl_sesion_activa

                if not estado["en_vuelo"]:
                    try:
                        token_actual = await page.evaluate(
                            """() => {
                                if (typeof window.grecaptcha !== 'undefined' &&
                                    typeof window.grecaptcha.getResponse === 'function') {
                                    try { return window.grecaptcha.getResponse() || ''; } catch (e) { return ''; }
                                }
                                return '';
                            }"""
                        )
                    except Exception:
                        token_actual = ""

                    if token_actual and token_actual != estado["ultimo_token"]:
                        await asyncio.sleep(0.5)
                        if not estado["en_vuelo"] and cola_padron.empty():
                            estado["ultimo_token"] = token_actual
                            await page.evaluate(
                                """(partida) => {
                                    const $ = window.jQuery;
                                    if (window.consulta && window.consulta.__mcpEnVuelo) return;
                                    if ($('#fldPartida').val() !== partida) $('#fldPartida').val(partida);
                                    if ($('#fldPartida2').val() !== partida) $('#fldPartida2').val(partida);
                                    $('#btnConsultar').trigger('click');
                                }""",
                                partida_obj.partida,
                            )
                        else:
                            estado["ultimo_token"] = token_actual

                await asyncio.sleep(0.35)

            return {
                "exito": False,
                "bloqueado_por_captcha": True,
                "error": (
                    f"Tiempo de espera agotado ({timeout_efectivo}s) aguardando que se complete "
                    "manualmente el Google reCAPTCHA v2 en la ventana de ConsultaABL."
                ),
            }
        finally:
            try:
                page.remove_listener("request", _on_req)
                page.remove_listener("response", _on_resp)
            except Exception:
                pass

    async def _ajax_post_en_pagina_abl(
        self,
        endpoint: str,
        form_data: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Ejecuta un POST x-www-form-urlencoded autenticado dentro de la página activa de ConsultaABL."""
        assert self._page is not None
        return await self._page.evaluate(
            """async ({ endpoint, formData }) => {
                const body = new URLSearchParams();
                for (const [k, v] of Object.entries(formData)) {
                    if (v !== null && v !== undefined) {
                        body.append(k, String(v));
                    }
                }
                const resp = await fetch(endpoint, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
                        'X-Requested-With': 'XMLHttpRequest'
                    },
                    body: body.toString(),
                    credentials: 'same-origin'
                });
                const text = await resp.text();
                try {
                    return JSON.parse(text);
                } catch (e) {
                    return { _parse_error: String(e), _http_status: resp.status, _raw: text.slice(0, 500) };
                }
            }""",
            {"endpoint": endpoint, "formData": form_data},
        )

    async def consultar_abl(
        self,
        partida: str,
        dv: Optional[str] = None,
        anio_desde: Optional[int] = None,
        incluir_detalle_deuda: bool = True,
        usar_cache: bool = False,
        timeout_segundos: int = CAPTCHA_TIMEOUT_SECONDS,
    ) -> Dict[str, Any]:
        """
        Consulta el estado integral de Inmobiliario/ABL de una partida en `https://lb.agip.gob.ar/ConsultaABL/`:
        - Datos de padrón, VFH actual, adhesiones y Código Electrónico de Pago (Link / Banelco).
        - Boletas del mes en curso, boletas a vencer y boletas vencidas (`GetDeudaGrilla`).
        - Desglose de deuda administrativa y judicial, planes de facilidades y estado de titularización (`GetDeuda`).
        """
        partida_obj = normalizar_partida_abl(partida, dv=dv, validar_dv_si_presente=True)

        if usar_cache:
            en_cache = self.cache.obtener_abl(partida_obj.partida)
            if en_cache is not None:
                en_cache["origen"] = "cache_local"
                return en_cache

        anio_actual = datetime.now().year
        filtro_anio = int(anio_desde) if anio_desde is not None else (anio_actual - 5)

        async with self._lock:
            sesion = await self._asegurar_sesion_abl(
                partida_obj=partida_obj,
                timeout_segundos=timeout_segundos,
                forzar_nuevo_login=False,
            )
            if not sesion.get("exito"):
                return {
                    "exito": False,
                    "partida": partida_obj.partida,
                    "dv": partida_obj.dv,
                    "partida_completa": partida_obj.partida_completa,
                    **sesion,
                }

            partida_raw = sesion["partida_raw"]
            dv_raw = sesion["dv_raw"]
            padron_info = procesar_padron_abl(sesion["padron_result"], partida_obj)

            # También sincronizar la VFH vigente en la caché de valuaciones si vino en la cabecera
            if padron_info.get("vfh") is not None:
                anio_vfh = int(padron_info.get("anio_padron") or anio_actual)
                cab_raw = (
                    sesion["padron_result"].get("cabecera")
                    if isinstance(sesion["padron_result"].get("cabecera"), dict)
                    else sesion["padron_result"]
                )
                self.cache.guardar(
                    partida=partida_obj.partida,
                    dv=partida_obj.dv,
                    anio=anio_vfh,
                    vfh=float(padron_info["vfh"]),
                    usc=self.usc,
                    datos_crudos=cab_raw if isinstance(cab_raw, dict) else None,
                )

            # 1) Obtener grilla de boletas (mes en curso, a vencer, vencidas)
            url_grilla = f"{AGIP_ABL_DEUDA_GRILLA_ENDPOINT}?r={random.random()}"
            datos_post_grilla: Dict[str, Any] = {
                "partida": partida_raw,
                "fechaInicio": filtro_anio,
            }
            if dv_raw not in (None, ""):
                datos_post_grilla["dv"] = dv_raw

            resp_grilla = await self._ajax_post_en_pagina_abl(url_grilla, datos_post_grilla)
            posiciones_raw: List[Dict[str, Any]] = []
            if (
                isinstance(resp_grilla, dict)
                and resp_grilla.get("statusCode", 0) == 0
                and isinstance(resp_grilla.get("result"), dict)
            ):
                posiciones_raw = resp_grilla["result"].get("posiciones") or []

            sesion["ultimas_posiciones_grilla"] = posiciones_raw
            boletas_info = procesar_grilla_boletas_abl(posiciones_raw)

            # 2) Obtener árbol completo de deuda administrativa y judicial (GetDeuda)
            deuda_info: Optional[Dict[str, Any]] = None
            if incluir_detalle_deuda:
                resp_deuda = await self._ajax_post_en_pagina_abl(
                    AGIP_ABL_DEUDA_DETALLE_ENDPOINT,
                    {"partida": partida_raw, "dv": dv_raw},
                )
                if isinstance(resp_deuda, dict) and resp_deuda.get("statusCode", 0) == 0:
                    deuda_info = procesar_detalle_deuda_abl(resp_deuda.get("result"))
                else:
                    deuda_info = {
                        "disponible": False,
                        "detalle": resp_deuda.get("status") if isinstance(resp_deuda, dict) else None,
                    }

            deuda_total_act = (
                float(deuda_info["deuda_total_exigible_actualizada"])
                if (deuda_info and deuda_info.get("disponible"))
                else float(boletas_info["resumen_importes"]["vencido_actualizado"])
            )

            resultado_final: Dict[str, Any] = {
                "exito": True,
                "origen": "agip_online",
                "anio_inicio_consultado": filtro_anio,
                "padron": padron_info,
                "boletas": boletas_info,
                "deuda": deuda_info,
            }

            ts = self.cache.guardar_abl(
                partida=partida_obj.partida,
                dv=partida_obj.dv,
                cod_link_banelco=padron_info.get("codigo_pago_link_banelco"),
                deuda_total_actualizada=deuda_total_act,
                cantidad_boletas_pendientes=boletas_info["total_boletas_listadas"],
                resumen=resultado_final,
            )
            resultado_final["fecha_consulta"] = ts
            return resultado_final

    async def descargar_comprobante_abl(
        self,
        partida: str,
        tipo: str = "constancia_deuda",
        anio: Optional[int] = None,
        cuota: Optional[int] = None,
        concepto: Optional[int] = None,
        ruta_destino: Optional[str] = None,
        timeout_segundos: int = CAPTCHA_TIMEOUT_SECONDS,
    ) -> Dict[str, Any]:
        """
        Descarga un PDF oficial de `/ConsultaABL/` reutilizando la sesión activa (o abriendo la ventana
        visible para el reCAPTCHA si aún no hay sesión para esa partida):
        - `tipo="constancia_deuda"`: Constancia / Estado de Deuda ABL (`ESTADO-DEUDA-ABL-*.pdf`).
        - `tipo="qr_pago"`: Comprobante PDF con Código QR de pago para una `anio` y `cuota` (`DownloadQRImage`).
        - `tipo="boleta"`: Boleta de pago PDF seleccionada (`BOLETAS-SELECCIONADAS-*.pdf`).
        """
        tipo_norm = str(tipo or "").strip().lower()
        if tipo_norm not in ("constancia_deuda", "qr_pago", "boleta"):
            raise ValueError(
                f"Tipo de comprobante inválido: '{tipo}'. Use 'constancia_deuda', 'qr_pago' o 'boleta'."
            )
        if tipo_norm in ("qr_pago", "boleta") and (anio is None or cuota is None):
            raise ValueError(
                f"Para descargar '{tipo_norm}' debe especificar `anio` y `cuota` (ej: anio=2026, cuota=4)."
            )

        partida_obj = normalizar_partida_abl(partida, validar_dv_si_presente=True)
        carpeta = Path(ruta_destino) if ruta_destino else DESCARGAS_DIR
        carpeta.mkdir(parents=True, exist_ok=True)

        async with self._lock:
            sesion = await self._asegurar_sesion_abl(
                partida_obj=partida_obj,
                timeout_segundos=timeout_segundos,
                forzar_nuevo_login=False,
            )
            if not sesion.get("exito"):
                return {
                    "exito": False,
                    "partida": partida_obj.partida,
                    "tipo": tipo_norm,
                    **sesion,
                }

            assert self._context is not None
            partida_raw = sesion["partida_raw"]
            dv_raw = sesion["dv_raw"]
            rand_id = random.randint(100000, 999999)
            fecha_hoy_str = datetime.now().strftime("%Y%m%d")

            if tipo_norm == "constancia_deuda":
                params = {
                    "token": "",
                    "sign": "",
                    "partida": "",
                    "boletasSeleccionadas": "",
                    "identificadorPDF": str(partida_raw),
                    "dvPDF": str(dv_raw if dv_raw not in (None, 0, "0", "") else partida_obj.dv),
                    "fechaInicioPDF": "",
                }
                url = (
                    f"https://lb.agip.gob.ar/ConsultaABL/comprobante/"
                    f"ESTADO-DEUDA-ABL-{rand_id}.pdf?{urlencode(params)}"
                )
                resp = await self._context.request.get(url, timeout=30000)
                contenido = await resp.body()
                archivo = carpeta / f"ESTADO_DEUDA_ABL_{partida_obj.partida}_{fecha_hoy_str}.pdf"

            else:
                assert anio is not None and cuota is not None
                anio_int = int(anio)
                cuota_int = int(cuota)

                # Buscar datos de la cuota en la grilla si no la tenemos cargada
                posiciones = sesion.get("ultimas_posiciones_grilla")
                if posiciones is None:
                    r_grilla = await self._ajax_post_en_pagina_abl(
                        f"{AGIP_ABL_DEUDA_GRILLA_ENDPOINT}?r={random.random()}",
                        {
                            "partida": partida_raw,
                            "dv": dv_raw,
                            "fechaInicio": min(anio_int, datetime.now().year - 1),
                        },
                    )
                    posiciones = (
                        r_grilla.get("result", {}).get("posiciones", [])
                        if isinstance(r_grilla, dict)
                        else []
                    )
                    sesion["ultimas_posiciones_grilla"] = posiciones

                pos_match = next(
                    (
                        p
                        for p in (posiciones or [])
                        if int(p.get("anio", -1)) == anio_int
                        and int(p.get("cuota", -1)) == cuota_int
                    ),
                    None,
                )

                if tipo_norm == "qr_pago":
                    import json

                    importe_act = (
                        pos_match.get("importeActualizado", 0)
                        if isinstance(pos_match, dict)
                        else 0
                    )
                    obj_qr = {
                        "impuesto": 7,
                        "identificador": partida_raw,
                        "posiciones": [
                            {
                                "anio": anio_int,
                                "cuota": f"{cuota_int:03d}",
                                "importeActualizado": importe_act,
                            }
                        ],
                    }
                    encoded_qr = quote(json.dumps(obj_qr))
                    url = f"https://lb.agip.gob.ar/ConsultaABL/DownloadQRImage?objConsulta={encoded_qr}"
                    resp = await self._context.request.post(
                        url,
                        headers={"Content-Type": "application/json;charset=UTF-8"},
                        timeout=30000,
                    )
                    contenido = await resp.body()
                    archivo = (
                        carpeta
                        / f"QR_PAGO_ABL_{partida_obj.partida}_{anio_int}_cuota{cuota_int:03d}.pdf"
                    )

                else:  # tipo_norm == "boleta"
                    concepto_efectivo = (
                        int(concepto)
                        if concepto is not None
                        else int(
                            (pos_match or {}).get("concepto") or 5211
                        )
                    )
                    anio_inicio = min(anio_int, datetime.now().year - 1)
                    posicion_str = (
                        f'{{"anio": {anio_int}, "cuota": {cuota_int}, "concepto": {concepto_efectivo}}}'
                    )
                    obj_boleta = (
                        f"{{identificador: {partida_raw}, dv: {dv_raw}, "
                        f"posiciones: [{posicion_str}], fechaInicio : {anio_inicio}}}"
                    )
                    params_bol = {
                        "token": "",
                        "sign": "",
                        "partida": "",
                        "boletasSeleccionadas": obj_boleta,
                        "identificadorPDF": "",
                        "dvPDF": "",
                        "fechaInicioPDF": str(anio_inicio),
                    }
                    url = (
                        f"https://lb.agip.gob.ar/ConsultaABL/boletas/"
                        f"BOLETAS-SELECCIONADAS-{rand_id}.pdf?{urlencode(params_bol)}"
                    )
                    resp = await self._context.request.get(url, timeout=30000)
                    contenido = await resp.body()
                    archivo = (
                        carpeta
                        / f"BOLETA_ABL_{partida_obj.partida}_{anio_int}_cuota{cuota_int:03d}.pdf"
                    )

            if resp.status != 200 or not contenido.startswith(b"%PDF"):
                preview = contenido[:300].decode("utf-8", errors="replace")
                return {
                    "exito": False,
                    "partida": partida_obj.partida,
                    "tipo": tipo_norm,
                    "http_status": resp.status,
                    "error": (
                        f"AGIP no devolvió un archivo PDF válido para '{tipo_norm}' "
                        f"(HTTP {resp.status}). Detalle: {preview}"
                    ),
                }

            archivo.write_bytes(contenido)
            return {
                "exito": True,
                "partida": partida_obj.partida,
                "partida_completa": partida_obj.partida_completa,
                "tipo": tipo_norm,
                "anio": anio,
                "cuota": cuota,
                "archivo_pdf": str(archivo.resolve()),
                "tamano_bytes": len(contenido),
            }

