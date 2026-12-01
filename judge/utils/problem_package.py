"""Bounded reader for Markdown problem packages; never extracts uploaded paths."""
import hashlib
import re
import stat
import zipfile
from pathlib import PurePosixPath

from judge.utils.problem_manifest import CHECKER_NAME, MANIFEST_NAME, ManifestError, load_manifest, \
    statement_warnings, validate_manifest


class PackageValidationError(ValueError):
    pass


def _apply_manifest(result, text, order):
    """Validate manifest.json and merge it into ``result`` (manifest > statement.md regex)."""
    test_files = {name + suffix for name in order for suffix in ('.in', '.out')}
    try:
        checked = validate_manifest(load_manifest(text[MANIFEST_NAME]), test_files=test_files,
                                    has_checker_file=CHECKER_NAME in text)
    except ManifestError as exc:
        raise PackageValidationError(str(exc)) from exc
    manifest = checked['manifest']
    result['warnings'] = statement_warnings(manifest, name=result['name'], time_limit=result['time_limit'],
                                            memory_mb=result['memory_mb'])
    if 'name' in manifest:
        result['name'] = manifest['name']
    if 'time_limit' in manifest:
        result['time_limit'] = manifest['time_limit']
    if 'memory_limit' in manifest:
        result['memory_mb'] = manifest['memory_limit']
    cases = checked['cases']
    if cases is None:
        cases = [{'type': 'C', 'in': name + '.in', 'out': name + '.out', 'points': 1, 'pretest': False}
                 for name in order]
    else:
        result['tests'] = [(case['in'], case['out']) for case in cases if case['type'] == 'C']
    result.update(package_manifest=manifest, origin=checked['origin'], cases=cases, checker=checked['checker'])


def inspect_package(stream, upload_limit=100 * 1024**2, expanded_limit=1024**3):
    stream.seek(0, 2)
    if stream.tell() > upload_limit:
        raise PackageValidationError('ZIP exceeds upload limit.')
    stream.seek(0)
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(65536), b''):
        digest.update(chunk)
    stream.seek(0)
    try:
        with zipfile.ZipFile(stream) as archive:
            infos = archive.infolist()
            if len(infos) > 10000:
                raise PackageValidationError('ZIP contains too many entries.')
            names = set()
            for info in infos:
                name = info.orig_filename
                parts = name.rstrip('/').split('/')
                if ('\x00' in name or '\\' in name or ':' in name or name.startswith('/') or
                        any(part in ('', '.', '..') for part in parts) or
                        stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1):
                    raise PackageValidationError('Unsafe ZIP entry: %s' % name)
                normalized = str(PurePosixPath(name))
                if normalized in names:
                    raise PackageValidationError('Duplicate ZIP entry: %s' % name)
                names.add(normalized)
            files = {i.filename: i for i in infos if not i.is_dir()}
            roots = [name[:-len('statement.md')] for name in files
                     if name == 'statement.md' or (name.endswith('/statement.md') and name.count('/') == 1)]
            if len(roots) != 1:
                raise PackageValidationError('Expected one package root with statement.md.')
            root = roots[0]
            manifest_name = root + MANIFEST_NAME
            if any(name.rsplit('/', 1)[-1] == MANIFEST_NAME and name != manifest_name for name in files):
                raise PackageValidationError('manifest.json: must be next to statement.md')
            v2 = manifest_name in files
            required = ('statement.md', 'solution.cpp') if v2 else ('statement.md', 'editorial.md', 'solution.cpp')
            text_names = set(required) | ({'editorial.md', MANIFEST_NAME, CHECKER_NAME} if v2 else set())
            if any(root + name not in files for name in required):
                raise PackageValidationError('Required: %s.' % ', '.join(required))
            text = {}
            total = 0
            for name, info in files.items():
                relative = name[len(root):] if name.startswith(root) else name
                is_text = name == root + relative and relative in text_names
                if v2:
                    if not name.startswith(root):
                        raise PackageValidationError('File outside package root: %s' % name)
                    is_test = (relative.startswith('tests/') and relative.count('/') == 1 and
                               relative.endswith(('.in', '.out')))
                    if not is_text and not is_test:
                        raise PackageValidationError('Unsupported file: %s' % relative)
                    if is_test and len(relative) > 100:
                        raise PackageValidationError('Testcase file name exceeds 100 characters: %s' % relative)
                limit = 5 * 1024**2 if is_text else 256 * 1024**2
                size = 0
                chunks = []
                with archive.open(info) as source:
                    for chunk in iter(lambda: source.read(65536), b''):
                        size += len(chunk)
                        total += len(chunk)
                        if size > limit or total > expanded_limit:
                            raise PackageValidationError('Expanded ZIP exceeds size limit.')
                        if is_text:
                            chunks.append(chunk)
                if is_text:
                    if relative == MANIFEST_NAME:
                        text[relative] = b''.join(chunks)
                        continue
                    text[relative] = b''.join(chunks).decode('utf-8-sig')
                    if not text[relative].strip():
                        raise PackageValidationError('Empty required file: %s' % relative)
            inputs, outputs = set(), set()
            for name in files:
                if not name.startswith(root + 'tests/'):
                    continue
                relative = name[len(root):]
                if relative.count('/') != 1:
                    raise PackageValidationError('Tests must be directly inside tests/.')
                if relative.endswith('.in'):
                    inputs.add(relative[:-3])
                elif relative.endswith('.out'):
                    outputs.add(relative[:-4])
            if not inputs or inputs != outputs:
                raise PackageValidationError('Missing input/output pairs: %s' % ', '.join(sorted(inputs ^ outputs)))
            order = sorted(inputs, key=lambda name: tuple(
                (1, int(x)) if x.isdigit() else (0, x) for x in re.split(r'(\d+)', name)))
            statement = text['statement.md']
            title = re.search(r'^#\s+(.+)$', statement, re.M)
            time = re.search(r'Giới hạn thời gian:\*\*\s*([0-9]+(?:\.[0-9]+)?)\s*giây', statement)
            memory = re.search(r'Giới hạn bộ nhớ:\*\*\s*([0-9]+)\s*MB', statement)
            result = {
                'root': root, 'name': title.group(1).strip() if title else '',
                'time_limit': float(time.group(1)) if time else None,
                'memory_mb': int(memory.group(1)) if memory else None,
                'statement': statement, 'editorial': text.get('editorial.md', ''), 'source': text['solution.cpp'],
                'tests': [(name + '.in', name + '.out') for name in order],
                'sha256': digest.hexdigest(),
                'package_version': 2 if v2 else 1,
            }
            if v2:
                _apply_manifest(result, text, order)
            return result
    except (zipfile.BadZipFile, UnicodeDecodeError, RuntimeError, NotImplementedError) as exc:
        raise PackageValidationError('Invalid ZIP or UTF-8 content: %s' % exc) from exc
