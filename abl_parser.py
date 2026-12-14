"""
Normalización y análisis de los datos devueltos por `https://lb.agip.gob.ar/ConsultaABL/`:
- `GetDatos`: padrón, cabecera, VFH vigente, adhesiones y Código Electrónico de Pago (Link / Banelco).
- `GetDeudaGrilla`: boletas del mes en curso, boletas a vencer y boletas vencidas.
- `GetDeuda`: desglose oficial de deuda administrativa y judicial (vencidas, planes de facilidades, sin vencer, CUIT genérico).

Replica fielmente las reglas de clasificación y cálculo de `ConsultaABL/js/views.js` (`setDatosPadron`, `setEstadoCuenta`, `setDeuda`).
"""
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from dv_abl import PartidaABL, formatear_moneda_ars, parsear_monto_agip


def _traducir_abreviatura_abl(abreviatura: Optional[str], cuota_int: int) -> str:
    """Traduce abreviaturas de conceptos ABL siguiendo `views.getTrsBoletas` de AGIP."""
    abrev = str(abreviatura or "").strip()
    if not abrev:
        return ""
    if abrev == "VIRTUAL" and cuota_int in (512, 912):
        return "SALDO ANUAL"
    mapa = {
        "POSI": "POSICIÓN",
        "CPM": "C. POR MEJORAS",
        "CANUAL": "CUOTA ANUAL",
        "CUMORAT": "CUOTA ÚNICA PLAN 2025",
    }
    return mapa.get(abrev, abrev)


def _parsear_fecha_ddmmyyyy(texto: Optional[str]) -> Optional[date]:
    if not texto:
        return None
    limpio = str(texto).strip()
    try:
        return datetime.strptime(limpio[:10], "%d/%m/%Y").date()
    except ValueError:
        return None


def procesar_padron_abl(
    result_padron: Dict[str, Any],
    partida_obj: PartidaABL,
) -> Dict[str, Any]:
    """Extrae los datos estructurados de padrón y pago de `GetDatos.result`."""
    cab = result_padron.get("cabecera") if isinstance(result_padron, dict) else None
    if not isinstance(cab, dict):
        cab = result_padron if isinstance(result_padron, dict) else {}

    apellido = str(cab.get("apellido") or "").strip()
    nombre = str(cab.get("nombre") or "").strip()
    titular = ", ".join(p for p in (apellido, nombre) if p) or None

    ubic = cab.get("ubicacionFisica") if isinstance(cab.get("ubicacionFisica"), dict) else {}
    ubic_partes: List[str] = []
    if str(ubic.get("calle") or "").strip():
        ubic_partes.append(f"{str(ubic.get('calle')).strip()} {ubic.get('puerta', '')}".strip())
    if str(ubic.get("piso") or "").strip():
        ubic_partes.append(f"Piso {str(ubic['piso']).strip()}")
    if str(ubic.get("depto") or "").strip():
        ubic_partes.append(f"Depto {str(ubic['depto']).strip()}")
    cp = f"{ubic.get('codigoPostal1', '')}{ubic.get('codigoPostal2', '')}".strip()
    if cp:
        ubic_partes.append(f"({cp})")

    vfh_val: Optional[float] = None
    if cab.get("vfh") is not None and str(cab.get("vfh")).strip() != "":
        try:
            vfh_val = parsear_monto_agip(cab["vfh"])
        except ValueError:
            vfh_val = None

    partida_matriz = (
        str(cab["partidaMatriz"]).zfill(7)
        if cab.get("partidaMatriz") not in (None, "", 0, "0")
        else None
    )

    adherido_be = str(cab.get("adheridoBE") or "N").upper() == "S"
    adherido_dd = str(cab.get("adheridoDD") or "N").upper() == "S"
    exento_flag = str(cab.get("exento") or "N").upper() != "N"

    return {
        "partida": partida_obj.partida,
        "dv": partida_obj.dv,
        "partida_completa": partida_obj.partida_completa,
        "partida_matriz": partida_matriz,
        "codigo_pago_link_banelco": result_padron.get("codLinkBanelco"),
        "titular": titular,
        "ubicacion_inmueble": ", ".join(ubic_partes) if ubic_partes else None,
        "caracteristica": str(cab.get("descCaract") or "").strip() or None,
        "subcaracteristica": str(cab.get("descSubCaract") or "").strip() or None,
        "anio_padron": cab.get("anio"),
        "vfh": vfh_val,
        "vfh_formateada": formatear_moneda_ars(vfh_val) if vfh_val is not None else None,
        "exento": exento_flag,
        "porcentaje_exento": cab.get("porcExento", 0),
        "gran_contribuyente": str(cab.get("grandesContrib") or "N").upper() == "S",
        "boleta_electronica": {
            "adherido": adherido_be,
            "fecha_desde": cab.get("fechaDesdeBE") or None,
        },
        "debito_automatico": {
            "adherido": adherido_dd,
            "fecha_desde": cab.get("fechaDesdeDD") or None,
        },
        "secreto_fiscal": bool(cab.get("secretoFiscal", False)),
    }


