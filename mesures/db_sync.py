# -*- coding: utf-8 -*-
"""
db_sync.py - إرسال القياسات والأوزان إلى قاعدة بيانات SYSCTA (SQL Server).
"""
from __future__ import annotations

import configparser
import os
import re
from typing import Callable, Dict, Optional

Log = Callable[[str], None]

POINTS_MAP = [
    ("F", "0434", "1.1.1.1.2.", "Essieu1"),
    ("F", "0442", "1.1.1.1.2.", "Essieu2"),
    ("F", "0446", "1.1.1.1.4.", ""),
    ("F", "0465", "1.1.2.1.1.", ""),
    ("R", "0401", "2.1.1.1.2.", ""),
    ("S", "0410", "5.1.1.1.1.", "Avant Gauche"),
    ("S", "0411", "5.1.1.1.1.", "Avant Droit"),
    ("S", "0412", "5.1.1.1.2.", "Avant"),
    ("S", "0413", "5.1.1.1.1.", "Arriere Gauche"),
    ("S", "0414", "5.1.1.1.1.", "Arriere Droit"),
    ("S", "0415", "5.1.1.1.2.", "Arriere"),
    ("G", "0500", "9.1.1.1.1.", ""),
    ("O", "0550", "9.1.2.1.1.", ""),
]

PIDS_MAP = [
    ("F", "0422", "essieu1"),
    ("F", "0425", "essieu2"),
    ("F", "0426", "pesée totale"),
]


def _load_sql_cfg() -> dict:
    cfg = configparser.ConfigParser()
    cfg.read("vteq_config.ini", encoding="utf-8")
    return {
        "server": cfg.get("SYSCTA", "server", fallback="192.168.1.33").strip(),
        "database": cfg.get("SYSCTA", "database", fallback="SYSCTA").strip(),
        "username": cfg.get("SYSCTA", "username", fallback="sa").strip(),
        "password": cfg.get("SYSCTA", "password", fallback="bm300822ZsSBHnazW").strip(),
    }


def _clean_num(val: str) -> Optional[float]:
    v = (val or "").strip().lstrip("+").replace(",", ".")
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _connect_sql():
    import pyodbc

    scfg = _load_sql_cfg()
    drivers = [d for d in pyodbc.drivers() if "SQL Server" in d]
    if not drivers:
        raise RuntimeError("لم يتم العثور على مشغل ODBC لـ SQL Server.")
    driver = sorted(drivers, reverse=True)[0]
    conn = pyodbc.connect(
        f"DRIVER={{{driver}}};SERVER={scfg['server']};DATABASE={scfg['database']};"
        f"UID={scfg['username']};PWD={scfg['password']};Encrypt=no;TrustServerCertificate=yes;",
        timeout=8,
    )
    conn.setdecoding(pyodbc.SQL_CHAR, encoding="utf-8")
    conn.setdecoding(pyodbc.SQL_WCHAR, encoding="utf-16le")
    return conn


def sync_measures_to_db(
    plate: str,
    files_data: Dict[str, Dict[str, str]],
    log: Log,
) -> Optional[str]:
    """
    يرسل القياسات إلى SYSCTA ويعيد رقم خط الفحص (n_ligne) لتوجيه السيارة إلى VTEQ_Client المناسب.
    """
    plate_clean = re.sub(r"\s+", "", plate or "")
    if not plate_clean:
        return None

    try:
        conn = _connect_sql()
    except Exception as exc:  # noqa: BLE001
        log(f"SYSCTA WARN : تعذر الاتصال بالسيرفر ({exc})")
        return None

    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT TOP 1 RTRIM(NPV_AUTO), RTRIM(NPV), RTRIM(ISNULL(n_ligne, '01')),
                   RTRIM(ISNULL(code_reseau, '1')), RTRIM(ISNULL(code_ag, '040'))
            FROM dbo.pv
            WHERE REPLACE(IMMAT, ' ', '') = ?
            ORDER BY D_CONTR DESC, NPV_AUTO DESC
            """,
            (plate_clean,),
        )
        row = cur.fetchone()
        if not row:
            log(f"SYSCTA WARN : لا يوجد محضر مفتوح في pv للسيارة {plate_clean}.")
            return None

        npv_auto, npv, n_ligne, code_reseau, code_ag = row
        updated_pts = 0

        for ftype, gcode, cpoint, loc in POINTS_MAP:
            fdict = files_data.get(ftype) or {}
            num = _clean_num(fdict.get(gcode, ""))
            if num is None:
                continue

            cur.execute(
                """
                UPDATE dbo.RESULTAT_PV
                SET MESURE = ?
                WHERE RTRIM(NPV_AUTO) = ? AND RTRIM(code_POINT) = ?
                  AND RTRIM(ISNULL(localis_point, '')) = ?
                """,
                (num, npv_auto, cpoint, loc),
            )
            if cur.rowcount == 0:
                cur.execute(
                    """
                    INSERT INTO dbo.RESULTAT_PV
                        (NPV_AUTO, code_POINT, localis_point, MESURE, nat_contr, code_reseau, code_ag)
                    VALUES (?, ?, ?, ?, '1', ?, ?)
                    """,
                    (npv_auto, cpoint, loc, num, code_reseau, code_ag),
                )
            updated_pts += 1

        f_dict = files_data.get("F") or {}
        updated_w = 0
        for ftype, gcode, lib in PIDS_MAP:
            num = _clean_num(f_dict.get(gcode, ""))
            if num is None:
                continue
            cur.execute(
                """
                UPDATE dbo.pids
                SET val_p = ?
                WHERE RTRIM(NPV_AUTO) = ? AND RTRIM(lib_p) = ?
                """,
                (num, npv_auto, lib),
            )
            if cur.rowcount == 0:
                cur.execute(
                    "INSERT INTO dbo.pids (NPV_AUTO, lib_p, val_p) VALUES (?, ?, ?)",
                    (npv_auto, lib, num),
                )
            updated_w += 1

        conn.commit()
        log(f"SYSCTA OK : PV={npv} (Ligne {n_ligne}) | {updated_pts} قياس و {updated_w} وزن.")
        return n_ligne or "01"
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        log(f"SYSCTA ERREUR : {exc}")
        return None
    finally:
        conn.close()