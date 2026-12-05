"""R2Store against botocore's stubbed S3 client: the paths production uses and the folder
store can't show (conditional-write failures, missing keys, big server-side copies)."""

from __future__ import annotations

import io
from typing import Any

import pytest
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber

from afh_publishing.store import PreconditionFailed, R2Store


@pytest.fixture
def r2() -> R2Store:
    return R2Store("https://example.r2.cloudflarestorage.com", "bucket", "key", "secret")


def body(data: bytes) -> StreamingBody:
    return StreamingBody(io.BytesIO(data), len(data))


def test_conditional_write_that_loses_raises_precondition_failed(r2: R2Store) -> None:
    with Stubber(r2.client) as s:
        s.add_client_error(
            "put_object", service_error_code="PreconditionFailed", http_status_code=412
        )
        with pytest.raises(PreconditionFailed):
            r2.put_bytes("a/_release.json", b"{}", "application/json", if_none_match=True)
        s.add_response(
            "put_object",
            {"ETag": '"e1"'},
            {
                "Bucket": "bucket",
                "Key": "a/x",
                "Body": b"x",
                "ContentType": "text/plain",
                "Metadata": {},
                "IfMatch": '"e0"',
            },
        )
        assert r2.put_bytes("a/x", b"x", "text/plain", if_match='"e0"') == '"e1"'


def test_missing_keys_are_none_and_head_reports_content_type(r2: R2Store) -> None:
    with Stubber(r2.client) as s:
        s.add_client_error("get_object", service_error_code="NoSuchKey", http_status_code=404)
        assert r2.get("nope") is None
        s.add_client_error("head_object", service_error_code="404", http_status_code=404)
        assert r2.head("nope") is None
        s.add_response(
            "head_object",
            {
                "ContentLength": 3,
                "ETag": '"e"',
                "Metadata": {"sha256": "abc"},
                "ContentType": "text/csv; charset=utf-8",
            },
        )
        info = r2.head("t.csv")
        assert info is not None and info.content_type == "text/csv; charset=utf-8"
        assert info.metadata == {"sha256": "abc"}


def test_sha256_streams_the_object(r2: R2Store) -> None:
    import hashlib

    with Stubber(r2.client) as s:
        s.add_response("get_object", {"Body": body(b"hello" * 1000)})
        assert r2.sha256("x") == hashlib.sha256(b"hello" * 1000).hexdigest()
        s.add_client_error("get_object", service_error_code="NoSuchKey", http_status_code=404)
        assert r2.sha256("gone") is None


def test_small_copy_is_one_request_and_big_copy_goes_in_parts(r2: R2Store) -> None:
    src = R2Store("https://example.r2.cloudflarestorage.com", "staging", "key", "secret")
    with Stubber(r2.client) as s:
        s.add_response(
            "copy_object",
            {},
            {
                "Bucket": "bucket",
                "Key": "k",
                "CopySource": {"Bucket": "staging", "Key": "k"},
                "ContentType": "text/plain",
                "Metadata": {"sha256": "x"},
                "MetadataDirective": "REPLACE",
            },
        )
        r2.copy_in(src, "k", "text/plain", {"sha256": "x"}, 10)

        gib = 1024**3
        size = 5 * gib + 1  # 6 parts: five of 1 GiB, one of 1 byte
        s.add_response(
            "create_multipart_upload",
            {"UploadId": "u"},
            {
                "Bucket": "bucket",
                "Key": "big",
                "ContentType": "application/gzip",
                "Metadata": {"sha256": "y"},
            },
        )
        ranges: list[Any] = []
        for n in range(1, 7):
            start = (n - 1) * gib
            end = min(start + gib, size) - 1
            ranges.append(f"bytes={start}-{end}")
            s.add_response(
                "upload_part_copy",
                {"CopyPartResult": {"ETag": f'"p{n}"'}},
                {
                    "Bucket": "bucket",
                    "Key": "big",
                    "UploadId": "u",
                    "PartNumber": n,
                    "CopySource": {"Bucket": "staging", "Key": "big"},
                    "CopySourceRange": f"bytes={start}-{end}",
                },
            )
        s.add_response(
            "complete_multipart_upload",
            {},
            {
                "Bucket": "bucket",
                "Key": "big",
                "UploadId": "u",
                "MultipartUpload": ANY,
            },
        )
        r2.copy_in(src, "big", "application/gzip", {"sha256": "y"}, size)
        s.assert_no_pending_responses()
    assert ranges[-1] == f"bytes={5 * gib}-{5 * gib}"
