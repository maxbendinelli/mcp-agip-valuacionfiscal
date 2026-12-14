"""
Tests unitarios del servidor MCP de Valuación Fiscal Homogénea (AGIP CABA).
Verifica:
- Algoritmo oficial de Dígito Verificador ABL (`dvValidator.getABL` de AGIP).
- Normalización y validación de partidas, montos y cálculo `VFH × USC (4)`.
- Caché persistente SQLite y flujo de acierto de caché sin abrir navegador.
- Interpretación de respuestas JSON oficiales de `/impInmobiliario/json/captcha/Consulta`.
- Herramientas expuestas por FastMCP en `server.py`.
"""
from pathlib import Path
import sys
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agip_client import AgipVFHClient, validar_anio_fiscal
from cache_db import VFHCacheDB
from dv_abl import (
    calcular_dv_abl,
    enriquecer_valuacion,
    formatear_moneda_ars,
    normalizar_partida_abl,
    parsear_monto_agip,
)
import server


class TestDigitoVerificadorABL:
    def test_ejemplo_oficial_agip_dv_js(self):
        # Caso documentado en el propio /libFe/js/dv.js de AGIP: 0916099-8 -> "08"
        assert calcular_dv_abl("0916099") == "08"
        assert calcular_dv_abl("916099") == "08"
        assert calcular_dv_abl("916.099") == "08"

    def test_caso_resto_10_convierte_a_01(self):
        # Buscamos una partida cuya suma ponderada mod 11 sea 10:
        # Pesos: (7, 2, 3, 4, 5, 6, 7). Si n = "0000014" -> 1*6 + 4*7 = 6 + 28 = 34; 34 % 11 = 1 (no)
        # Si n = "0000003" -> 3*7 = 21; 21 % 11 = 10 -> debe convertirse en "01" según dv.js!
        assert calcular_dv_abl("3") == "01"
        assert calcular_dv_abl("0000003") == "01"

    def test_normalizar_y_validar_partida_con_dv(self):
        p = normalizar_partida_abl("916.099-8")
        assert p.partida == "0916099"
        assert p.partida_corta == "916099"
        assert p.dv == "08"
        assert p.partida_completa == "0916099-08"

    def test_normalizar_rechaza_dv_erroneo(self):
        with pytest.raises(ValueError, match="Dígito verificador incorrecto"):
            normalizar_partida_abl("0916099-05")

    def test_normalizar_rechaza_entradas_invalidas(self):
        for invalida in ["", "   ", "0", "0000000", "12345678", "ABC123"]:
            with pytest.raises(ValueError):
                normalizar_partida_abl(invalida)


class TestMontosYUsc:
    def test_parsear_monto_agip_variantes(self):
        assert parsear_monto_agip(1543210.5) == 1543210.50
        assert parsear_monto_agip("1543210.50") == 1543210.50
        assert parsear_monto_agip("$ 1.543.210,50") == 1543210.50
        assert parsear_monto_agip("1,543,210.50") == 1543210.50

    def test_formatear_moneda_y_enriquecer_usc(self):
        assert formatear_moneda_ars(1234567.89) == "$ 1.234.567,89"
        p = normalizar_partida_abl("916099")
        res = enriquecer_valuacion(p, anio=2025, vfh=2500000.0, usc=4)
        assert res["exito"] is True
        assert res["vfh"] == 2500000.0
        assert res["usc"] == 4
        assert res["valuacion_fiscal_usc"] == 10000000.0
        assert res["valuacion_fiscal_usc_formateada"] == "$ 10.000.000,00"
        assert res["referencia_valor_mercado_5x_vfh"] == 12500000.0


