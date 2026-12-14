"""
Cálculo y validación oficial del Dígito Verificador (DV) para partidas inmobiliarias / ABL de AGIP (CABA),
y utilidades de formato y cálculo de referencia con Unidad de Sustentabilidad Contributiva (USC).

Implementa fielmente `dvValidator.getABL(partida)` de `https://lb.agip.gob.ar/libFe/js/dv.js`.
"""
import re
from dataclasses import dataclass
from typing import Optional, Tuple

from config import AGIP_USC_DEFAULT

LARGO_PARTIDA_ABL = 7
PESOS_ABL = (7, 2, 3, 4, 5, 6, 7)


@dataclass(frozen=True)
class PartidaABL:
    """Representación normalizada de una partida inmobiliaria de CABA."""

    partida: str          # 7 dígitos con ceros a la izquierda, ej: "0916099"
    partida_corta: str    # Sin ceros a la izquierda, ej: "916099"
    dv: str               # 2 dígitos con cero a la izquierda, ej: "08"

    @property
    def partida_completa(self) -> str:
        return f"{self.partida}-{self.dv}"


def limpiar_separadores_partida(valor: str) -> Tuple[str, Optional[str]]:
    """
    Separa una cadena de partida en `(numero_partida, dv_opcional)`.

    Acepta formatos como:
    - "916099"
    - "0916099"
    - "916.099"
    - "0916099-08"
    - "916099/8"
    """
    if valor is None:
        raise ValueError("Debe indicar un número de partida.")

    texto = str(valor).strip()
    if not texto:
        raise ValueError("El número de partida no puede estar vacío.")

    # Quitar puntos y espacios internos comunes al copiar desde boletas
    texto_sin_puntos = texto.replace(".", "").replace(" ", "")

    if "-" in texto_sin_puntos or "/" in texto_sin_puntos:
        partes = re.split(r"[-/]", texto_sin_puntos)
        if len(partes) != 2 or not partes[0] or not partes[1]:
            raise ValueError(
                f"Formato de partida inválido: '{valor}'. Use '1234567' o '1234567-01'."
            )
        base_str, dv_str = partes[0], partes[1]
    else:
        base_str, dv_str = texto_sin_puntos, None

    if not base_str.isdigit():
        raise ValueError(
            f"La partida '{valor}' contiene caracteres no numéricos."
        )

    # Permitir quitar ceros extras sólo si excede 7 dígitos por ceros iniciales,
    # pero rechazar números > 7 dígitos significativos.
    base_sin_ceros = base_str.lstrip("0")
    if not base_sin_ceros:
        raise ValueError("El número de partida no puede ser cero.")

    if len(base_sin_ceros) > LARGO_PARTIDA_ABL:
        raise ValueError(
            f"La partida '{base_str}' supera el máximo de {LARGO_PARTIDA_ABL} dígitos permitidos por AGIP."
        )

    if dv_str is not None:
        if not dv_str.isdigit() or len(dv_str) > 2:
            raise ValueError(
                f"El dígito verificador '{dv_str}' es inválido (debe ser numérico de 1 o 2 dígitos)."
            )

    return base_sin_ceros, dv_str


def calcular_dv_abl(partida: str) -> str:
    """
    Calcula el Dígito Verificador (DV) de 2 dígitos de una partida de ABL / Inmobiliario CABA.

    Fórmula oficial AGIP (`/libFe/js/dv.js` -> `dvValidator.getABL`):
      n = partida rellenada con '0' a la izquierda hasta 7 posiciones.
      resto = (n[6]*7 + n[5]*6 + n[4]*5 + n[3]*4 + n[2]*3 + n[1]*2 + n[0]*7) % 11
      si resto == 10 -> resto = 1
      dv = resto formateado a 2 dígitos con cero a la izquierda ("00" .. "09").
    """
    base_sin_ceros, _ = limpiar_separadores_partida(partida)
    n = base_sin_ceros.zfill(LARGO_PARTIDA_ABL)

    suma = sum(int(digito) * peso for digito, peso in zip(n, PESOS_ABL))
    resto = suma % 11
    if resto == 10:
        resto = 1

    return f"{resto:02d}"


def normalizar_partida_abl(
    partida: str,
    dv: Optional[str] = None,
    validar_dv_si_presente: bool = True,
) -> PartidaABL:
    """
    Normaliza una partida inmobiliaria de CABA y calcula (o valida) su Dígito Verificador.

    Si `partida` incluye DV (ej. '0916099-08') o se pasa `dv` explícitamente y
    `validar_dv_si_presente=True`, verifica que coincida con el DV oficial de AGIP.
    """
    base_sin_ceros, dv_en_partida = limpiar_separadores_partida(partida)

    if dv is not None and str(dv).strip() != "":
        dv_limpio = str(dv).strip()
        if not dv_limpio.isdigit() or len(dv_limpio) > 2:
            raise ValueError(
                f"El dígito verificador '{dv}' debe ser numérico de 1 o 2 dígitos."
            )
        if dv_en_partida is not None and int(dv_en_partida) != int(dv_limpio):
            raise ValueError(
                f"Se indicaron dos dígitos verificadores distintos ('{dv_en_partida}' y '{dv_limpio}')."
            )
        dv_provisto = dv_limpio
    else:
        dv_provisto = dv_en_partida

    partida_7 = base_sin_ceros.zfill(LARGO_PARTIDA_ABL)
    dv_calculado = calcular_dv_abl(partida_7)

    if validar_dv_si_presente and dv_provisto is not None:
        if int(dv_provisto) != int(dv_calculado):
            raise ValueError(
                f"Dígito verificador incorrecto para la partida {partida_7}: "
                f"se recibió '{int(dv_provisto):02d}', pero el DV oficial de AGIP es '{dv_calculado}'."
            )

    return PartidaABL(
        partida=partida_7,
        partida_corta=base_sin_ceros,
        dv=dv_calculado,
    )


