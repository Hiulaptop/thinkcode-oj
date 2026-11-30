import hashlib
import re
import stat
import zipfile
from decimal import Decimal
from pathlib import PurePosixPath

from django.conf import settings

from judge.problem_authoring.types import AuthoringError, CaseSpec, PackageManifest
from judge.utils.problem_manifest import CHECKER_NAME, MANIFEST_NAME, ManifestError, load_manifest, \
    statement_warnings, validate_manifest


# The unified editor stores only a checker name (no checker_args, no custom checker file) and one-case tests.
EDITOR_CHECKERS = ('standard', 'floats', 'floatsabs', 'floatsrel', 'identical', 'linecount')
DEFAULT_PRECISION = 6  # judge default for floats checkers when checker_args is empty
BATCH_WARNING = ('manifest.tests: trình soạn chưa hỗ trợ batch; bộ test được nhập thành các test đơn, '
                 'mỗi test 1 điểm. Sau khi lưu, cấu hình batch ở trang dữ liệu test nâng cao.')
CHECKER_WARNING = ('manifest.checker: trình soạn chưa hỗ trợ checker "%s"; bộ test dùng checker standard. '
                   'Sau khi lưu, cấu hình checker ở trang dữ liệu test nâng cao.')
PRECISION_WARNING = ('manifest.checker.precision: trình soạn chỉ dùng precision mặc định 6 (gói khai báo %d), '
                     'nên không áp checker này. Sau khi lưu, cấu hình checker ở trang dữ liệu test nâng cao.')


def editor_checker(checker):
    """Checker name the editor applies for a validated manifest checker ('standard' when it cannot)."""
    if checker['name'] not in EDITOR_CHECKERS:
        return 'standard'
    if (checker['args'] or {}).get('precision', DEFAULT_PRECISION) != DEFAULT_PRECISION:
        return 'standard'
    return checker['name']


def _error(message):
    return AuthoringError('invalid_package', message)


def _limit(name, default):
    return getattr(settings, 'PROBLEM_AUTHORING_' + name, default)


def _natural_key(name):
    return tuple((1, int(part)) if part.isdigit() else (0, part) for part in re.split(r'(\d+)', name))


def _pair_cases(names):
    inputs = {name[:-3] for name in names if name.endswith('.in')}
    outputs = {name[:-4] for name in names if name.endswith('.out')}
    if not inputs or inputs != outputs:
        missing = ', '.join(sorted(inputs ^ outputs))
        raise _error('Missing input/output pairs: ' + (missing or '(no tests)'))
    return [CaseSpec(name + '.in', name + '.out', index)
            for index, name in enumerate(sorted(inputs, key=_natural_key), 1)]


def _apply_manifest(fields, texts, tests, cases):
    """Merge a v2 manifest into authoring fields; see docs/problem-package-v2.md."""
    try:
        checked = validate_manifest(load_manifest(texts[MANIFEST_NAME]), test_files=set(tests),
                                    has_checker_file=CHECKER_NAME in texts)
    except ManifestError as exc:
        raise _error(str(exc)) from exc
    manifest = checked['manifest']
    warnings = statement_warnings(manifest, name=fields.get('name'), time_limit=fields.get('time_limit'),
                                  memory_mb=fields['memory_limit'] // 1024 if 'memory_limit' in fields else None)
    for key in ('name', 'time_limit', 'code', 'points', 'partial', 'source'):
        if key in manifest:
            fields[key] = manifest[key]
    if 'memory_limit' in manifest:
        fields['memory_limit'] = manifest['memory_limit'] * 1024
    fields['package_version'] = 2
    fields['package_manifest'] = manifest
    fields['checker'] = checked['checker']
    package_cases = checked['cases']
    if package_cases is not None:
        if any(case['type'] != 'C' for case in package_cases):
            warnings.append(BATCH_WARNING)
        else:
            cases = [CaseSpec(case['in'], case['out'], index, Decimal(case['points']), case['pretest'])
                     for index, case in enumerate(package_cases, 1)]
    checker = checked['checker']
    if checker['name'] not in EDITOR_CHECKERS:
        warnings.append(CHECKER_WARNING % checker['name'])
    elif (checker['args'] or {}).get('precision', DEFAULT_PRECISION) != DEFAULT_PRECISION:
        warnings.append(PRECISION_WARNING % checker['args']['precision'])
    return cases, warnings


def _root(files, full):
    if full:
        candidates = [name[:-len('statement.md')] for name in files
                      if name == 'statement.md' or (name.endswith('/statement.md') and name.count('/') == 1)]
        if len(candidates) != 1:
            raise _error('Expected one package root with statement.md.')
        return candidates[0]
    parents = {str(PurePosixPath(name).parent) for name in files}
    if len(parents) != 1:
        raise _error('Tests must share one unambiguous directory.')
    parent = parents.pop()
    if parent == '.':
        return ''
    parts = parent.split('/')
    if len(parts) > 2 or (len(parts) == 2 and parts[-1] != 'tests'):
        raise _error('Expected tests at root, tests/, wrapper/, or wrapper/tests/.')
    return parent + '/'


def _archive_files(archive):
    infos = archive.infolist()
    if len(infos) > _limit('ENTRY_LIMIT', 10000):
        raise _error('ZIP contains too many entries.')
    seen = set()
    files = {}
    for info in infos:
        name = info.orig_filename
        parts = name.rstrip('/').split('/')
        if ('\x00' in name or '\\' in name or ':' in name or name.startswith('/') or
                any(part in ('', '.', '..') for part in parts) or
                stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1):
            raise _error('Unsafe ZIP entry: ' + name)
        normalized = str(PurePosixPath(name))
        if normalized in seen:
            raise _error('Duplicate ZIP entry: ' + name)
        seen.add(normalized)
        if not info.is_dir():
            files[name] = info
    if not files:
        raise _error('ZIP contains no files.')
    return files


def inspect_data_archive(path):
    expanded = 0
    try:
        with zipfile.ZipFile(path) as archive:
            files = _archive_files(archive)
            for info in files.values():
                size = 0
                with archive.open(info) as source:
                    for chunk in iter(lambda: source.read(65536), b''):
                        size += len(chunk)
                        expanded += len(chunk)
                        if (size > _limit('TEST_FILE_LIMIT', 256 * 1024**2) or
                                expanded > _limit('EXPANDED_LIMIT', 1024**3)):
                            raise _error('Expanded ZIP exceeds size limit.')
            return list(files)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError) as exc:
        raise _error('Invalid data ZIP.') from exc


