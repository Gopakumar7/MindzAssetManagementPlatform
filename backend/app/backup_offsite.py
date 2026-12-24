from __future__ import annotations

from abc import ABC, abstractmethod
import base64
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import struct
import tempfile
from typing import Any
from urllib.parse import quote, urlencode, urlparse
import xml.etree.ElementTree as ET

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import httpx

from app.backup_service import (
    BackupError,
    RestoreError,
    RestoreVerificationResult,
    _ensure_restrictive_permissions,
    _sanitize_error,
    compute_sha256,
    run_disposable_restore_verification,
    verify_backup_integrity,
)

ENVELOPE_MAGIC = b'MZBK'
ENVELOPE_VERSION = 1
GCM_NONCE_BYTES = 12
REMOTE_BACKUP_NAME_PATTERN = re.compile(r'mindzen_[a-zA-Z0-9_-]+_\d{8}T\d{6}Z_[a-f0-9]{8}\.dump\.enc$')


class BackupEncryptionError(BackupError):
    """Raised on encryption/decryption key, format, or authentication-tag failure."""


class RemoteBackupError(BackupError):
    """Base error for remote off-site backup storage operations."""


class RemoteAuthError(RemoteBackupError):
    """Raised when remote credentials are invalid or permissions are insufficient."""


class RemoteNotFoundError(RemoteBackupError):
    """Raised when a remote object does not exist."""


class RemoteObjectExistsError(RemoteBackupError):
    """Raised when attempting to overwrite an existing remote backup object."""


class RemoteNetworkError(RemoteBackupError):
    """Raised on remote network, DNS, TLS, or timeout failures."""


@dataclass(frozen=True)
class EncryptedBackupMetadata:
    state: str
    archive_filename: str
    encrypted_filename: str
    algorithm: str
    key_id: str | None
    plaintext_sha256: str
    encrypted_sha256: str
    plaintext_size_bytes: int
    encrypted_size_bytes: int
    encrypted_at_utc: str


@dataclass(frozen=True)
class RemoteObjectInfo:
    key: str
    size_bytes: int
    etag: str | None
    last_modified: datetime | None
    metadata: dict[str, str]


@dataclass(frozen=True)
class RemoteUploadVerificationResult:
    state: str
    remote_key: str
    archive_filename: str
    plaintext_sha256: str
    encrypted_sha256: str
    remote_size_bytes: int
    remote_storage_assurance: str
    verified_at_utc: str


@dataclass(frozen=True)
class RemoteRestoreVerificationResult:
    state: str
    remote_key: str
    decrypted_sha256: str
    restore_result: RestoreVerificationResult
    passed: bool


# ---------------------------------------------------------------------------
# Client-side AES-256-GCM Authenticated Encryption
# ---------------------------------------------------------------------------

def parse_encryption_key(raw_key: str | None) -> bytes:
    """Decode a 256-bit encryption key from base64url/base64 or 64-char hex."""
    if not raw_key or not raw_key.strip():
        raise BackupEncryptionError('Encryption key is required.')
    candidate = raw_key.strip()
    if len(candidate) == 64:
        try:
            key_bytes = bytes.fromhex(candidate)
            if len(key_bytes) == 32:
                return key_bytes
        except ValueError:
            pass
    try:
        padded = candidate + '=' * (-len(candidate) % 4)
        key_bytes = base64.urlsafe_b64decode(padded.encode('ascii'))
        if len(key_bytes) == 32:
            return key_bytes
    except Exception:
        pass
    raise BackupEncryptionError('Encryption key must decode to exactly 32 bytes (256-bit AES key).')