def procesar_grilla_boletas_abl(
    posiciones: Optional[List[Dict[str, Any]]],
    hoy: Optional[date] = None,
) -> Dict[str, Any]:
    """
    Clasifica las posiciones de `GetDeudaGrilla` en:
    - `mes_en_curso`
    - `a_vencer`
    - `vencidas`
    calculando totales sin duplicar cuotas anuales agrupadoras (cuotas 13, 512, 912).
    """
    fecha_ref = hoy or date.today()
    anio_prescripcion_min = fecha_ref.year - 7

    mes_en_curso: List[Dict[str, Any]] = []
    a_vencer: List[Dict[str, Any]] = []
    vencidas: List[Dict[str, Any]] = []

    for pos in posiciones or []:
        if not isinstance(pos, dict):
            continue
        f_vto = _parsear_fecha_ddmmyyyy(pos.get("fechaVencimiento"))
        if f_vto is not None and f_vto.year < anio_prescripcion_min:
            continue

        cuota_raw = pos.get("cuota", 0)
        try:
            cuota_int = int(cuota_raw)
        except (TypeError, ValueError):
            cuota_int = 0

        imp_nom = parsear_monto_agip(pos.get("importeNominal", 0) or 0)
        imp_act = parsear_monto_agip(pos.get("importeActualizado", 0) or 0)
        es_cuota_anual_o_agrupadora = (
            cuota_int in (13, 219, 512, 912)
            or bool(pos.get("boletasAgrupadas"))
            or str(pos.get("abreviatura") or "").strip() == "CANUAL"
        )

        item = {
            "anio": pos.get("anio"),
            "cuota": f"{cuota_int:03d}" if cuota_int else str(cuota_raw),
            "cuota_numero": cuota_int,
            "fecha_vencimiento": pos.get("fechaVencimiento"),
            "tipo": _traducir_abreviatura_abl(pos.get("abreviatura"), cuota_int),
            "concepto": pos.get("concepto"),
            "descripcion": pos.get("descripcion"),
            "importe_nominal": imp_nom,
            "importe_nominal_formateado": formatear_moneda_ars(imp_nom),
            "importe_actualizado": imp_act,
            "importe_actualizado_formateado": formatear_moneda_ars(imp_act),
            "es_cuota_agrupadora_o_anual": es_cuota_anual_o_agrupadora,
            "pago_pendiente_acreditacion": bool(pos.get("pagoPendienteAcreditacion", False)),
            "id_movimiento": pos.get("idMovimiento"),
            "pagable_online": bool(pos.get("idMovimiento")) and not bool(
                pos.get("pagoPendienteAcreditacion", False)
            ),
        }

        if f_vto is None:
            vencidas.append(item)
        elif f_vto.year == fecha_ref.year and f_vto.month == fecha_ref.month:
            mes_en_curso.append(item)
        elif f_vto > fecha_ref:
            a_vencer.append(item)
        else:
            vencidas.append(item)

    def _sumar_no_agrupadoras(lista: List[Dict[str, Any]]) -> float:
        return round(
            sum(
                b["importe_actualizado"]
                for b in lista
                if not b["es_cuota_agrupadora_o_anual"]
            ),
            2,
        )

    total_vencido = _sumar_no_agrupadoras(vencidas)
    total_mes = _sumar_no_agrupadoras(mes_en_curso)
    total_a_vencer_mensual = _sumar_no_agrupadoras(a_vencer)
    cuotas_anuales = [
        b for b in (mes_en_curso + a_vencer) if b["es_cuota_agrupadora_o_anual"]
    ]

    return {
        "total_boletas_listadas": len(mes_en_curso) + len(a_vencer) + len(vencidas),
        "resumen_importes": {
            "vencido_actualizado": total_vencido,
            "vencido_actualizado_formateado": formatear_moneda_ars(total_vencido),
            "mes_en_curso_actualizado": total_mes,
            "mes_en_curso_actualizado_formateado": formatear_moneda_ars(total_mes),
            "a_vencer_mensual_actualizado": total_a_vencer_mensual,
            "a_vencer_mensual_actualizado_formateado": formatear_moneda_ars(
                total_a_vencer_mensual
            ),
        },
        "cuotas_anuales_o_saldo_anual": cuotas_anuales,
        "mes_en_curso": mes_en_curso,
        "a_vencer": a_vencer,
        "vencidas": vencidas,
    }


