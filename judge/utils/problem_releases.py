import hashlib
import json
import os
import shutil
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import boto3
from botocore.exceptions import ClientError
from django.conf import settings
from django.db import transaction
from django.utils import timezone as django_timezone

from judge.problem_authoring.types import AuthoringError


_MISSING_OBJECT = ('NoSuchKey', '404', 'NotFound')
_EXISTING_OBJECT = ('PreconditionFailed', '412')
_MAX_AUTO_RELEASE_ATTEMPTS = 3


def release_key(code, version):
    return f'releases/{code}/{version}'


def _require_r2_settings():
    required = ('R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_ENDPOINT_URL', 'R2_PROBLEMS_BUCKET')
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise RuntimeError(f'Missing R2 settings: {", ".join(missing)}')


def r2_client():
    """Build a boto3 S3-compatible client for the R2 problems bucket.

    Raises RuntimeError if the required environment variables are not set.
    """
    _require_r2_settings()
    return boto3.client(
        's3',
        endpoint_url=os.environ['R2_ENDPOINT_URL'],
        region_name='auto',
        aws_access_key_id=os.environ['R2_ACCESS_KEY_ID'].strip(),
        aws_secret_access_key=os.environ['R2_SECRET_ACCESS_KEY'].strip(),
    )


def _problems_bucket():
    return os.environ['R2_PROBLEMS_BUCKET']


def _version_number(version):
    if version.startswith('v'):
        try:
            return int(version[1:])
        except ValueError:
            pass
    return None


def _stored_release_versions(client, bucket, code):
    prefix = f'releases/{code}/'
    paginator = client.get_paginator('list_objects_v2')
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix, Delimiter='/'):
        for entry in page.get('CommonPrefixes', []):
            version = entry['Prefix'][len(prefix):].rstrip('/')
            if version:
                yield version