def encrypt_backup_file(
    source_path: Path,
    dest_path: Path,
    *,
    raw_key: str,
    key_id: str | None = None,
) -> EncryptedBackupMetadata:
    """Encrypt a local backup archive with AES-256-GCM using a fresh 96-bit CSPRNG nonce.

    Envelope format:
      [4B magic 'MZBK'][1B version=1][12B nonce][4B aad_len][aad_json][ciphertext + 16B GCM tag]
    """
    if not source_path.exists() or not source_path.is_file():
        raise BackupEncryptionError(f'Source backup file not found: {source_path.name}')
    key_bytes = parse_encryption_key(raw_key)
    plaintext = source_path.read_bytes()
    if not plaintext:
        raise BackupEncryptionError(f'Source backup file is empty: {source_path.name}')

    plaintext_sha256 = hashlib.sha256(plaintext).hexdigest()
    nonce = os.urandom(GCM_NONCE_BYTES)
    aad_dict: dict[str, Any] = {
        'v': ENVELOPE_VERSION,
        'alg': 'AES-256-GCM',
        'archive': source_path.name,
        'plaintext_sha256': plaintext_sha256,
    }
    if key_id:
        aad_dict['key_id'] = key_id
    aad_bytes = json.dumps(aad_dict, sort_keys=True, separators=(',', ':')).encode('utf-8')

    aesgcm = AESGCM(key_bytes)
    ciphertext = aesgcm.encrypt(nonce, plaintext, aad_bytes)
    envelope = (
        ENVELOPE_MAGIC
        + bytes([ENVELOPE_VERSION])
        + nonce
        + struct.pack('>I', len(aad_bytes))
        + aad_bytes
        + ciphertext
    )

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.parent / f'.{dest_path.name}.tmp'
    try:
        tmp_path.write_bytes(envelope)
        _ensure_restrictive_permissions(tmp_path, is_dir=False)
        tmp_path.replace(dest_path)
        _ensure_restrictive_permissions(dest_path, is_dir=False)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return EncryptedBackupMetadata(
        state='backup_encrypted',
        archive_filename=source_path.name,
        encrypted_filename=dest_path.name,
        algorithm='AES-256-GCM',
        key_id=key_id,
        plaintext_sha256=plaintext_sha256,
        encrypted_sha256=compute_sha256(dest_path),
        plaintext_size_bytes=len(plaintext),
        encrypted_size_bytes=len(envelope),
        encrypted_at_utc=datetime.now(timezone.utc).isoformat(),
    )


def decrypt_backup_file(
    encrypted_path: Path,
    dest_path: Path,
    *,
    raw_key: str,
    expected_plaintext_sha256: str | None = None,
) -> dict[str, Any]:
    """Decrypt and authenticate an AES-256-GCM backup envelope, verifying plaintext SHA-256."""
    if not encrypted_path.exists() or not encrypted_path.is_file():
        raise BackupEncryptionError(f'Encrypted backup file not found: {encrypted_path.name}')
    key_bytes = parse_encryption_key(raw_key)
    data = encrypted_path.read_bytes()

    min_len = 4 + 1 + GCM_NONCE_BYTES + 4 + 16
    if len(data) < min_len or data[:4] != ENVELOPE_MAGIC:
        raise BackupEncryptionError('Invalid or corrupted encrypted backup envelope header.')
    version = data[4]
    if version != ENVELOPE_VERSION:
        raise BackupEncryptionError(f'Unsupported encrypted backup envelope version: {version}.')

    nonce = data[5 : 5 + GCM_NONCE_BYTES]
    aad_len = struct.unpack('>I', data[5 + GCM_NONCE_BYTES : 9 + GCM_NONCE_BYTES])[0]
    aad_start = 9 + GCM_NONCE_BYTES
    aad_end = aad_start + aad_len
    if aad_end >= len(data):
        raise BackupEncryptionError('Corrupted encrypted backup envelope: invalid AAD length.')

    aad_bytes = data[aad_start:aad_end]
    ciphertext = data[aad_end:]
    try:
        aad_dict = json.loads(aad_bytes.decode('utf-8'))
    except Exception as exc:
        raise BackupEncryptionError('Corrupted encrypted backup envelope: unreadable AAD metadata.') from exc

    aesgcm = AESGCM(key_bytes)
    try:
        plaintext = aesgcm.decrypt(nonce, ciphertext, aad_bytes)
    except InvalidTag as exc:
        raise BackupEncryptionError(
            'Decryption failed: incorrect encryption key or corrupted/tampered encrypted backup.'
        ) from exc

    actual_sha256 = hashlib.sha256(plaintext).hexdigest()
    recorded_sha256 = aad_dict.get('plaintext_sha256')
    if recorded_sha256 and actual_sha256.casefold() != str(recorded_sha256).casefold():
        raise BackupEncryptionError('Decrypted backup checksum mismatch against authenticated envelope AAD.')
    if expected_plaintext_sha256 and actual_sha256.casefold() != expected_plaintext_sha256.casefold():
        raise BackupEncryptionError('Decrypted backup checksum mismatch against expected plaintext SHA-256.')

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.parent / f'.{dest_path.name}.tmp'
    try:
        tmp_path.write_bytes(plaintext)
        _ensure_restrictive_permissions(tmp_path, is_dir=False)
        tmp_path.replace(dest_path)
        _ensure_restrictive_permissions(dest_path, is_dir=False)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return {
        'archive_filename': aad_dict.get('archive', dest_path.name),
        'plaintext_sha256': actual_sha256,
        'plaintext_size_bytes': len(plaintext),
        'key_id': aad_dict.get('key_id'),
    }


