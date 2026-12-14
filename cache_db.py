"""
Caché local persistente en SQLite para Valuaciones Fiscales Homogéneas (VFH) de AGIP CABA.
Evita repetir consultas con reCAPTCHA para combinaciones (partida, año) ya consultadas.
"""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import CACHE_DB_PATH


class VFHCacheDB:
    """Almacenamiento SQLite local para resultados oficiales de VFH por partida y año."""

    def __init__(self, db_path: Path = CACHE_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS valuaciones_vfh (
                    partida TEXT NOT NULL,
                    dv TEXT NOT NULL,
                    anio INTEGER NOT NULL,
                    vfh REAL NOT NULL,
                    usc REAL NOT NULL,
                    valuacion_fiscal_usc REAL NOT NULL,
                    raw_json TEXT,
                    fecha_consulta TEXT NOT NULL,
                    PRIMARY KEY (partida, anio)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_valuaciones_anio
                ON valuaciones_vfh (anio)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS consultas_abl (
                    partida TEXT PRIMARY KEY,
                    dv TEXT NOT NULL,
                    cod_link_banelco TEXT,
                    deuda_total_actualizada REAL NOT NULL DEFAULT 0,
                    cantidad_boletas_pendientes INTEGER NOT NULL DEFAULT 0,
                    resumen_json TEXT NOT NULL,
                    fecha_consulta TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def obtener(self, partida: str, anio: int) -> Optional[Dict[str, Any]]:
        """Obtiene una valuación cacheada para `(partida_7_digitos, anio)` o `None` si no existe."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT partida, dv, anio, vfh, usc, valuacion_fiscal_usc, raw_json, fecha_consulta
                FROM valuaciones_vfh
                WHERE partida = ? AND anio = ?
                """,
                (partida, int(anio)),
            ).fetchone()

        if row is None:
            return None

        raw_data = None
        if row["raw_json"]:
            try:
                raw_data = json.loads(row["raw_json"])
            except json.JSONDecodeError:
                raw_data = {"raw": row["raw_json"]}

        return {
            "partida": row["partida"],
            "dv": row["dv"],
            "anio": row["anio"],
            "vfh": row["vfh"],
            "usc": row["usc"],
            "valuacion_fiscal_usc": row["valuacion_fiscal_usc"],
            "datos_crudos_agip": raw_data,
            "fecha_consulta": row["fecha_consulta"],
        }

    def guardar(
        self,
        partida: str,
        dv: str,
        anio: int,
        vfh: float,
        usc: float,
        datos_crudos: Optional[Dict[str, Any]] = None,
        fecha_consulta: Optional[str] = None,
    ) -> str:
        """Guarda o actualiza el registro de VFH en la caché SQLite y devuelve el timestamp ISO."""
        ts = fecha_consulta or datetime.now(timezone.utc).astimezone().isoformat(
            timespec="seconds"
        )
        vfh_num = round(float(vfh), 2)
        usc_num = float(usc)
        vfh_usc = round(vfh_num * usc_num, 2)
        raw_str = (
            json.dumps(datos_crudos, ensure_ascii=False)
            if datos_crudos is not None
            else None
        )

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO valuaciones_vfh (
                    partida, dv, anio, vfh, usc, valuacion_fiscal_usc, raw_json, fecha_consulta
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(partida, anio) DO UPDATE SET
                    dv = excluded.dv,
                    vfh = excluded.vfh,
                    usc = excluded.usc,
                    valuacion_fiscal_usc = excluded.valuacion_fiscal_usc,
                    raw_json = excluded.raw_json,
                    fecha_consulta = excluded.fecha_consulta
                """,
                (
                    partida,
                    dv,
                    int(anio),
                    vfh_num,
                    usc_num,
                    vfh_usc,
                    raw_str,
                    ts,
                ),
            )
            conn.commit()
        return ts

    def listar(
        self,
        partida: Optional[str] = None,
        anio: Optional[int] = None,
        limite: int = 100,
    ) -> List[Dict[str, Any]]:
        """Lista valuaciones almacenadas en la caché local con filtros opcionales."""
        clausulas = []
        params: List[Any] = []

        if partida is not None:
            clausulas.append("partida = ?")
            params.append(partida)
        if anio is not None:
            clausulas.append("anio = ?")
            params.append(int(anio))

        where_sql = f"WHERE {' AND '.join(clausulas)}" if clausulas else ""
        limite_seguro = max(1, min(int(limite), 1000))
        params.append(limite_seguro)

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT partida, dv, anio, vfh, usc, valuacion_fiscal_usc, fecha_consulta
                FROM valuaciones_vfh
                {where_sql}
                ORDER BY partida ASC, anio DESC
                LIMIT ?
                """,
                params,
            ).fetchall()

        return [dict(r) for r in rows]

    def guardar_abl(
        self,
        partida: str,
        dv: str,
        cod_link_banelco: Optional[str],
        deuda_total_actualizada: float,
        cantidad_boletas_pendientes: int,
        resumen: Dict[str, Any],
        fecha_consulta: Optional[str] = None,
    ) -> str:
        """Guarda el último estado de cuenta / deuda ABL consultado para una partida."""
        ts = fecha_consulta or datetime.now(timezone.utc).astimezone().isoformat(
            timespec="seconds"
        )
        resumen_copia = dict(resumen)
        resumen_copia["fecha_consulta"] = ts
        raw_str = json.dumps(resumen_copia, ensure_ascii=False)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO consultas_abl (
                    partida, dv, cod_link_banelco, deuda_total_actualizada,
                    cantidad_boletas_pendientes, resumen_json, fecha_consulta
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(partida) DO UPDATE SET
                    dv = excluded.dv,
                    cod_link_banelco = excluded.cod_link_banelco,
                    deuda_total_actualizada = excluded.deuda_total_actualizada,
                    cantidad_boletas_pendientes = excluded.cantidad_boletas_pendientes,
                    resumen_json = excluded.resumen_json,
                    fecha_consulta = excluded.fecha_consulta
                """,
                (
                    partida,
                    dv,
                    cod_link_banelco,
                    round(float(deuda_total_actualizada), 2),
                    int(cantidad_boletas_pendientes),
                    raw_str,
                    ts,
                ),
            )
            conn.commit()
        return ts

    def obtener_abl(self, partida: str) -> Optional[Dict[str, Any]]:
        """Obtiene el último resumen ABL cacheado para una partida (7 dígitos)."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT resumen_json, fecha_consulta
                FROM consultas_abl
                WHERE partida = ?
                """,
                (partida,),
            ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row["resumen_json"])
            data["fecha_consulta"] = row["fecha_consulta"]
            return data
        except json.JSONDecodeError:
            return None
