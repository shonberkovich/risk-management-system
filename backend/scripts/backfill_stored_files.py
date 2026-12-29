"""Create Stored_Files in the cloud database if it's missing, and upload the local copy of
every file a cloud row points at whose bytes the cloud doesn't have yet.

    venv\\Scripts\\python.exe -m scripts.backfill_stored_files

Reads CLOUD_DATABASE_URL like copy_to_cloud.py. Only ever adds: safe to run again. Lists
the files that exist in neither place, which have to be uploaded again in the app.
"""
from __future__ import annotations

import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.services import storage
from scripts.copy_to_cloud import _engines


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    _, cloud = _engines()
    models.StoredFile.__table__.create(cloud, checkfirst=True)
    with Session(cloud) as db:
        keys: list[str] = []
        for column in (models.Document.s3_url, models.IncidentMedia.file_path, models.EmailAttachment.file_path):
            keys += db.scalars(select(column)).all()
        stored = set(db.scalars(select(models.StoredFile.storage_key)))
        for key in sorted(set(keys) - stored):
            if key.startswith(storage.STORAGE_DOMAIN):
                continue  # seed.py's illustrative links; there was never a file behind them
            path = storage.resolve_key(key)
            if path is None or not path.is_file():
                print(f"MISSING  {key}")
                continue
            db.add(models.StoredFile(storage_key=key, content=path.read_bytes()))
            print(f"uploaded {key}")
        db.commit()


if __name__ == "__main__":
    main()