# ---------------------------------------------------------------------------
# Provider-Neutral Remote Storage Interface & S3-Compatible Implementation
# ---------------------------------------------------------------------------

class RemoteBackupStore(ABC):
    """Provider-neutral remote backup storage interface."""

    @abstractmethod
    def exists(self, key: str) -> bool:
        ...

    @abstractmethod
    def upload(
        self,
        key: str,
        file_path: Path,
        *,
        metadata: dict[str, str] | None = None,
        allow_overwrite: bool = False,
    ) -> RemoteObjectInfo:
        ...

    @abstractmethod
    def head(self, key: str) -> RemoteObjectInfo:
        ...

    @abstractmethod
    def download(self, key: str, dest_path: Path) -> RemoteObjectInfo:
        ...

    @abstractmethod
    def list_objects(self, prefix: str) -> list[RemoteObjectInfo]:
        ...

    @abstractmethod
    def delete(self, key: str) -> None:
        ...


def _sigv4_sign(
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    payload_sha256: str,
    access_key: str,
    secret_key: str,
    region: str,
    service: str = 's3',
    now_utc: datetime | None = None,
) -> dict[str, str]:
    now = now_utc or datetime.now(timezone.utc)
    amz_date = now.strftime('%Y%m%dT%H%M%SZ')
    date_stamp = now.strftime('%Y%m%d')

    parsed = urlparse(url)
    canonical_uri = quote(parsed.path or '/', safe='/-_.~')
    query_pairs: list[tuple[str, str]] = []
    if parsed.query:
        for part in parsed.query.split('&'):
            if '=' in part:
                k, v = part.split('=', 1)
                query_pairs.append((k, v))
            elif part:
                query_pairs.append((part, ''))
    query_pairs.sort()
    canonical_querystring = '&'.join(f'{k}={v}' for k, v in query_pairs)

    signed_headers_map = {k.lower(): ' '.join(v.strip().split()) for k, v in headers.items()}
    signed_headers_map['host'] = parsed.netloc
    signed_headers_map['x-amz-content-sha256'] = payload_sha256
    signed_headers_map['x-amz-date'] = amz_date

    sorted_keys = sorted(signed_headers_map.keys())
    canonical_headers = ''.join(f'{k}:{signed_headers_map[k]}\n' for k in sorted_keys)
    signed_headers_str = ';'.join(sorted_keys)

    canonical_request = '\n'.join([
        method.upper(),
        canonical_uri,
        canonical_querystring,
        canonical_headers,
        signed_headers_str,
        payload_sha256,
    ])
    credential_scope = f'{date_stamp}/{region}/{service}/aws4_request'
    string_to_sign = '\n'.join([
        'AWS4-HMAC-SHA256',
        amz_date,
        credential_scope,
        hashlib.sha256(canonical_request.encode('utf-8')).hexdigest(),
    ])

    def _sign(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode('utf-8'), hashlib.sha256).digest()

    k_date = _sign(('AWS4' + secret_key).encode('utf-8'), date_stamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    k_signing = _sign(k_service, 'aws4_request')
    signature = hmac.new(k_signing, string_to_sign.encode('utf-8'), hashlib.sha256).hexdigest()

    out = dict(headers)
    out['x-amz-date'] = amz_date
    out['x-amz-content-sha256'] = payload_sha256
    out['Authorization'] = (
        f'AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, '
        f'SignedHeaders={signed_headers_str}, Signature={signature}'
    )
    return out


class S3CompatibleBackupStore(RemoteBackupStore):
    """Lightweight S3-compatible (MinIO, Ceph RGW, Wasabi, AWS S3) object store client using httpx + SigV4."""

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str = 'us-east-1',
        timeout_seconds: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.endpoint = endpoint.rstrip('/')
        self.bucket = bucket.strip()
        self._access_key = access_key
        self._secret_key = secret_key
        self.region = region
        self.timeout_seconds = timeout_seconds
        self._http_client = http_client

    def _scrub(self, text_msg: str) -> str:
        msg = _sanitize_error(text_msg)
        for secret in (self._access_key, self._secret_key):
            if secret and len(secret) >= 4:
                msg = msg.replace(secret, '[REDACTED]')
        return msg

    def _object_url(self, key: str) -> str:
        clean_key = key.lstrip('/')
        return f'{self.endpoint}/{self.bucket}/{clean_key}'

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        content: bytes = b'',
    ) -> httpx.Response:
        payload_hash = hashlib.sha256(content).hexdigest()
        signed_headers = _sigv4_sign(
            method=method,
            url=url,
            headers=headers or {},
            payload_sha256=payload_hash,
            access_key=self._access_key,
            secret_key=self._secret_key,
            region=self.region,
        )
        try:
            if self._http_client is not None:
                resp = self._http_client.request(
                    method, url, headers=signed_headers, content=content, timeout=self.timeout_seconds
                )
            else:
                with httpx.Client(timeout=self.timeout_seconds) as client:
                    resp = client.request(method, url, headers=signed_headers, content=content)
        except httpx.TimeoutException as exc:
            raise RemoteNetworkError(f'Remote backup storage timed out after {self.timeout_seconds}s.') from exc
        except httpx.HTTPError as exc:
            raise RemoteNetworkError(f'Remote backup storage network error: {self._scrub(str(exc))}') from exc

        if resp.status_code in {401, 403}:
            raise RemoteAuthError(
                f'Remote backup storage rejected credentials or permissions (HTTP {resp.status_code}).'
            )
        return resp

    def _parse_head_info(self, key: str, headers: httpx.Headers) -> RemoteObjectInfo:
        meta = {
            k[len('x-amz-meta-'):].lower(): v
            for k, v in headers.items()
            if k.lower().startswith('x-amz-meta-')
        }
        size = int(headers.get('content-length', '0') or '0')
        etag = headers.get('etag', '').strip('"') or None
        last_mod_raw = headers.get('last-modified')
        last_mod: datetime | None = None
        if last_mod_raw:
            try:
                from email.utils import parsedate_to_datetime
                last_mod = parsedate_to_datetime(last_mod_raw)
                if last_mod.tzinfo is None:
                    last_mod = last_mod.replace(tzinfo=timezone.utc)
            except Exception:
                last_mod = None
        return RemoteObjectInfo(
            key=key.lstrip('/'),
            size_bytes=size,
            etag=etag,
            last_modified=last_mod,
            metadata=meta,
        )

    def exists(self, key: str) -> bool:
        resp = self._request('HEAD', self._object_url(key))
        if resp.status_code == 200:
            return True
        if resp.status_code == 404:
            return False
        raise RemoteBackupError(f'Unexpected status checking remote object existence: HTTP {resp.status_code}')

    def head(self, key: str) -> RemoteObjectInfo:
        resp = self._request('HEAD', self._object_url(key))
        if resp.status_code == 404:
            raise RemoteNotFoundError(f'Remote backup object not found: {key}')
        if resp.status_code != 200:
            raise RemoteBackupError(f'Failed to retrieve remote object metadata: HTTP {resp.status_code}')
        return self._parse_head_info(key, resp.headers)

    def upload(
        self,
        key: str,
        file_path: Path,
        *,
        metadata: dict[str, str] | None = None,
        allow_overwrite: bool = False,
    ) -> RemoteObjectInfo:
        if not allow_overwrite and self.exists(key):
            raise RemoteObjectExistsError(f'Refusing to overwrite existing remote backup object: {key}')
        content = file_path.read_bytes()
        headers: dict[str, str] = {'Content-Type': 'application/octet-stream'}
        for meta_k, meta_v in (metadata or {}).items():
            headers[f'x-amz-meta-{meta_k.lower()}'] = str(meta_v)

        resp = self._request('PUT', self._object_url(key), headers=headers, content=content)
        if resp.status_code not in {200, 201}:
            raise RemoteBackupError(
                f'Remote backup upload failed (HTTP {resp.status_code}): {self._scrub(resp.text[:300])}'
            )
        return self.head(key)

    def download(self, key: str, dest_path: Path) -> RemoteObjectInfo:
        resp = self._request('GET', self._object_url(key))
        if resp.status_code == 404:
            raise RemoteNotFoundError(f'Remote backup object not found: {key}')
        if resp.status_code != 200:
            raise RemoteBackupError(
                f'Remote backup download failed (HTTP {resp.status_code}): {self._scrub(resp.text[:300])}'
            )
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest_path.parent / f'.{dest_path.name}.tmp'
        try:
            tmp_path.write_bytes(resp.content)
            _ensure_restrictive_permissions(tmp_path, is_dir=False)
            tmp_path.replace(dest_path)
            _ensure_restrictive_permissions(dest_path, is_dir=False)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        return self._parse_head_info(key, resp.headers)

    def list_objects(self, prefix: str) -> list[RemoteObjectInfo]:
        query = urlencode({'list-type': '2', 'prefix': prefix.lstrip('/')})
        url = f'{self.endpoint}/{self.bucket}?{query}'
        resp = self._request('GET', url)
        if resp.status_code != 200:
            raise RemoteBackupError(f'Failed to list remote backup objects: HTTP {resp.status_code}')

        root = ET.fromstring(resp.text)
        ns = ''
        if root.tag.startswith('{'):
            ns = root.tag.split('}')[0] + '}'

        objects: list[RemoteObjectInfo] = []
        for item in root.findall(f'{ns}Contents'):
            key_el = item.find(f'{ns}Key')
            size_el = item.find(f'{ns}Size')
            etag_el = item.find(f'{ns}ETag')
            mod_el = item.find(f'{ns}LastModified')
            if key_el is None or not key_el.text:
                continue
            last_mod: datetime | None = None
            if mod_el is not None and mod_el.text:
                try:
                    last_mod = datetime.fromisoformat(mod_el.text.replace('Z', '+00:00'))
                except ValueError:
                    last_mod = None
            objects.append(
                RemoteObjectInfo(
                    key=key_el.text,
                    size_bytes=int(size_el.text) if size_el is not None and size_el.text else 0,
                    etag=(etag_el.text or '').strip('"') if etag_el is not None else None,
                    last_modified=last_mod,
                    metadata={},
                )
            )
        return objects

    def delete(self, key: str) -> None:
        resp = self._request('DELETE', self._object_url(key))
        if resp.status_code not in {200, 204}:
            raise RemoteBackupError(f'Failed to delete remote object {key}: HTTP {resp.status_code}')


