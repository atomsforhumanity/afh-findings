"""Buckets: Cloudflare R2 through its S3 API, or a local folder that follows the same rules
(for tests and rehearsals).

Consistency rests on conditional writes, which R2 checks atomically:
- If-None-Match: * creates a key only if it doesn't exist. Findings claim a version number
  with it, SI claims a live version (_claim.json), and both seal a version with it.
- If-Match replaces a key only if it is unchanged since it was read (the findings registry).
Everything else is written into a prefix that a claim already owns.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import shutil
from abc import ABC, abstractmethod
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from afh_publishing.config import Config

MULTIPART_THRESHOLD = 64 * 1024**2
MAX_CONNECTIONS = 64  # enough for the CLI's 32 parallel workers


class PreconditionFailed(Exception):
    """A conditional write lost: the key already exists, or changed since it was read."""


@dataclass(frozen=True)
class ObjectInfo:
    key: str
    size: int
    etag: str
    metadata: dict[str, str]
    content_type: str | None = None


class Store(ABC):
    @abstractmethod
    def get(self, key: str) -> tuple[bytes, str] | None: ...

    @abstractmethod
    def head(self, key: str) -> ObjectInfo | None: ...

    @abstractmethod
    def put_bytes(
        self,
        key: str,
        data: bytes,
        content_type: str,
        *,
        if_none_match: bool = False,
        if_match: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> str: ...

    @abstractmethod
    def put_file(
        self, key: str, path: Path, content_type: str, metadata: dict[str, str] | None = None
    ) -> None: ...

    @abstractmethod
    def list(self, prefix: str = "") -> Iterator[str]: ...

    @abstractmethod
    def delete(self, key: str) -> None:
        """Remove one object; a missing key is not an error."""

    @abstractmethod
    def subfolders(self, prefix: str) -> Sequence[str]:
        """The names of the folders directly under the prefix ("" or ending in "/")."""

    @abstractmethod
    def sha256(self, key: str) -> str | None:
        """The SHA-256 of an object, streamed rather than held in memory; None if missing."""

    @abstractmethod
    def sizes(self, prefix: str) -> dict[str, int]:
        """Every key under the prefix, with its size in bytes."""

    @abstractmethod
    def copy_in(
        self, src: Store, key: str, content_type: str, metadata: dict[str, str], size: int
    ) -> None:
        """Copy one object from another store of the same kind, server-side where possible."""

    @abstractmethod
    def describe(self) -> str: ...


class FileStore(Store):
    """A folder that behaves like the bucket, for tests and local dry runs."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        (root / ".meta").mkdir(exist_ok=True)

    def describe(self) -> str:
        return f"folder {self.root}"

    def _path(self, key: str) -> Path:
        if key.startswith(("/", ".meta")) or ".." in key.split("/"):
            raise ValueError(f"bad key {key!r}")
        return self.root / key

    def _meta_path(self, key: str) -> Path:
        return self.root / ".meta" / (key + ".json")

    @contextlib.contextmanager
    def _lock(self) -> Iterator[None]:
        import fcntl  # POSIX only, and only the folder store needs it

        with (self.root / ".meta" / ".lock").open("a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    @staticmethod
    def _etag(data: bytes) -> str:
        return '"' + hashlib.md5(data).hexdigest() + '"'

    def get(self, key: str) -> tuple[bytes, str] | None:
        p = self._path(key)
        if not p.is_file():
            return None
        data = p.read_bytes()
        return data, self._etag(data)

    def head(self, key: str) -> ObjectInfo | None:
        p = self._path(key)
        if not p.is_file():
            return None
        meta = {}
        mp = self._meta_path(key)
        if mp.is_file():
            meta = json.loads(mp.read_text())
        return ObjectInfo(
            key,
            p.stat().st_size,
            self._etag(p.read_bytes()),
            meta.get("metadata", {}),
            meta.get("content_type"),
        )

    def _write_meta(self, key: str, content_type: str, metadata: dict[str, str] | None) -> None:
        mp = self._meta_path(key)
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(json.dumps({"content_type": content_type, "metadata": metadata or {}}))

    def put_bytes(
        self,
        key: str,
        data: bytes,
        content_type: str,
        *,
        if_none_match: bool = False,
        if_match: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> str:
        p = self._path(key)
        with self._lock():
            exists = p.is_file()
            if if_none_match and exists:
                raise PreconditionFailed(key)
            if if_match is not None and (not exists or self._etag(p.read_bytes()) != if_match):
                raise PreconditionFailed(key)
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + ".partial")
            tmp.write_bytes(data)
            tmp.replace(p)
            self._write_meta(key, content_type, metadata)
        return self._etag(data)

    def put_file(
        self, key: str, path: Path, content_type: str, metadata: dict[str, str] | None = None
    ) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".partial")
        shutil.copyfile(path, tmp)
        tmp.replace(p)
        self._write_meta(key, content_type, metadata)

    def list(self, prefix: str = "") -> Iterator[str]:
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and ".meta" not in p.relative_to(self.root).parts:
                key = p.relative_to(self.root).as_posix()
                if key.startswith(prefix) and not key.endswith(".partial"):
                    yield key

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)
        self._meta_path(key).unlink(missing_ok=True)

    def sizes(self, prefix: str) -> dict[str, int]:
        return {key: self._path(key).stat().st_size for key in self.list(prefix)}

    def subfolders(self, prefix: str) -> Sequence[str]:
        base = self.root / prefix if prefix else self.root
        if not base.is_dir():
            return []
        return sorted(p.name for p in base.iterdir() if p.is_dir() and p.name != ".meta")

    def copy_in(
        self, src: Store, key: str, content_type: str, metadata: dict[str, str], size: int
    ) -> None:
        if not isinstance(src, FileStore):
            raise TypeError("a folder store copies only from another folder store")
        self.put_file(key, src._path(key), content_type, metadata)

    def sha256(self, key: str) -> str | None:
        from afh_publishing.files import sha256_file

        p = self._path(key)
        return sha256_file(p) if p.is_file() else None


