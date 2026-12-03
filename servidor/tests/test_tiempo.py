import time
from datetime import UTC, datetime, timedelta

import pytest
import tiempo


def test_desfase_mysql_coincide_con_la_zona():
    """`MYSQL_TIME_ZONE` es un desfase fijo: si El Salvador volviera a usar horario de
    verano, este test avisa que hay que dejar de usarlo."""
    for mes in range(1, 13):
        offset = datetime(2026, mes, 15, 12, tzinfo=tiempo.ZONA).utcoffset()
        assert offset == timedelta(hours=-6)
    assert tiempo.MYSQL_TIME_ZONE == "-06:00"


@pytest.mark.parametrize("tz", ["UTC", "Asia/Tokyo", "America/El_Salvador"])
def test_ahora_no_depende_del_tz_del_proceso(monkeypatch, tz):
    monkeypatch.setenv("TZ", tz)
    time.tzset()
    try:
        esperado = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=6)
        assert abs(tiempo.ahora() - esperado) < timedelta(seconds=5)
        assert tiempo.ahora().tzinfo is None
        assert abs(tiempo.ahora_utc() - datetime.now(UTC).replace(tzinfo=None)) < timedelta(seconds=5)
    finally:
        monkeypatch.undo()
        time.tzset()