class TestCacheYCliente:
    @pytest.mark.asyncio
    async def test_cache_sqlite_hit_sin_abrir_navegador(self, tmp_path: Path):
        db = VFHCacheDB(tmp_path / "test_cache.db")
        cli = AgipVFHClient(cache_db=db, usc=4)

        # Simulamos respuesta oficial de POST /impInmobiliario/json/captcha/Consulta
        p = normalizar_partida_abl("916099")
        payload_ok = {
            "statusCode": 0,
            "status": "",
            "result": {
                "partida": "916099",
                "vfh": "3450123.45",
            },
        }
        interpretado = cli._interpretar_respuesta_agip(payload_ok, partida_obj=p, anio=2025)
        assert interpretado["exito"] is True
        assert interpretado["vfh"] == 3450123.45
        assert interpretado["valuacion_fiscal_usc"] == round(3450123.45 * 4, 2)
        assert interpretado["origen"] == "agip_online"

        # Ahora consultar_vfh debe responder instantáneamente desde SQLite sin lanzar Playwright
        desde_cache = await cli.consultar_vfh("916.099-08", anio=2025)
        assert desde_cache["exito"] is True
        assert desde_cache["origen"] == "cache_local"
        assert desde_cache["vfh"] == 3450123.45
        assert desde_cache["partida_completa"] == "0916099-08"

    def test_interpretar_error_partida_inexistente_y_captcha(self, tmp_path: Path):
        db = VFHCacheDB(tmp_path / "test_cache2.db")
        cli = AgipVFHClient(cache_db=db, usc=4)
        p = normalizar_partida_abl("123456")

        err_negocio = cli._interpretar_respuesta_agip(
            {"statusCode": 1, "status": "La partida ingresada no existe."},
            partida_obj=p,
            anio=2024,
        )
        assert err_negocio["exito"] is False
        assert "no existe" in err_negocio["error"]
        assert db.obtener(p.partida, 2024) is None

        err_captcha = cli._interpretar_respuesta_agip(
            {"statusCode": 2, "status": "Error al validar el captcha."},
            partida_obj=p,
            anio=2024,
        )
        assert err_captcha.get("_reintentar_captcha") is True

    def test_validar_anio_fiscal(self):
        assert validar_anio_fiscal(2012) == 2012
        with pytest.raises(ValueError):
            validar_anio_fiscal(2010)
        with pytest.raises(ValueError):
            validar_anio_fiscal(2100)


class TestServerTools:
    def test_herramientas_offline_mcp(self):
        r_dv = server.agip_calcular_dv_partida("916099")
        assert r_dv["exito"] is True
        assert r_dv["dv"] == "08"
        assert r_dv["partida_completa"] == "0916099-08"

        r_val_ok = server.agip_validar_dv_partida("0916099", "8")
        assert r_val_ok["exito"] is True
        assert r_val_ok["es_valido"] is True

        r_val_bad = server.agip_validar_dv_partida("0916099-03")
        assert r_val_bad["exito"] is True
        assert r_val_bad["es_valido"] is False
        assert r_val_bad["dv_oficial"] == "08"

        r_usc = server.agip_calcular_referencia_usc(1500000)
        assert r_usc["exito"] is True
        assert r_usc["valuacion_fiscal_usc"] == 6000000.0