def procesar_detalle_deuda_abl(v_deudas: Optional[List[Any]]) -> Dict[str, Any]:
    """
    Procesa el arreglo `vDeudas` devuelto por `POST /ConsultaABL/json/GetDeuda`
    siguiendo exactamente la lógica contable de `views.setDeuda` (concepto 5211).
    """
    if not isinstance(v_deudas, list):
        return {
            "disponible": False,
            "deuda_total_exigible_actualizada": 0.0,
            "deuda_total_exigible_actualizada_formateada": formatear_moneda_ars(0.0),
        }

    planes_facilidades: List[Dict[str, Any]] = []
    sin_vencer: List[Dict[str, Any]] = []
    vencidas: List[Dict[str, Any]] = []

    if len(v_deudas) > 0 and isinstance(v_deudas[0], dict):
        planes_facilidades.extend(v_deudas[0].get("posiciones") or [])

    cuit_generico_no_titularizado = bool(v_deudas[8]) if len(v_deudas) > 8 else False

    for i in range(1, len(v_deudas)):
        bloque = v_deudas[i]
        if bloque is None or i == 8 or not isinstance(bloque, dict):
            continue
        pos_lista = bloque.get("posiciones") or []
        if i % 2 == 0:
            sin_vencer.extend(pos_lista)
        else:
            vencidas.extend(pos_lista)

    def _acumular_categoria(items: List[Dict[str, Any]], es_sin_vencer: bool = False, es_vencidas: bool = False) -> Dict[str, Any]:
        adm_nom = 0.0
        adm_act = 0.0
        jud_nom = 0.0
        jud_act = 0.0
        detalle_items: List[Dict[str, Any]] = []

        pos_v1 = (
            v_deudas[1].get("posiciones")
            if (len(v_deudas) > 1 and isinstance(v_deudas[1], dict))
            else None
        )

        for idx, it in enumerate(items):
            if not isinstance(it, dict):
                continue
            try:
                concepto_num = int(it.get("concepto"))
            except (TypeError, ValueError):
                concepto_num = 0
            if concepto_num != 5211:
                continue

            cuota_val = it.get("cuota")
            if es_sin_vencer and str(cuota_val) == "13":
                continue

            if (
                es_vencidas
                and it.get("sedeAdmImpActualizado") is None
                and it.get("sedeAdmImpNominal") is None
                and isinstance(pos_v1, list)
                and idx < len(pos_v1)
            ):
                s_adm_act = float(pos_v1[idx].get("importeActualizado") or 0.0)
                s_adm_nom = float(pos_v1[idx].get("importeOriginal") or 0.0)
                s_jud_act = 0.0
                s_jud_nom = 0.0
            else:
                s_adm_act = float(
                    it.get("sedeAdmImpActualizado")
                    if it.get("sedeAdmImpActualizado") is not None
                    else (it.get("importeActualizado") or 0.0)
                )
                s_adm_nom = float(
                    it.get("sedeAdmImpNominal")
                    if it.get("sedeAdmImpNominal") is not None
                    else (it.get("importeOriginal") or 0.0)
                )
                s_jud_act = float(it.get("sedeJudImpActualizado") or 0.0)
                s_jud_nom = float(it.get("sedeJudImpNominal") or 0.0)

            adm_nom += s_adm_nom
            adm_act += s_adm_act
            jud_nom += s_jud_nom
            jud_act += s_jud_act

            id_deuda = (
                str(it["solicitud"])
                if it.get("solicitud") is not None
                else f"{it.get('anio')}-{int(it.get('cuota', 0)):03d}"
            )
            seccion = it.get("seccion")
            detalle_items.append(
                {
                    "periodo_o_solicitud": id_deuda,
                    "anio": it.get("anio"),
                    "cuota": it.get("cuota"),
                    "administrativa_nominal": round(s_adm_nom, 2),
                    "administrativa_actualizada": round(s_adm_act, 2),
                    "judicial_nominal": round(s_jud_nom, 2),
                    "judicial_actualizada": round(s_jud_act, 2),
                    "seccion_mandatario": seccion if seccion not in (None, 0, "0") else None,
                }
            )

        return {
            "administrativa_nominal": round(adm_nom, 2),
            "administrativa_actualizada": round(adm_act, 2),
            "judicial_nominal": round(jud_nom, 2),
            "judicial_actualizada": round(jud_act, 2),
            "cantidad_periodos": len(detalle_items),
            "items": detalle_items,
        }

    cat_planes = _acumular_categoria(planes_facilidades)
    cat_sin_vencer = _acumular_categoria(sin_vencer, es_sin_vencer=True)
    cat_vencidas = _acumular_categoria(vencidas, es_vencidas=True)

    total_adm_nom = round(
        cat_vencidas["administrativa_nominal"] + cat_planes["administrativa_nominal"], 2
    )
    total_adm_act = round(
        cat_vencidas["administrativa_actualizada"]
        + cat_planes["administrativa_actualizada"],
        2,
    )
    total_jud_nom = round(
        cat_vencidas["judicial_nominal"] + cat_planes["judicial_nominal"], 2
    )
    total_jud_act = round(
        cat_vencidas["judicial_actualizada"] + cat_planes["judicial_actualizada"], 2
    )
    deuda_total_exigible = round(total_adm_act + total_jud_act, 2)

    return {
        "disponible": True,
        "posee_deuda_vencida_o_planes": deuda_total_exigible > 0,
        "cuit_generico_falta_titularizar": cuit_generico_no_titularizado,
        "deuda_total_exigible_actualizada": deuda_total_exigible,
        "deuda_total_exigible_actualizada_formateada": formatear_moneda_ars(
            deuda_total_exigible
        ),
        "totales": {
            "administrativa_nominal": total_adm_nom,
            "administrativa_nominal_formateada": formatear_moneda_ars(total_adm_nom),
            "administrativa_actualizada": total_adm_act,
            "administrativa_actualizada_formateada": formatear_moneda_ars(total_adm_act),
            "judicial_nominal": total_jud_nom,
            "judicial_nominal_formateada": formatear_moneda_ars(total_jud_nom),
            "judicial_actualizada": total_jud_act,
            "judicial_actualizada_formateada": formatear_moneda_ars(total_jud_act),
        },
        "vencidas": cat_vencidas,
        "planes_facilidades": cat_planes,
        "sin_vencer": cat_sin_vencer,
    }
