"""Update commercial tariffs and add extra-device pricing.

Revision ID: 0c1f7a2e9d44
Revises: f31d6b87a420
Create Date: 2026-07-17
"""

from alembic import op
import sqlalchemy as sa


revision = "0c1f7a2e9d44"
down_revision = "f31d6b87a420"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("tariffs")}
    if "extra_device_price" not in columns:
        op.add_column("tariffs", sa.Column("extra_device_price", sa.Numeric(10, 2), nullable=False, server_default="49"))
    tariffs = sa.table(
        "tariffs",
        sa.column("code", sa.String),
        sa.column("name", sa.String),
        sa.column("description", sa.Text),
        sa.column("duration_days", sa.Integer),
        sa.column("price", sa.Numeric(10, 2)),
        sa.column("currency", sa.String),
        sa.column("device_limit", sa.Integer),
        sa.column("extra_device_price", sa.Numeric(10, 2)),
        sa.column("is_active", sa.Boolean),
    )
    bind = op.get_bind()
    values = [
        ("start", "3 дня", "Короткий период, чтобы познакомиться с сервисом", 3, 59),
        ("plus", "30 дней", "Основной тариф для регулярного использования", 30, 299),
        ("family", "3 месяца", "Выгодный вариант без частого продления", 90, 799),
    ]
    existing = set(bind.execute(sa.select(tariffs.c.code)).scalars())
    for code, name, description, duration_days, price in values:
        payload = {
            "name": name,
            "description": description,
            "duration_days": duration_days,
            "price": price,
            "currency": "RUB",
            "device_limit": 2,
            "extra_device_price": 49,
            "is_active": True,
        }
        if code in existing:
            bind.execute(tariffs.update().where(tariffs.c.code == code).values(**payload))
        else:
            bind.execute(tariffs.insert().values(code=code, **payload))


def downgrade() -> None:
    tariffs = sa.table(
        "tariffs",
        sa.column("code", sa.String),
        sa.column("name", sa.String),
        sa.column("description", sa.Text),
        sa.column("duration_days", sa.Integer),
        sa.column("price", sa.Numeric(10, 2)),
        sa.column("device_limit", sa.Integer),
    )
    bind = op.get_bind()
    previous = [
        ("start", "RES Start", "Для личных устройств и ежедневных задач", 30, 199, 2),
        ("plus", "RES Plus", "Больше устройств и расширенная статистика", 30, 349, 5),
        ("family", "RES Family", "Для семьи и домашних устройств", 30, 599, 10),
    ]
    for code, name, description, duration_days, price, device_limit in previous:
        bind.execute(tariffs.update().where(tariffs.c.code == code).values(name=name, description=description, duration_days=duration_days, price=price, device_limit=device_limit))
    op.drop_column("tariffs", "extra_device_price")