class TestConsultaABLParserYCache:
    def test_procesar_padron_grilla_y_deuda_abl(self, tmp_path: Path):
        from datetime import date
        from abl_parser import (
            procesar_detalle_deuda_abl,
            procesar_grilla_boletas_abl,
            procesar_padron_abl,
        )

        p = normalizar_partida_abl("0916099")
        padron = procesar_padron_abl(
            {
                "codLinkBanelco": "007-000916099-8",
                "cabecera": {
                    "partida": 916099,
                    "dv": 8,
                    "partidaMatriz": 100001,
                    "apellido": "PEREZ",
                    "nombre": "JUAN",
                    "vfh": 15432100.50,
                    "exento": "N",
                    "porcExento": 0,
                    "adheridoBE": "S",
                    "fechaDesdeBE": "2021-04-01",
                    "adheridoDD": "N",
                    "descCaract": "PH",
                    "ubicacionFisica": {
                        "calle": "AV CORRIENTES",
                        "puerta": 1234,
                        "piso": "03",
                        "depto": "0012",
                        "codigoPostal1": "C1043",
                        "codigoPostal2": "AAZ",
                    },
                },
            },
            partida_obj=p,
        )
        assert padron["codigo_pago_link_banelco"] == "007-000916099-8"
        assert padron["titular"] == "PEREZ, JUAN"
        assert padron["vfh"] == 15432100.50
        assert padron["boleta_electronica"]["adherido"] is True

        # Grilla con 1 vencida, 1 mes en curso, 1 mensual a vencer y 1 cuota anual (13) que no debe duplicar suma mensual
        grilla = procesar_grilla_boletas_abl(
            [
                {
                    "anio": 2026,
                    "cuota": 11,
                    "fechaVencimiento": "07/11/2026",
                    "abreviatura": "POSI",
                    "concepto": 5211,
                    "importeNominal": 15000.0,
                    "importeActualizado": 16200.0,
                    "idMovimiento": 101,
                },
                {
                    "anio": 2026,
                    "cuota": 12,
                    "fechaVencimiento": "07/12/2026",
                    "abreviatura": "POSI",
                    "concepto": 5211,
                    "importeNominal": 15500.0,
                    "importeActualizado": 15500.0,
                    "idMovimiento": 102,
                },
                {
                    "anio": 2027,
                    "cuota": 1,
                    "fechaVencimiento": "07/01/2027",
                    "abreviatura": "POSI",
                    "concepto": 5211,
                    "importeNominal": 16000.0,
                    "importeActualizado": 16000.0,
                    "idMovimiento": 103,
                },
                {
                    "anio": 2027,
                    "cuota": 13,
                    "fechaVencimiento": "20/01/2027",
                    "abreviatura": "CANUAL",
                    "concepto": 5211,
                    "importeNominal": 170000.0,
                    "importeActualizado": 170000.0,
                    "idMovimiento": 104,
                },
            ],
            hoy=date(2026, 12, 14),
        )
        assert len(grilla["vencidas"]) == 1
        assert len(grilla["mes_en_curso"]) == 1
        assert len(grilla["a_vencer"]) == 2
        assert len(grilla["cuotas_anuales_o_saldo_anual"]) == 1
        assert grilla["resumen_importes"]["vencido_actualizado"] == 16200.0
        assert grilla["resumen_importes"]["mes_en_curso_actualizado"] == 15500.0
        assert grilla["resumen_importes"]["a_vencer_mensual_actualizado"] == 16000.0

        # Detalle deuda (GetDeuda): índice 0 planes, impares vencidas, pares sin vencer, 8 flag CUIT genérico
        v_deudas = [
            {"posiciones": []},  # 0: planes
            {
                "posiciones": [
                    {
                        "anio": 2026,
                        "cuota": 11,
                        "concepto": 5211,
                        "sedeAdmImpNominal": 15000.0,
                        "sedeAdmImpActualizado": 16200.0,
                        "sedeJudImpNominal": 0.0,
                        "sedeJudImpActualizado": 0.0,
                    }
                ]
            },  # 1: vencidas
            {
                "posiciones": [
                    {
                        "anio": 2026,
                        "cuota": 12,
                        "concepto": 5211,
                        "sedeAdmImpNominal": 15500.0,
                        "sedeAdmImpActualizado": 15500.0,
                        "sedeJudImpNominal": 0.0,
                        "sedeJudImpActualizado": 0.0,
                    }
                ]
            },  # 2: sin vencer
            None,
            None,
            None,
            None,
            None,
            False,  # 8: cuit generico
        ]
        deuda = procesar_detalle_deuda_abl(v_deudas)
        assert deuda["disponible"] is True
        assert deuda["posee_deuda_vencida_o_planes"] is True
        assert deuda["deuda_total_exigible_actualizada"] == 16200.0
        assert deuda["totales"]["administrativa_actualizada"] == 16200.0
        assert deuda["totales"]["judicial_actualizada"] == 0.0

        # Caché SQLite ABL
        db = VFHCacheDB(tmp_path / "abl_cache.db")
        db.guardar_abl(
            partida=p.partida,
            dv=p.dv,
            cod_link_banelco="007-000916099-8",
            deuda_total_actualizada=16200.0,
            cantidad_boletas_pendientes=4,
            resumen={"exito": True, "padron": padron, "boletas": grilla, "deuda": deuda},
        )
        recuperado = db.obtener_abl(p.partida)
        assert recuperado is not None
        assert recuperado["padron"]["codigo_pago_link_banelco"] == "007-000916099-8"

