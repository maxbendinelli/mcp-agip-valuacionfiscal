"""
Servidor MCP para consultar Valuaciones Fiscales Homogéneas (VFH) de CABA
a través del portal oficial de AGIP (https://lb.agip.gob.ar/impInmobiliario/).
"""
from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import FastMCP

from agip_client import AgipVFHClient
from config import AGIP_USC_DEFAULT, CAPTCHA_TIMEOUT_SECONDS
from dv_abl import (
    calcular_dv_abl,
    formatear_moneda_ars,
    limpiar_separadores_partida,
    normalizar_partida_abl,
)

mcp = FastMCP(
    "agip-valuacion-fiscal",
    instructions=(
        "Servidor MCP para consultar en AGIP CABA: "
        "1) Valuación Fiscal Homogénea (VFH - https://lb.agip.gob.ar/impInmobiliario/), "
        "2) Boletas, saldos, deuda administrativa/judicial, código Link/Banelco y comprobantes PDF/QR de "
        "Inmobiliario/ABL (https://lb.agip.gob.ar/ConsultaABL/), y "
        "3) Cálculo/validación offline del Dígito Verificador (DV) y referencia VFH × USC (4)."
    ),
)

client = AgipVFHClient()


@mcp.tool()
def agip_calcular_dv_partida(partida: str) -> Dict[str, Any]:
    """
    Calcula offline (sin conexión ni CAPTCHA) el Dígito Verificador (DV) oficial de 2 dígitos
    de una partida inmobiliaria / ABL de CABA usando el algoritmo oficial `dv.getABL` de AGIP.

    Args:
        partida: Número de partida de 1 a 7 dígitos (ej: '916099', '0916099' o '916.099').
    """
    try:
        base_sin_ceros, _ = limpiar_separadores_partida(partida)
        obj = normalizar_partida_abl(base_sin_ceros, validar_dv_si_presente=False)
        return {
            "exito": True,
            "partida": obj.partida,
            "partida_corta": obj.partida_corta,
            "dv": obj.dv,
            "partida_completa": obj.partida_completa,
        }
    except Exception as exc:
        return {"exito": False, "error": str(exc)}