def parsear_monto_agip(valor: object) -> float:
    """
    Convierte el campo `vfh` devuelto por AGIP (float, int o string con formato local/internacional)
    a `float` redondeado a 2 decimales.
    """
    if isinstance(valor, (int, float)):
        return round(float(valor), 2)

    texto = str(valor).strip()
    texto = texto.replace("$", "").replace(" ", "")
    if not texto:
        raise ValueError("El monto de Valuación Fiscal Homogénea recibido está vacío.")

    if "," in texto and "." in texto:
        # Determinar cuál es el separador decimal según cuál aparece último
        if texto.rfind(",") > texto.rfind("."):
            # Formato argentino: 1.234.567,89
            texto = texto.replace(".", "").replace(",", ".")
        else:
            # Formato anglosajón: 1,234,567.89
            texto = texto.replace(",", "")
    elif "," in texto:
        partes = texto.split(",")
        if len(partes) == 2 and len(partes[1]) <= 2:
            texto = texto.replace(",", ".")
        else:
            texto = texto.replace(",", "")

    return round(float(texto), 2)


def formatear_moneda_ars(monto: float) -> str:
    """Formatea un número en pesos argentinos con punto de miles y coma decimal (ej. '$ 1.234.567,89')."""
    entero_y_dec = f"{monto:,.2f}"
    # Invertir separadores US -> AR
    ar = entero_y_dec.replace(",", "_").replace(".", ",").replace("_", ".")
    return f"$ {ar}"


def enriquecer_valuacion(
    partida_obj: PartidaABL,
    anio: int,
    vfh: float,
    usc: float = AGIP_USC_DEFAULT,
    origen: str = "agip_online",
    fecha_consulta: Optional[str] = None,
    datos_crudos: Optional[dict] = None,
) -> dict:
    """
    Construye el diccionario estándar de respuesta enriquecido con DV, VFH × USC y referencias legales.
    """
    vfh_num = round(float(vfh), 2)
    usc_num = float(usc)
    vfh_por_usc = round(vfh_num * usc_num, 2)
    # Según Ley Tarifaria CABA, la VFH nunca puede superar el 20% del valor de mercado (VFH <= 0.20 * VM -> VM >= VFH * 5)
    valor_mercado_minimo_implicito = round(vfh_num * 5.0, 2)

    resultado = {
        "exito": True,
        "partida": partida_obj.partida,
        "partida_corta": partida_obj.partida_corta,
        "dv": partida_obj.dv,
        "partida_completa": partida_obj.partida_completa,
        "anio": int(anio),
        "vfh": vfh_num,
        "vfh_formateada": formatear_moneda_ars(vfh_num),
        "usc": int(usc_num) if usc_num.is_integer() else usc_num,
        "valuacion_fiscal_usc": vfh_por_usc,
        "valuacion_fiscal_usc_formateada": formatear_moneda_ars(vfh_por_usc),
        "referencia_valor_mercado_5x_vfh": valor_mercado_minimo_implicito,
        "referencia_valor_mercado_5x_vfh_formateada": formatear_moneda_ars(
            valor_mercado_minimo_implicito
        ),
        "nota_usc": (
            f"VFH × USC ({int(usc_num) if usc_num.is_integer() else usc_num}): "
            "referencia tributaria de base imponible inmobiliaria / Bienes Personales en CABA."
        ),
        "origen": origen,
    }
    if fecha_consulta:
        resultado["fecha_consulta"] = fecha_consulta
    if isinstance(datos_crudos, dict):
        apellido = str(datos_crudos.get("apellido") or "").strip()
        nombre = str(datos_crudos.get("nombre") or "").strip()
        titular = ", ".join(p for p in (apellido, nombre) if p)
        if titular:
            resultado["titular"] = titular

        if datos_crudos.get("partidaMatriz") is not None:
            resultado["partida_matriz"] = str(datos_crudos["partidaMatriz"]).zfill(
                LARGO_PARTIDA_ABL
            )

        caract = " - ".join(
            str(datos_crudos.get(k) or "").strip()
            for k in ("descCaract", "descSubCaract")
            if str(datos_crudos.get(k) or "").strip()
        )
        if caract:
            resultado["tipo_inmueble"] = caract

        ubic = datos_crudos.get("ubicacionFisica")
        if isinstance(ubic, dict) and ubic.get("calle"):
            partes_dir = [f"{ubic.get('calle', '').strip()} {ubic.get('puerta', '')}".strip()]
            if str(ubic.get("piso") or "").strip():
                partes_dir.append(f"Piso {str(ubic['piso']).strip()}")
            if str(ubic.get("depto") or "").strip():
                partes_dir.append(f"Depto {str(ubic['depto']).strip()}")
            cp = f"{ubic.get('codigoPostal1', '')}{ubic.get('codigoPostal2', '')}".strip()
            if cp:
                partes_dir.append(f"({cp})")
            resultado["ubicacion_inmueble"] = ", ".join(partes_dir)

        resultado["datos_crudos_agip"] = datos_crudos
    elif datos_crudos is not None:
        resultado["datos_crudos_agip"] = datos_crudos
    return resultado