# ---------------------------------------------------------------------------
# End-to-End Off-site Upload Verification, Remote Restore Verification & Retention
# ---------------------------------------------------------------------------

def build_remote_object_key(prefix: str, archive_filename: str) -> str:
    clean_prefix = prefix.strip().strip('/')
    enc_name = f'{archive_filename}.enc' if not archive_filename.endswith('.enc') else archive_filename
    return f'{clean_prefix}/{enc_name}' if clean_prefix else enc_name


def upload_and_verify_remote_backup(
    *,
    local_backup_path: Path,
    store: RemoteBackupStore,
    remote_prefix: str,
    encryption_key: str,
    key_id: str | None = None,
    docker_container: str | None = None,
) -> RemoteUploadVerificationResult:
    """Encrypt a verified local backup, upload off-site, download, decrypt, and verify PG archive integrity.

    Never reports `remote_integrity_verified` until remote download, decryption,
    checksum comparison, and `pg_restore --list` all pass.
    """
    local_check = verify_backup_integrity(local_backup_path, docker_container=docker_container)
    remote_key = build_remote_object_key(remote_prefix, local_backup_path.name)

    with tempfile.TemporaryDirectory(prefix='mindzen_offsite_verify_') as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        _ensure_restrictive_permissions(tmp_dir, is_dir=True)

        # 1. Encrypt locally before upload (backup_encrypted)
        enc_local = tmp_dir / f'{local_backup_path.name}.enc'
        enc_meta = encrypt_backup_file(local_backup_path, enc_local, raw_key=encryption_key, key_id=key_id)

        # 2. Upload without overwriting existing objects (backup_uploaded)
        remote_meta_headers = {
            'mindzen-archive': local_backup_path.name,
            'mindzen-alg': enc_meta.algorithm,
            'mindzen-plaintext-sha256': enc_meta.plaintext_sha256,
            'mindzen-encrypted-sha256': enc_meta.encrypted_sha256,
        }
        if key_id:
            remote_meta_headers['mindzen-key-id'] = key_id

        store.upload(remote_key, enc_local, metadata=remote_meta_headers, allow_overwrite=False)

        # 3. Verify remote existence, size, and metadata
        if not store.exists(remote_key):
            raise RemoteBackupError(f'Remote object missing immediately after upload: {remote_key}')
        head_info = store.head(remote_key)
        if head_info.size_bytes != enc_meta.encrypted_size_bytes:
            raise RemoteBackupError(
                f'Remote object size mismatch: expected {enc_meta.encrypted_size_bytes}, got {head_info.size_bytes}'
            )
        recorded_enc_sha = head_info.metadata.get('mindzen-encrypted-sha256')
        if recorded_enc_sha and recorded_enc_sha.casefold() != enc_meta.encrypted_sha256.casefold():
            raise RemoteBackupError('Remote object metadata encrypted SHA-256 mismatch.')

        # 4. Download into isolated workspace, verify encrypted SHA-256, decrypt, and verify PG archive TOC
        downloaded_enc = tmp_dir / f'downloaded_{local_backup_path.name}.enc'
        store.download(remote_key, downloaded_enc)
        downloaded_sha = compute_sha256(downloaded_enc)
        if downloaded_sha.casefold() != enc_meta.encrypted_sha256.casefold():
            raise RemoteBackupError('Downloaded remote object SHA-256 mismatch: object may be corrupted.')

        decrypted_local = tmp_dir / f'decrypted_{local_backup_path.name}'
        decrypt_backup_file(
            downloaded_enc,
            decrypted_local,
            raw_key=encryption_key,
            expected_plaintext_sha256=local_check['sha256'],
        )
        verify_backup_integrity(
            decrypted_local,
            expected_sha256=local_check['sha256'],
            docker_container=docker_container,
        )

    return RemoteUploadVerificationResult(
        state='remote_integrity_verified',
        remote_key=remote_key,
        archive_filename=local_backup_path.name,
        plaintext_sha256=local_check['sha256'],
        encrypted_sha256=enc_meta.encrypted_sha256,
        remote_size_bytes=head_info.size_bytes,
        remote_storage_assurance='unverified_provider_dependent_not_assumed_worm',
        verified_at_utc=datetime.now(timezone.utc).isoformat(),
    )