@mcp.tool()
def agip_validar_dv_partida(
    partida: str,
    dv: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Verifica offline si un Dígito Verificador (DV) es válido para una partida inmobiliaria / ABL de CABA.

    Args:
        partida: Número de partida (ej: '0916099' o con DV incluido '0916099-08').
        dv: Dígito verificador a validar (ej: '08' o '8'). Opcional si ya viene separado por guion en `partida`.
    """
    try:
        base_sin_ceros, dv_en_partida = limpiar_separadores_partida(partida)
        dv_a_validar = dv if (dv is not None and str(dv).strip() != "") else dv_en_partida
        if dv_a_validar is None:
            return {
                "exito": False,
                "error": "Debe indicar el dígito verificador en el parámetro `dv` o en `partida` (ej: '0916099-08').",
            }

        dv_str = str(dv_a_validar).strip()
        if not dv_str.isdigit() or len(dv_str) > 2:
            return {
                "exito": False,
                "error": f"El dígito verificador '{dv_a_validar}' debe ser numérico de 1 o 2 dígitos.",
            }

        partida_7 = base_sin_ceros.zfill(7)
        dv_oficial = calcular_dv_abl(partida_7)
        dv_ingresado_norm = f"{int(dv_str):02d}"
        es_valido = int(dv_str) == int(dv_oficial)

        return {
            "exito": True,
            "es_valido": es_valido,
            "partida": partida_7,
            "dv_ingresado": dv_ingresado_norm,
            "dv_oficial": dv_oficial,
            "partida_completa_oficial": f"{partida_7}-{dv_oficial}",
            "mensaje": (
                f"El DV '{dv_ingresado_norm}' es válido para la partida {partida_7}."
                if es_valido
                else f"El DV '{dv_ingresado_norm}' es INCORRECTO para la partida {partida_7} (el DV oficial es '{dv_oficial}')."
            ),
        }
    except Exception as exc:
        return {"exito": False, "error": str(exc)}


@mcp.tool()
def agip_calcular_referencia_usc(
    vfh: float,
    usc: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Calcula offline la referencia tributaria `VFH × USC` (Unidad de Sustentabilidad Contributiva = 4 en CABA)
    y el valor de mercado mínimo implícito (`VFH × 5`, dado el tope legal del 20%) a partir de un monto de VFH.

    Args:
        vfh: Monto numérico de la Valuación Fiscal Homogénea en pesos.
        usc: Unidad de Sustentabilidad Contributiva opcional (por defecto 4, fijada por ley en CABA).
    """
    try:
        vfh_num = round(float(vfh), 2)
        if vfh_num < 0:
            raise ValueError("La VFH no puede ser negativa.")
        usc_num = float(usc) if usc is not None else AGIP_USC_DEFAULT
        vfh_usc = round(vfh_num * usc_num, 2)
        vm_implicito = round(vfh_num * 5.0, 2)
        return {
            "exito": True,
            "vfh": vfh_num,
            "vfh_formateada": formatear_moneda_ars(vfh_num),
            "usc": int(usc_num) if usc_num.is_integer() else usc_num,
            "valuacion_fiscal_usc": vfh_usc,
            "valuacion_fiscal_usc_formateada": formatear_moneda_ars(vfh_usc),
            "referencia_valor_mercado_5x_vfh": vm_implicito,
            "referencia_valor_mercado_5x_vfh_formateada": formatear_moneda_ars(vm_implicito),
        }
    except Exception as exc:
        return {"exito": False, "error": str(exc)}


@mcp.tool()
async def agip_consultar_vfh(
    partida: str,
    anio: int,
    dv: Optional[str] = None,
    forzar_recarga: bool = False,
    timeout_segundos: int = CAPTCHA_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """
    Consulta la Valuación Fiscal Homogénea (VFH) oficial de un inmueble de CABA en AGIP
    (`https://lb.agip.gob.ar/impInmobiliario/`) para una partida y año fiscal determinado.

    - Si ya fue consultada previamente, responde al instante desde la caché local SQLite.
    - Si no está en caché (o `forzar_recarga=True`), abre/reutiliza una ventana visible del navegador
      con la Partida y el Año precargados para que el usuario complete manualmente el Google reCAPTCHA v2,
      captura el resultado oficial de AGIP, calcula `VFH × USC (4)` y lo guarda en caché.

    Args:
        partida: Número de partida inmobiliaria de CABA (1 a 7 dígitos, ej: '0916099' o '0916099-08').
        anio: Año fiscal a consultar (desde 2011 hasta el año en curso).
        dv: Dígito verificador opcional para validar contra el calculado oficialmente por AGIP.
        forzar_recarga: Si es True, ignora la caché local y vuelve a consultar en AGIP.
        timeout_segundos: Segundos máximos esperando que el usuario complete el reCAPTCHA en pantalla (por defecto 180).
    """
    try:
        return await client.consultar_vfh(
            partida=partida,
            anio=anio,
            dv=dv,
            forzar_recarga=forzar_recarga,
            timeout_segundos=timeout_segundos,
        )
    except Exception as exc:
        return {
            "exito": False,
            "partida_ingresada": partida,
            "anio": anio,
            "error": str(exc),
        }


@mcp.tool()
async def agip_consultar_vfh_rango_anios(
    partida: str,
    anio_desde: int,
    anio_hasta: int,
    dv: Optional[str] = None,
    forzar_recarga: bool = False,
    timeout_segundos: int = CAPTCHA_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """
    Consulta la serie de Valuaciones Fiscales Homogéneas (VFH) de una misma partida de CABA
    para un rango de años fiscales (`anio_desde` a `anio_hasta` inclusive), reutilizando la caché SQLite
    y una única ventana visible del navegador para los años pendientes.

    Args:
        partida: Número de partida inmobiliaria de CABA (1 a 7 dígitos, ej: '0916099').
        anio_desde: Año inicial del rango (>= 2011).
        anio_hasta: Año final del rango (<= año actual).
        dv: Dígito verificador opcional.
        forzar_recarga: Si es True, vuelve a consultar todos los años en AGIP ignorando la caché.
        timeout_segundos: Tiempo máximo por año esperando el reCAPTCHA manual (por defecto 180).
    """
    try:
        return await client.consultar_rango_anios(
            partida=partida,
            anio_desde=anio_desde,
            anio_hasta=anio_hasta,
            dv=dv,
            forzar_recarga=forzar_recarga,
            timeout_segundos=timeout_segundos,
        )
    except Exception as exc:
        return {
            "exito": False,
            "partida_ingresada": partida,
            "anio_desde": anio_desde,
            "anio_hasta": anio_hasta,
            "error": str(exc),
        }


@mcp.tool()
async def agip_consultar_vfh_lote(
    consultas: List[Dict[str, Any]],
    forzar_recarga: bool = False,
    timeout_segundos: int = CAPTCHA_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """
    Consulta un lote de múltiples partidas y años fiscales secuencialmente,
    reutilizando la caché local SQLite y la misma ventana visible del navegador.

    Args:
        consultas: Lista de diccionarios con `{"partida": "0916099", "anio": 2025}` (y `"dv"` opcional).
        forzar_recarga: Si es True, ignora la caché local.
        timeout_segundos: Tiempo máximo por consulta esperando el reCAPTCHA manual (por defecto 180).
    """
    if not consultas:
        return {"exito": False, "error": "La lista `consultas` no puede estar vacía."}

    resultados: List[Dict[str, Any]] = []
    errores: List[Dict[str, Any]] = []
    total = len(consultas)

    for idx, item in enumerate(consultas, start=1):
        partida_raw = item.get("partida")
        anio_raw = item.get("anio")
        dv_raw = item.get("dv")
        if partida_raw is None or anio_raw is None:
            errores.append(
                {
                    "exito": False,
                    "indice": idx,
                    "item": item,
                    "error": "Cada elemento debe incluir 'partida' y 'anio'.",
                }
            )
            continue

        try:
            res = await client.consultar_vfh(
                partida=str(partida_raw),
                anio=int(anio_raw),
                dv=str(dv_raw) if dv_raw is not None else None,
                forzar_recarga=forzar_recarga,
                timeout_segundos=timeout_segundos,
                etiqueta_progreso=f"Consulta {idx}/{total}",
            )
        except Exception as exc:
            res = {
                "exito": False,
                "partida_ingresada": partida_raw,
                "anio": anio_raw,
                "error": str(exc),
            }

        if res.get("exito"):
            resultados.append(res)
        else:
            errores.append(res)
            if res.get("bloqueado_por_captcha") or "ventana del navegador fue cerrada" in str(
                res.get("error", "")
            ):
                break

    return {
        "exito": len(errores) == 0,
        "total_solicitados": total,
        "total_exitosos": len(resultados),
        "total_errores": len(errores),
        "valuaciones": resultados,
        "errores": errores,
    }


@mcp.tool()
def agip_listar_cache_vfh(
    partida: Optional[str] = None,
    anio: Optional[int] = None,
    limite: int = 100,
) -> Dict[str, Any]:
    """
    Lista offline las Valuaciones Fiscales Homogéneas ya consultadas y almacenadas en la caché SQLite local.

    Args:
        partida: Filtrar opcionalmente por número de partida (ej: '916099' o '0916099').
        anio: Filtrar opcionalmente por año fiscal.
        limite: Cantidad máxima de registros a devolver (por defecto 100, máximo 1000).
    """
    try:
        partida_norm: Optional[str] = None
        if partida is not None and str(partida).strip() != "":
            partida_norm = normalizar_partida_abl(
                partida, validar_dv_si_presente=False
            ).partida

        items = client.cache.listar(partida=partida_norm, anio=anio, limite=limite)
        for it in items:
            it["partida_completa"] = f"{it['partida']}-{it['dv']}"
            it["vfh_formateada"] = formatear_moneda_ars(it["vfh"])
            it["valuacion_fiscal_usc_formateada"] = formatear_moneda_ars(
                it["valuacion_fiscal_usc"]
            )

        return {
            "exito": True,
            "total": len(items),
            "valuaciones": items,
        }
    except Exception as exc:
        return {"exito": False, "error": str(exc)}


@mcp.tool()
async def agip_consultar_abl(
    partida: str,
    dv: Optional[str] = None,
    anio_desde: Optional[int] = None,
    incluir_detalle_deuda: bool = True,
    usar_cache: bool = False,
    timeout_segundos: int = CAPTCHA_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """
    Consulta boletas, saldos, código electrónico de pago (Link/Banelco) y deuda administrativa/judicial
    de Inmobiliario / ABL en AGIP (`https://lb.agip.gob.ar/ConsultaABL/`).

    Con un único reCAPTCHA manual en la ventana visible obtiene:
    - Padrón completo, VFH actual, adhesión a Boleta Electrónica / Débito Automático y `codigo_pago_link_banelco`.
    - Grilla de boletas clasificada en `mes_en_curso`, `a_vencer`, `vencidas` y `cuotas_anuales_o_saldo_anual`.
    - Árbol oficial de deuda exigible (`administrativa` y `judicial`, nominal y actualizada, y planes de facilidades).

    Args:
        partida: Número de partida inmobiliaria de CABA (1 a 7 dígitos, ej: '0916099' o '0916099-08').
        dv: Dígito verificador opcional para validar contra el oficial de AGIP.
        anio_desde: Año inicial desde el cual consultar boletas vencidas en la grilla (por defecto últimos 5 años).
        incluir_detalle_deuda: Si es True (por defecto), consulta además el desglose administrativo y judicial (`GetDeuda`).
        usar_cache: Si es True, devuelve el último resumen ABL guardado en SQLite sin conectar a AGIP.
        timeout_segundos: Segundos máximos esperando la resolución manual del reCAPTCHA en pantalla (por defecto 180).
    """
    try:
        return await client.consultar_abl(
            partida=partida,
            dv=dv,
            anio_desde=anio_desde,
            incluir_detalle_deuda=incluir_detalle_deuda,
            usar_cache=usar_cache,
            timeout_segundos=timeout_segundos,
        )
    except Exception as exc:
        return {
            "exito": False,
            "partida_ingresada": partida,
            "error": str(exc),
        }


@mcp.tool()
async def agip_descargar_comprobante_abl(
    partida: str,
    tipo: str = "constancia_deuda",
    anio: Optional[int] = None,
    cuota: Optional[int] = None,
    concepto: Optional[int] = None,
    ruta_destino: Optional[str] = None,
    timeout_segundos: int = CAPTCHA_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """
    Descarga en disco un comprobante PDF oficial de Inmobiliario/ABL desde `https://lb.agip.gob.ar/ConsultaABL/`.
    Si la partida ya fue consultada en la ventana abierta del navegador, descarga el PDF al instante sin nuevo reCAPTCHA.

    Args:
        partida: Número de partida inmobiliaria de CABA (ej: '0916099').
        tipo: Tipo de PDF a descargar:
              - 'constancia_deuda': Estado / Constancia de Deuda ABL oficial.
              - 'qr_pago': PDF con Código QR listo para pagar una cuota con billetera virtual (requiere `anio` y `cuota`).
              - 'boleta': Boleta de pago PDF de una cuota (requiere `anio` y `cuota`).
        anio: Año de la cuota (obligatorio si `tipo` es 'qr_pago' o 'boleta').
        cuota: Número de cuota (ej: 4 para cuota mensual 004, o 13 para cuota anual).
        concepto: Código de concepto opcional para `boleta` (por defecto se detecta de la grilla o usa 5211).
        ruta_destino: Carpeta local opcional donde guardar el PDF (por defecto carpeta `descargas/` del proyecto).
        timeout_segundos: Segundos máximos esperando reCAPTCHA si no había sesión abierta (por defecto 180).
    """
    try:
        return await client.descargar_comprobante_abl(
            partida=partida,
            tipo=tipo,
            anio=anio,
            cuota=cuota,
            concepto=concepto,
            ruta_destino=ruta_destino,
            timeout_segundos=timeout_segundos,
        )
    except Exception as exc:
        return {
            "exito": False,
            "partida_ingresada": partida,
            "tipo": tipo,
            "error": str(exc),
        }


@mcp.tool()
def agip_obtener_ultimo_abl_cache(partida: str) -> Dict[str, Any]:
    """
    Obtiene offline el último estado de boletas, código Link/Banelco y deuda ABL guardado en la caché SQLite local.

    Args:
        partida: Número de partida inmobiliaria de CABA (ej: '0916099').
    """
    try:
        p_obj = normalizar_partida_abl(partida, validar_dv_si_presente=True)
        guardado = client.cache.obtener_abl(p_obj.partida)
        if guardado is None:
            return {
                "exito": False,
                "partida": p_obj.partida,
                "error": f"No hay consultas previas de ABL en caché para la partida {p_obj.partida_completa}.",
            }
        guardado["origen"] = "cache_local"
        return guardado
    except Exception as exc:
        return {"exito": False, "error": str(exc)}


@mcp.tool()
async def agip_cerrar_navegador() -> Dict[str, Any]:
    """
    Cierra la ventana visible del navegador utilizada para las consultas asistidas de AGIP.
    """
    return await client.cerrar_navegador()


if __name__ == "__main__":
    mcp.run(transport="stdio")