class R2Store(Store):
    """Cloudflare R2 through its S3 API."""

    def __init__(self, endpoint: str, bucket: str, key_id: str, secret: str) -> None:
        import boto3
        from boto3.s3.transfer import TransferConfig
        from botocore.config import Config as BotoConfig

        self.bucket = bucket
        # One transfer config for every upload: big files go up in 64 MB parts, a few at a
        # time, so 32 parallel uploads don't become hundreds of threads.
        self.transfer = TransferConfig(
            multipart_threshold=MULTIPART_THRESHOLD,
            multipart_chunksize=MULTIPART_THRESHOLD,
            max_concurrency=4,
        )
        self.endpoint = endpoint
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=key_id,
            aws_secret_access_key=secret,
            region_name="auto",
            config=BotoConfig(
                signature_version="s3v4",
                retries={"max_attempts": 5, "mode": "standard"},
                max_pool_connections=MAX_CONNECTIONS,
                # R2 doesn't need boto3's newer default checksum headers.
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )

    def describe(self) -> str:
        return f"R2 bucket {self.bucket}"

    @staticmethod
    def _code(exc: Exception) -> tuple[str, int]:
        resp: dict[str, Any] = getattr(exc, "response", {}) or {}
        return str(resp.get("Error", {}).get("Code", "")), int(
            resp.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        )

    def get(self, key: str) -> tuple[bytes, str] | None:
        from botocore.exceptions import ClientError

        try:
            obj = self.client.get_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            code, status = self._code(exc)
            if code in ("NoSuchKey", "404") or status == 404:
                return None
            raise
        return obj["Body"].read(), obj["ETag"]

    def head(self, key: str) -> ObjectInfo | None:
        from botocore.exceptions import ClientError

        try:
            obj = self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            code, status = self._code(exc)
            if code in ("NoSuchKey", "404", "NotFound") or status == 404:
                return None
            raise
        return ObjectInfo(
            key, obj["ContentLength"], obj["ETag"], obj.get("Metadata", {}), obj.get("ContentType")
        )

    def put_bytes(
        self,
        key: str,
        data: bytes,
        content_type: str,
        *,
        if_none_match: bool = False,
        if_match: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> str:
        from botocore.exceptions import ClientError

        args: dict[str, Any] = {
            "Bucket": self.bucket,
            "Key": key,
            "Body": data,
            "ContentType": content_type,
            "Metadata": metadata or {},
        }
        if if_none_match:
            args["IfNoneMatch"] = "*"
        if if_match is not None:
            args["IfMatch"] = if_match
        try:
            resp = self.client.put_object(**args)
        except ClientError as exc:
            code, status = self._code(exc)
            if status in (409, 412) or code in ("PreconditionFailed", "ConditionalRequestConflict"):
                raise PreconditionFailed(key) from exc
            raise
        return str(resp["ETag"])

    def put_file(
        self, key: str, path: Path, content_type: str, metadata: dict[str, str] | None = None
    ) -> None:
        self.client.upload_file(
            str(path),
            self.bucket,
            key,
            ExtraArgs={"ContentType": content_type, "Metadata": metadata or {}},
            Config=self.transfer,
        )

    def sha256(self, key: str) -> str | None:
        from botocore.exceptions import ClientError

        try:
            obj = self.client.get_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            code, status = self._code(exc)
            if code in ("NoSuchKey", "404") or status == 404:
                return None
            raise
        h = hashlib.sha256()
        for chunk in obj["Body"].iter_chunks(1 << 20):
            h.update(chunk)
        return h.hexdigest()

    def list(self, prefix: str = "") -> Iterator[str]:
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                yield obj["Key"]

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def subfolders(self, prefix: str) -> Sequence[str]:
        out: list[str] = []
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix, Delimiter="/"):
            for cp in page.get("CommonPrefixes", []):
                out.append(cp["Prefix"][len(prefix) :].rstrip("/"))
        return out

    def sizes(self, prefix: str) -> dict[str, int]:
        out: dict[str, int] = {}
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                out[obj["Key"]] = int(obj["Size"])
        return out

    def copy_in(
        self, src: Store, key: str, content_type: str, metadata: dict[str, str], size: int
    ) -> None:
        """Server-side copy between buckets of one account. Objects of 5 GiB and more are
        copied in 1 GiB parts (CopyObject's limit)."""
        if not isinstance(src, R2Store):
            raise TypeError("an R2 store copies only from another R2 store")
        source: Any = {"Bucket": src.bucket, "Key": key}
        if size < 5 * 1024**3:
            self.client.copy_object(
                Bucket=self.bucket,
                Key=key,
                CopySource=source,
                ContentType=content_type,
                Metadata=metadata,
                MetadataDirective="REPLACE",
            )
            return
        upload = self.client.create_multipart_upload(
            Bucket=self.bucket, Key=key, ContentType=content_type, Metadata=metadata
        )
        upload_id = upload["UploadId"]
        part = 1024**3
        parts: list[Any] = []
        try:
            for number, start in enumerate(range(0, size, part), 1):
                end = min(start + part, size) - 1
                got = self.client.upload_part_copy(
                    Bucket=self.bucket,
                    Key=key,
                    UploadId=upload_id,
                    PartNumber=number,
                    CopySource=source,
                    CopySourceRange=f"bytes={start}-{end}",
                )
                parts.append({"ETag": got["CopyPartResult"]["ETag"], "PartNumber": number})
            self.client.complete_multipart_upload(
                Bucket=self.bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": parts}
            )
        except Exception:
            self.client.abort_multipart_upload(Bucket=self.bucket, Key=key, UploadId=upload_id)
            raise


def open_store(cfg: Config) -> Store:
    return open_bucket(cfg, cfg.bucket, cfg.access_key_id, cfg.secret_access_key)


def open_bucket(cfg: Config, bucket: str, key_id: str | None, secret: str | None) -> Store:
    """A store for one bucket. With store = "file:/dir", the bucket is the folder /dir/<bucket>
    for publications buckets and /dir itself for the findings bucket, as before."""
    if cfg.store.startswith("file:"):
        root = Path(cfg.store[len("file:") :]).expanduser()
        return FileStore(root if bucket == cfg.bucket else root / bucket)
    if cfg.store != "r2":
        raise ValueError(f"unknown store {cfg.store!r}: use 'r2' or 'file:/path'")
    missing = [
        name
        for name, value in (
            ("account_id or endpoint", cfg.r2_endpoint),
            ("access_key_id", key_id),
            ("secret_access_key", secret),
        )
        if not value
    ]
    if missing:
        raise ValueError(
            "R2 settings missing: "
            + ", ".join(missing)
            + " (set them in ~/.config/afh-publishing/config.toml or AFH_PUBLISHING_* env vars)"
        )
    assert cfg.r2_endpoint and key_id and secret
    return R2Store(cfg.r2_endpoint, bucket, key_id, secret)