def _inspect(stream, *, full):
    stream.seek(0, 2)
    compressed = stream.tell()
    if compressed > _limit('UPLOAD_LIMIT', 100 * 1024**2):
        raise _error('ZIP exceeds upload limit.')
    stream.seek(0)
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(65536), b''):
        digest.update(chunk)
    stream.seek(0)
    try:
        with zipfile.ZipFile(stream) as archive:
            files = _archive_files(archive)
            root = _root(files, full)
            text_names = {'statement.md', 'editorial.md', 'solution.cpp'} if full else set()
            if full:
                if any(name.rsplit('/', 1)[-1] == MANIFEST_NAME and name != root + MANIFEST_NAME for name in files):
                    raise _error('manifest.json: must be next to statement.md')
                if root + MANIFEST_NAME in files:
                    text_names |= {MANIFEST_NAME, CHECKER_NAME}
            tests = []
            texts = {}
            expanded = 0
            for name, info in files.items():
                if not name.startswith(root):
                    raise _error('File outside package root: ' + name)
                relative = name[len(root):]
                is_text = relative in text_names
                is_test = (relative.startswith('tests/') and relative.count('/') == 1) if full else '/' not in relative
                is_test = is_test and relative.endswith(('.in', '.out'))
                if not is_text and not is_test:
                    raise _error('Unsupported file: ' + relative)
                if is_test and len(relative) > 100:
                    raise _error('Testcase file name exceeds 100 characters: ' + relative)
                file_limit = _limit('TEXT_LIMIT', 5 * 1024**2) if is_text else _limit('TEST_FILE_LIMIT', 256 * 1024**2)
                if info.file_size > file_limit:
                    raise _error('File exceeds size limit: ' + relative)
                size = 0
                chunks = []
                with archive.open(info) as source:
                    for chunk in iter(lambda: source.read(65536), b''):
                        size += len(chunk)
                        expanded += len(chunk)
                        if size > file_limit or expanded > _limit('EXPANDED_LIMIT', 1024**3):
                            raise _error('Expanded ZIP exceeds size limit.')
                        if is_text:
                            chunks.append(chunk)
                if is_text and relative == MANIFEST_NAME:
                    texts[relative] = b''.join(chunks)
                elif is_text:
                    texts[relative] = b''.join(chunks).decode('utf-8-sig')
                else:
                    tests.append(relative)
            fields = {'root': root}
            source_name = None
            if full:
                statement = texts['statement.md']
                if not statement.strip():
                    raise _error('Empty required file: statement.md')
                fields['description'] = statement
                title = re.search(r'^#\s+(.+)$', statement, re.M)
                time = re.search(r'Giới hạn thời gian:\*\*\s*([0-9]+(?:\.[0-9]+)?)\s*giây', statement)
                memory = re.search(r'Giới hạn bộ nhớ:\*\*\s*([0-9]+)\s*MB', statement)
                if title:
                    fields['name'] = title.group(1).strip()
                if time:
                    fields['time_limit'] = float(time.group(1))
                if memory:
                    fields['memory_limit'] = int(memory.group(1)) * 1024
                if 'editorial.md' in texts:
                    if MANIFEST_NAME in texts and not texts['editorial.md'].strip():
                        raise _error('Empty required file: editorial.md')
                    fields['editorial'] = texts['editorial.md']
                if 'solution.cpp' in texts:
                    if not texts['solution.cpp'].strip():
                        raise _error('Empty source file: solution.cpp')
                    source_name = root + 'solution.cpp'
            cases = _pair_cases(tests) if tests or not full else []
            warnings = []
            if full and MANIFEST_NAME in texts:
                cases, warnings = _apply_manifest(fields, texts, tests, cases)
            return PackageManifest('PACKAGE' if full else 'TESTS', fields, cases, source_name, warnings,
                                   digest.hexdigest(), compressed, expanded)
    except (zipfile.BadZipFile, UnicodeDecodeError, RuntimeError, NotImplementedError, EOFError) as exc:
        raise _error('Invalid ZIP or UTF-8 content.') from exc


def inspect_tests(stream):
    return _inspect(stream, full=False)


def inspect_full_package(stream):
    return _inspect(stream, full=True)
