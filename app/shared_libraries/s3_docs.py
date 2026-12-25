"""Store and fetch loan application documents in S3.

The user still sends the PDF with their message. The before-agent callback
uploads it here and keeps only the S3 key in session state; the extraction
agent downloads it when it needs it. Encryption comes from the bucket's
default (SSE-KMS), so nothing here handles keys.
"""

import asyncio
import os

import boto3

from app.shared_libraries.logging_config import get_logger

logger = get_logger(__name__)


def docs_bucket() -> str:
    """Bucket name from DOCS_BUCKET, or "" if S3 storage is not configured."""
    return os.getenv("DOCS_BUCKET", "")


def _client():
    # Region and credentials come from AWS_REGION / AWS_PROFILE locally,
    # and from the runtime role when deployed.
    return boto3.client("s3", region_name=os.getenv("AWS_REGION", "ap-southeast-2"))


def document_key(loan_request_id: str, filename: str) -> str:
    return f"loans/{loan_request_id}/{filename}"


async def upload_document(key: str, data: bytes, mime_type: str) -> None:
    def _put():
        _client().put_object(
            Bucket=docs_bucket(), Key=key, Body=data, ContentType=mime_type
        )

    await asyncio.to_thread(_put)
    logger.info(f"Uploaded document to s3://{docs_bucket()}/{key} ({len(data)} bytes)")


async def download_document(key: str) -> bytes:
    def _get():
        return _client().get_object(Bucket=docs_bucket(), Key=key)["Body"].read()

    data = await asyncio.to_thread(_get)
    logger.info(f"Downloaded document from s3://{docs_bucket()}/{key} ({len(data)} bytes)")
    return data