def build_release(source_dir, code, version):
    """Build a deterministic zip and manifest for a local problem directory."""
    source_dir = Path(source_dir).resolve()
    if not source_dir.is_dir():
        raise ValueError(f'Problem directory does not exist: {source_dir}')

    with tempfile.TemporaryDirectory() as temp_dir:
        package_path = Path(temp_dir) / 'package.zip'
        with zipfile.ZipFile(package_path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(source_dir.rglob('*')):
                if path.is_file():
                    archive.write(path, path.relative_to(source_dir).as_posix())

        digest = hashlib.sha256(package_path.read_bytes()).hexdigest()
        manifest = {
            'code': code,
            'version': version,
            'sha256': digest,
            'created_at': datetime.now(timezone.utc).isoformat(),
            'package': f'{release_key(code, version)}/package.zip',
        }
        return package_path.read_bytes(), json.dumps(manifest, sort_keys=True).encode(), manifest


def _read_release_object(client, bucket, key):
    try:
        return client.get_object(Bucket=bucket, Key=key)['Body']
    except ClientError as exc:
        if exc.response.get('Error', {}).get('Code') in _MISSING_OBJECT:
            return None
        raise


def _create_release_object(client, bucket, key, body, content_type):
    try:
        client.put_object(Bucket=bucket, Key=key, Body=body, ContentType=content_type, IfNoneMatch='*')
    except ClientError as exc:
        if exc.response.get('Error', {}).get('Code') in _EXISTING_OBJECT:
            return False
        raise
    return True


def _verify_stored_package(client, bucket, manifest, expected_size):
    body = _read_release_object(client, bucket, manifest['package'])
    if body is None:
        raise AuthoringError('release_conflict', 'Existing release package is unavailable.')
    digest = hashlib.sha256()
    size = 0
    with closing(body):
        for chunk in iter(lambda: body.read(65536), b''):
            size += len(chunk)
            if size > expected_size:
                raise AuthoringError('release_conflict', 'Existing release package exceeds expected size.')
            digest.update(chunk)
    if size != expected_size or digest.hexdigest() != manifest['sha256']:
        raise AuthoringError('release_conflict', 'Existing release package checksum does not match.')


def store_release(client, bucket, package, manifest_bytes, manifest):
    """Create the archive first and publish its manifest once both writers agree on the contents."""
    package_key = manifest['package']
    manifest_key = f"{release_key(manifest['code'], manifest['version'])}/manifest.json"
    existing = _read_release_object(client, bucket, manifest_key)
    if existing is None:
        if not _create_release_object(client, bucket, package_key, package, 'application/zip'):
            _verify_stored_package(client, bucket, manifest, len(package))
        if _create_release_object(client, bucket, manifest_key, manifest_bytes, 'application/json'):
            return manifest
        existing = _read_release_object(client, bucket, manifest_key)

    if existing is None:
        raise AuthoringError('release_conflict', 'Existing release manifest is unavailable.')
    try:
        with closing(existing):
            stored_manifest = json.load(existing)
    except ValueError as exc:
        raise AuthoringError('release_conflict', 'Existing release manifest is invalid.') from exc
    identity = ('sha256', 'code', 'version', 'package')
    if not isinstance(stored_manifest, dict) or any(
        stored_manifest.get(field) != manifest[field] for field in identity
    ):
        raise AuthoringError('release_conflict', 'Release contents differ from the prepared operation.')
    _verify_stored_package(client, bucket, manifest, len(package))
    return stored_manifest


def publish_problem_to_r2(code, version=None):
    """Upload local problem data to R2 and record release metadata on ProblemData.

    This creates a release or reuses matching stored contents,
    and points ProblemData at it. Call this any time
    local test data (including test case points) changes and the change
    needs to reach judges that grade from R2.
    """
    from judge.models import Problem, ProblemAuthoringState, ProblemData

    if ProblemAuthoringState.objects.filter(problem__code=code).exists():
        raise AuthoringError('authoring_owned', 'Use the shared data operation to synchronize this problem.')
    automatic = not version
    original_version = ''
    if automatic:
        original_version = (
            ProblemData.objects.filter(problem__code=code).values_list('r2_release_version', flat=True).first() or ''
        )
        version = f'v{(_version_number(original_version) or 0) + 1}'
    version_limit = ProblemData._meta.get_field('r2_release_version').max_length
    if len(version) > version_limit:
        raise AuthoringError('invalid_release_version', 'Release version exceeds the supported length.')
    source_dir = os.path.join(settings.DMOJ_PROBLEM_DATA_ROOT, code)
    package, manifest_bytes, manifest = build_release(source_dir, code, version)
    client = r2_client()
    bucket = _problems_bucket()
    for attempt in range(_MAX_AUTO_RELEASE_ATTEMPTS):
        try:
            manifest = store_release(client, bucket, package, manifest_bytes, manifest)
            break
        except AuthoringError as exc:
            if not automatic or exc.code != 'release_conflict' or attempt == _MAX_AUTO_RELEASE_ATTEMPTS - 1:
                raise
            occupied = (_version_number(name) or 0 for name in _stored_release_versions(client, bucket, code)
                        if len(name) <= version_limit)
            version = f'v{max(_version_number(version), max(occupied, default=0)) + 1}'
            if len(version) > version_limit:
                raise AuthoringError('invalid_release_version', 'No higher release version fits the supported length.')
            manifest.update(version=version, package=f'{release_key(code, version)}/package.zip')
            manifest_bytes = json.dumps(manifest, sort_keys=True).encode()

    with transaction.atomic():
        problem = Problem.objects.select_for_update().filter(code=code).first()
        if problem is not None:
            if ProblemAuthoringState.objects.filter(problem=problem).exists():
                raise AuthoringError('authoring_owned', 'A shared data operation superseded this release job.')
            data, _ = ProblemData.objects.get_or_create(problem=problem)
            if automatic and data.r2_release_version != original_version:
                active_release = (data.r2_release_version, data.r2_release_sha256, data.r2_release_key)
                if active_release == (version, manifest['sha256'], manifest['package']):
                    return manifest
                active_number = _version_number(data.r2_release_version)
                if active_number is None or active_number >= _version_number(version):
                    raise AuthoringError('release_superseded', 'Another release became active during publication.')
            data.r2_release_version = version
            data.r2_release_sha256 = manifest['sha256']
            data.r2_release_key = manifest['package']
            data.r2_released_at = django_timezone.now()
            data.save(update_fields=[
                'r2_release_version', 'r2_release_sha256', 'r2_release_key', 'r2_released_at',
            ])
    return manifest


def read_release_manifest(code, version):
    """Read (the "read" half) a release's manifest.json back from R2."""
    client = r2_client()
    bucket = _problems_bucket()
    key = f'{release_key(code, version)}/manifest.json'
    response = client.get_object(Bucket=bucket, Key=key)
    return json.loads(response['Body'].read())


def list_releases(code):
    """List every published release version for a problem, newest first.

    Returns a list of dicts: {'version', 'package_key', 'last_modified', 'size'}.
    """
    client = r2_client()
    bucket = _problems_bucket()
    releases = {
        version: {'version': version, 'package_key': f'{release_key(code, version)}/package.zip'}
        for version in _stored_release_versions(client, bucket, code)
    }
    # Fill in size/last_modified for the package object of each version found above.
    for info in releases.values():
        try:
            head = client.head_object(Bucket=bucket, Key=info['package_key'])
            info['last_modified'] = head['LastModified']
            info['size'] = head['ContentLength']
        except ClientError:
            info['last_modified'] = None
            info['size'] = None
    return sorted(releases.values(), key=lambda r: r['version'], reverse=True)


def delete_release(code, version):
    """Delete (the "delete" half) one specific release's objects from R2.

    If this is the release currently recorded on ProblemData, clears those
    fields so the problem is no longer considered published until a new
    release is published.
    """
    from judge.models import ProblemData

    client = r2_client()
    bucket = _problems_bucket()
    prefix = release_key(code, version)
    keys = [f'{prefix}/package.zip', f'{prefix}/manifest.json']
    client.delete_objects(Bucket=bucket, Delete={'Objects': [{'Key': key} for key in keys]})

    data = ProblemData.objects.filter(problem__code=code, r2_release_version=version).first()
    if data is not None:
        data.r2_release_version = ''
        data.r2_release_sha256 = ''
        data.r2_release_key = ''
        data.r2_released_at = None
        data.save(update_fields=[
            'r2_release_version', 'r2_release_sha256', 'r2_release_key', 'r2_released_at',
        ])


def purge_releases(code):
    """Delete every published release for a problem (used when a problem is deleted)."""
    client = r2_client()
    bucket = _problems_bucket()
    prefix = f'releases/{code}/'
    paginator = client.get_paginator('list_objects_v2')
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        objects = [{'Key': obj['Key']} for obj in page.get('Contents', [])]
        if objects:
            client.delete_objects(Bucket=bucket, Delete={'Objects': objects})


def verify_sha256(path, expected):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest() == expected


def activate_release(package_path, target_dir, code):
    """Extract a verified package and atomically replace the active problem."""
    target_dir = Path(target_dir)
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(prefix=f'.{code}.', dir=target_dir.parent))
    try:
        with zipfile.ZipFile(package_path) as archive:
            staging_root = staging_dir.resolve()
            for member in archive.infolist():
                destination = (staging_root / member.filename).resolve()
                if os.path.commonpath((staging_root, destination)) != str(staging_root):
                    raise ValueError(f'Unsafe path in release package: {member.filename}')
            archive.extractall(staging_dir)
        active_dir = target_dir.parent / f'.{code}.active'
        previous_dir = target_dir.parent / f'.{code}.previous'
        if active_dir.exists():
            shutil.rmtree(active_dir)
        staging_dir.rename(active_dir)
        if target_dir.exists():
            if previous_dir.exists():
                shutil.rmtree(previous_dir)
            target_dir.rename(previous_dir)
        active_dir.rename(target_dir)
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
