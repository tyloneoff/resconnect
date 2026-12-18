from __future__ import annotations

import argparse

from sqlalchemy import select

from res_connect_api.config import get_settings
from res_connect_api.database import Base, SessionLocal, engine
from res_connect_api.gateways import HttpRemnawaveGateway, MockRemnawaveGateway
from res_connect_api.models import RemnawaveUserMapping, UserSegment


def main() -> None:
    parser = argparse.ArgumentParser(description="Safely import Remnawave users as LEGACY mappings.")
    parser.add_argument("--dry-run", action="store_true", help="Preview only (default)")
    parser.add_argument("--apply", action="store_true", help="Create local mappings")
    args = parser.parse_args()
    settings = get_settings()
    gateway = MockRemnawaveGateway() if settings.remnawave_mode == "mock" else HttpRemnawaveGateway(settings)
    users = gateway.list_users()
    print(f"Found {len(users)} Remnawave users")
    preview = [(str(user.get("uuid") or user.get("id")), str(user.get("username") or "legacy-user")) for user in users]
    for uuid, username in preview:
        print(f"LEGACY protected: {username} ({uuid})")
    if not args.apply:
        print("Dry-run complete. Remnawave was not modified.")
        return
    Base.metadata.create_all(engine)
    created = 0
    with SessionLocal() as session:
        for uuid, username in preview:
            if not uuid or uuid == "None":
                continue
            if session.scalar(select(RemnawaveUserMapping).where(RemnawaveUserMapping.remnawave_user_uuid == uuid)):
                continue
            session.add(RemnawaveUserMapping(remnawave_user_uuid=uuid, remnawave_username=username, segment=UserSegment.LEGACY.value, management_mode="protected"))
            created += 1
        session.commit()
    print(f"Created {created} local mappings. Remnawave was not modified.")


if __name__ == "__main__":
    main()
