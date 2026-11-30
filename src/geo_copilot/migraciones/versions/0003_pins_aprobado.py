"""PR 9 (pinning): `plataforma.pins.aprobado` — copia de lo aprobado para mostrar qué cambió.

La huella v2 de una herramienta MCP cubre descripción, esquema, anotaciones y `_meta.geo`; junto a ella
se guarda lo aprobado (jsonb) para que el panel muestre el diff antes de re-aprobar. Los pins que ya
existen quedan con `aprobado` NULL: la app los re-fija (huella v2 + copia) la primera vez que ve que lo
que cubría la huella vieja no cambió.

Revision ID: 0003_pins_aprobado
Revises: 0002_plataforma_f6
Create Date: 2026-11-29
"""
from geo_copilot.migraciones import ejecutar_sql

revision = "0003_pins_aprobado"
down_revision = "0002_plataforma_f6"
branch_labels = None
depends_on = None

INIT_DB = {"10_plataforma.sql": "bf6144b43fcb8883b5c7d1d1b233f1fd653907e0e74acbdbf710256a6d5acfbf"}


def upgrade() -> None:
    ejecutar_sql(SQL)


def downgrade() -> None:
    raise NotImplementedError("las migraciones de la plataforma no se deshacen: se corrigen con otra revisión")


SQL = r"""
ALTER TABLE plataforma.pins ADD COLUMN IF NOT EXISTS aprobado jsonb;
"""