def run_remote_restore_verification(
    *,
    store: RemoteBackupStore,
    remote_key: str,
    encryption_key: str,
    expected_fingerprint: dict[str, Any] | None = None,
    expected_alembic_revision: str | None = None,
    postgres_image: str = 'postgres:16-alpine',
) -> RemoteRestoreVerificationResult:
    """Download an encrypted remote backup, verify & decrypt, restore into disposable PG16, and verify DB."""
    head_info = store.head(remote_key)
    expected_enc_sha = head_info.metadata.get('mindzen-encrypted-sha256')
    expected_plain_sha = head_info.metadata.get('mindzen-plaintext-sha256')

    with tempfile.TemporaryDirectory(prefix='mindzen_remote_restore_') as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        _ensure_restrictive_permissions(tmp_dir, is_dir=True)

        enc_path = tmp_dir / Path(remote_key).name
        store.download(remote_key, enc_path)

        actual_enc_sha = compute_sha256(enc_path)
        if expected_enc_sha and actual_enc_sha.casefold() != expected_enc_sha.casefold():
            raise RestoreError('Remote encrypted backup SHA-256 mismatch after download.')

        archive_name = head_info.metadata.get('mindzen-archive') or Path(remote_key).name.removesuffix('.enc')
        decrypted_path = tmp_dir / archive_name
        dec_info = decrypt_backup_file(
            enc_path,
            decrypted_path,
            raw_key=encryption_key,
            expected_plaintext_sha256=expected_plain_sha,
        )

        # Full disposable PG16 restore + structural/tenant/sequence/ORM verification + teardown
        restore_result = run_disposable_restore_verification(
            backup_path=decrypted_path,
            expected_fingerprint=expected_fingerprint,
            expected_alembic_revision=expected_alembic_revision,
            postgres_image=postgres_image,
        )

    passed = restore_result.passed
    return RemoteRestoreVerificationResult(
        state='remote_restore_verified' if passed else 'remote_restore_failed',
        remote_key=remote_key,
        decrypted_sha256=dec_info['plaintext_sha256'],
        restore_result=restore_result,
        passed=passed,
    )


