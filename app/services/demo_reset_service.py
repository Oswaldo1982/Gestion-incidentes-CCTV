import datetime
import json
import logging
import os
import time
from typing import Optional

from sqlalchemy.orm import Session

from app.models.audit import AuditLog
from app.models.device import Device
from app.models.event import Event
from app.models.incident import Incident
from app.models.maintenance import Maintenance
from app.utils.timezone import get_local_now

logger = logging.getLogger("demo_reset_service")

DEMO_SITE_FULL = "Sitio de Prueba (Entorno Demo)"
DEMO_CYCLE_HOURS = 24
DEMO_USERNAMES = {"admin_demo", "validador_demo", "supervisor_demo", "mantenimiento_demo"}

_last_check_monotonic: float = 0.0


def _parse_dt(val: Optional[str]) -> Optional[datetime.datetime]:
    if not val or not isinstance(val, str):
        return None
    try:
        return datetime.datetime.fromisoformat(val)
    except Exception:
        return None


def reset_demo_site_data(db: Session) -> None:
    """Elimina los datos creados en el entorno Demo y restaura el inventario base desde golden_seed.json."""
    demo_inc_ids = [
        row[0] for row in db.query(Incident.id).filter(Incident.sede == DEMO_SITE_FULL).all()
    ]
    demo_maint_ids = [
        row[0] for row in db.query(Maintenance.id).filter(Maintenance.sede == DEMO_SITE_FULL).all()
    ]

    if demo_inc_ids:
        db.query(Event).filter(Event.incident_id.in_(demo_inc_ids)).delete(synchronize_session=False)
    if demo_maint_ids:
        db.query(Event).filter(Event.maintenance_id.in_(demo_maint_ids)).delete(synchronize_session=False)

    db.query(Maintenance).filter(Maintenance.sede == DEMO_SITE_FULL).delete(synchronize_session=False)
    db.query(Incident).filter(Incident.sede == DEMO_SITE_FULL).delete(synchronize_session=False)
    db.query(Device).filter(Device.sede == DEMO_SITE_FULL).delete(synchronize_session=False)
    db.commit()

    seed_file = os.path.join(os.path.dirname(os.path.dirname(__file__)), "seeds", "golden_seed.json")
    if os.path.exists(seed_file):
        try:
            with open(seed_file, "r", encoding="utf-8") as f:
                golden_data = json.load(f)
            now = get_local_now()
            for d in golden_data.get("devices", []):
                if d.get("sede") != DEMO_SITE_FULL:
                    continue
                db.add(Device(
                    name=d.get("name"),
                    device_type=d.get("device_type"),
                    brand=d.get("brand"),
                    model=d.get("model"),
                    serial_number=d.get("serial_number"),
                    ip_address=d.get("ip_address"),
                    mac_address=d.get("mac_address"),
                    sede=DEMO_SITE_FULL,
                    location_detail=d.get("location_detail"),
                    status=d.get("status", "Operativo"),
                    created_at=_parse_dt(d.get("created_at")) or now,
                ))
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.warning(f"Error restaurando dispositivos Demo tras 24h: {exc}")


def ensure_demo_24h_cycle(db: Session, force_check: bool = False) -> bool:
    """
    Garantiza que los cambios del entorno Demo se conserven compartidos durante 24 horas
    y se eliminen automáticamente al cumplirse las 24 horas.
    Retorna True si se ejecutó un reinicio por vencimiento de las 24 horas.
    """
    global _last_check_monotonic
    now_mono = time.monotonic()
    if not force_check and (now_mono - _last_check_monotonic) < 60.0:
        return False
    _last_check_monotonic = now_mono

    now = get_local_now()
    last_cycle = (
        db.query(AuditLog)
        .filter(AuditLog.action == "DEMO_CYCLE_STARTED")
        .order_by(AuditLog.id.desc())
        .first()
    )

    started_at: Optional[datetime.datetime] = None
    if last_cycle:
        try:
            details = json.loads(last_cycle.details or "{}")
            started_at = _parse_dt(details.get("started_at"))
        except Exception:
            started_at = None
        if not started_at:
            started_at = last_cycle.timestamp

    if not last_cycle or not started_at:
        db.add(AuditLog(
            username="system",
            action="DEMO_CYCLE_STARTED",
            details=json.dumps({"started_at": now.isoformat(), "reason": "init_24h_cycle"}),
        ))
        db.commit()
        return False

    if (now - started_at) >= datetime.timedelta(hours=DEMO_CYCLE_HOURS):
        reset_demo_site_data(db)
        db.add(AuditLog(
            username="system",
            action="DEMO_CYCLE_STARTED",
            details=json.dumps({"started_at": now.isoformat(), "reason": "24h_auto_reset"}),
        ))
        db.commit()
        logger.info("[*] Ciclo Demo de 24 horas completado: datos Demo restablecidos.")
        return True

    return False