def apply_remote_retention_policy(
    *,
    store: RemoteBackupStore,
    prefix: str,
    retention_count: int = 30,
    retention_days: int = 90,
    delete_enabled: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Safely evaluate or prune remote MindZen encrypted backups.

    Remote deletion is DISABLED by default (`delete_enabled=False`) and never deletes
    local files or the last remaining known-good remote backup.
    """
    if retention_count < 1:
        raise RemoteBackupError('retention_count must be at least 1.')

    objects = [
        obj for obj in store.list_objects(prefix)
        if REMOTE_BACKUP_NAME_PATTERN.search(obj.key)
    ]
    objects.sort(
        key=lambda o: (
            o.last_modified or datetime.min.replace(tzinfo=timezone.utc),
            o.key,
        ),
        reverse=True,
    )

    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    kept: list[str] = []
    candidates_for_delete: list[str] = []

    for idx, obj in enumerate(objects):
        # Always preserve the newest remote backup regardless of age
        if idx == 0:
            kept.append(obj.key)
            continue
        over_count = len(kept) >= retention_count
        over_age = obj.last_modified is not None and obj.last_modified < cutoff
        if over_count or over_age:
            candidates_for_delete.append(obj.key)
        else:
            kept.append(obj.key)

    actually_deleted: list[str] = []
    effective_dry_run = dry_run or (not delete_enabled)
    if not effective_dry_run:
        for key in candidates_for_delete:
            store.delete(key)
            actually_deleted.append(key)

    return {
        'kept': kept,
        'eligible_for_deletion': candidates_for_delete,
        'deleted': actually_deleted,
        'delete_enabled': delete_enabled,
        'dry_run': effective_dry_run,
        'remote_storage_assurance': 'unverified_provider_dependent_not_assumed_worm',
    }
