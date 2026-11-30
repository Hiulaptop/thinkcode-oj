"""Validation for ``manifest.json`` in ThinkAlgo problem packages (v2).

See ``docs/problem-package-v2.md``. Everything here is pure (no database access) except
``resolve_references``, which is called from ``create_draft`` before the archive is stored.
Errors are collected and reported together, one line per error, prefixed with the JSON path.
"""
import json
import math
import re
from datetime import datetime

from django.conf import settings

FORMAT = 'thinkalgo-problem-package'
SUPPORTED_VERSIONS = (2,)
MANIFEST_NAME = 'manifest.json'
CHECKER_NAME = 'checker.cpp'

CHECKER_NAMES = ('standard', 'floats', 'floatsabs', 'floatsrel', 'identical', 'linecount', 'bridged')
FLOAT_CHECKERS = ('floats', 'floatsabs', 'floatsrel')
TOP_LEVEL_KEYS = {
    'format', 'version', 'code', 'name', 'time_limit', 'memory_limit', 'points', 'partial', 'group', 'types',
    'source', 'is_public', 'solution', 'checker', 'tests', 'origin', 'x_labs',
}
CODE_RE = re.compile(r'^[a-z0-9_]+$')


class ManifestError(ValueError):
    def __init__(self, messages):
        self.messages = list(messages)
        super().__init__('\n'.join(self.messages))


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value):
    # Literals such as 1e400 overflow to inf, and integer literals too large for a float (e.g. 1 followed by
    # 400 zeros) make math.isfinite raise OverflowError. Neither can be stored in a FloatField, so both are
    # rejected, matching Labs where JSON.parse turns them into Infinity.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _reject_constant(name):
    # json.loads accepts NaN, Infinity and -Infinity by default; they are not valid JSON.
    raise ValueError('non-finite constant %s' % name)


def _fmt(value):
    return ('%g' % value) if isinstance(value, float) else str(value)


def load_manifest(raw):
    """Decode manifest bytes into a dict or raise ManifestError."""
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise ManifestError(['manifest.json: must be UTF-8'])
    try:
        data = json.loads(text, parse_constant=_reject_constant)
    except ValueError as exc:
        line, column = getattr(exc, 'lineno', None), getattr(exc, 'colno', None)
        where = ' at line %s column %s' % (line, column) if line is not None else ''
        raise ManifestError(['manifest.json: invalid JSON' + where])
    if not isinstance(data, dict):
        raise ManifestError(['manifest: top-level must be an object'])
    return data


def _validate_checker(value, has_checker_file, errors):
    if not isinstance(value, dict):
        errors.append('manifest.checker: must be an object')
        return None
    name = value.get('name')
    if name not in CHECKER_NAMES:
        errors.append('manifest.checker.name: must be one of ' + ', '.join(CHECKER_NAMES))
        for key in sorted(set(value) - {'name', 'precision', 'type', 'file', 'treat_checker_points_as_percentage'}):
            errors.append('manifest.checker.%s: unknown field' % key)
        return None
    allowed = {'name'}
    result = {'name': name, 'args': None, 'file': None}
    if name in FLOAT_CHECKERS:
        allowed.add('precision')
        precision = value.get('precision')
        if not _is_int(precision) or not 0 <= precision <= 15:
            errors.append('manifest.checker.precision: required integer 0..15 for floats checkers')
        else:
            result['args'] = {'precision': precision}
    elif name == 'bridged':
        allowed |= {'type', 'file', 'treat_checker_points_as_percentage'}
        if value.get('type') != 'testlib':
            errors.append('manifest.checker.type: only "testlib" is supported')
        if value.get('file') != CHECKER_NAME:
            errors.append('manifest.checker.file: must be "%s"' % CHECKER_NAME)
        percentage = value.get('treat_checker_points_as_percentage', False)
        if not isinstance(percentage, bool):
            errors.append('manifest.checker.treat_checker_points_as_percentage: must be a boolean')
            percentage = False
        if not has_checker_file:
            errors.append('manifest.checker: bridged requires checker.cpp at package root')
        args = {'files': CHECKER_NAME, 'lang': 'CPP20', 'type': 'testlib'}
        if percentage:
            args['treat_checker_points_as_percentage'] = True
        result['args'] = args
        result['file'] = CHECKER_NAME
    for key in sorted(set(value) - allowed):
        errors.append('manifest.checker.%s: unknown field' % key)
    return result


def _validate_test_file(path, prefix, extension, test_files, used, errors):
    if not isinstance(path, str):
        errors.append('%s: must be a string' % prefix)
        return None
    if not path.startswith('tests/') or path.count('/') != 1 or not path.endswith(extension):
        errors.append('%s: must be a %s file directly inside tests/' % (prefix, extension))
        return None
    if path not in test_files:
        errors.append('%s: file not found: %s' % (prefix, path))
        return None
    if path in used:
        errors.append('manifest.tests: %s is listed more than once' % path)
    used.add(path)
    return path


def _validate_single(item, prefix, test_files, used, errors, *, in_batch):
    for key in sorted(set(item) - {'in', 'out', 'points', 'pretest'}):
        errors.append('%s.%s: unknown field' % (prefix, key))
    if in_batch:
        for key in sorted({'points', 'pretest'} & set(item)):
            errors.append('%s.%s: not allowed inside a batch' % (prefix, key))
    for key in ('in', 'out'):
        if key not in item:
            errors.append('%s.%s: required' % (prefix, key))
    input_file = _validate_test_file(item.get('in'), prefix + '.in', '.in', test_files, used, errors) \
        if 'in' in item else None
    output_file = _validate_test_file(item.get('out'), prefix + '.out', '.out', test_files, used, errors) \
        if 'out' in item else None
    return input_file, output_file


def _validate_points_pretest(item, prefix, errors, *, required):
    points = item.get('points', None if required else 1)
    if points is None or not _is_int(points) or points < 0:
        errors.append('%s.points: %s integer >= 0' % (prefix, 'required' if required else 'must be an'))
        points = 0
    pretest = item.get('pretest', False)
    if not isinstance(pretest, bool):
        errors.append('%s.pretest: must be a boolean' % prefix)
        pretest = False
    return points, pretest


def _validate_tests(value, test_files, errors):
    if not isinstance(value, list):
        errors.append('manifest.tests: must be an array')
        return None
    if not value:
        errors.append('manifest.tests: must contain at least one test')
        return None
    used = set()
    cases = []
    total = 0
    for index, item in enumerate(value):
        prefix = 'manifest.tests[%d]' % index
        if not isinstance(item, dict):
            errors.append('%s: must be an object' % prefix)
            continue
        if 'batch' in item:
            for key in sorted(set(item) - {'batch', 'points', 'pretest'}):
                errors.append('%s.%s: unknown field' % (prefix, key))
            points, pretest = _validate_points_pretest(item, prefix, errors, required=True)
            batch = item['batch']
            if not isinstance(batch, list) or not batch:
                errors.append('%s.batch: must contain at least one test' % prefix)
                continue
            children = []
            for child_index, child in enumerate(batch):
                child_prefix = '%s.batch[%d]' % (prefix, child_index)
                if not isinstance(child, dict):
                    errors.append('%s: must be an object' % child_prefix)
                    continue
                if 'batch' in child:
                    errors.append('%s.batch: batches cannot be nested' % child_prefix)
                    continue
                input_file, output_file = _validate_single(child, child_prefix, test_files, used, errors,
                                                           in_batch=True)
                children.append({'type': 'C', 'in': input_file, 'out': output_file})
            total += points
            cases.append({'type': 'S', 'points': points, 'pretest': pretest})
            cases.extend(children)
            cases.append({'type': 'E'})
        else:
            input_file, output_file = _validate_single(item, prefix, test_files, used, errors, in_batch=False)
            points, pretest = _validate_points_pretest(item, prefix, errors, required=False)
            total += points
            cases.append({'type': 'C', 'in': input_file, 'out': output_file, 'points': points, 'pretest': pretest})
    unreferenced = sorted(set(test_files) - used)
    if unreferenced:
        errors.append('manifest.tests: unreferenced test files: ' + ', '.join(unreferenced))
    if total <= 0:
        errors.append('manifest.tests: total points must be greater than 0')
    return cases


def _validate_origin(value, errors):
    if not isinstance(value, dict):
        errors.append('manifest.origin: must be an object')
        return None
    for key in sorted(set(value) - {'url', 'id', 'exported_at'}):
        errors.append('manifest.origin.%s: unknown field' % key)
    if 'url' in value:
        url = value['url']
        if not isinstance(url, str) or not url.startswith('https://') or len(url) > 500 or any(
                ch.isspace() for ch in url):
            errors.append('manifest.origin.url: must be an https URL of at most 500 characters')
    if 'id' in value and (not isinstance(value['id'], str) or len(value['id']) > 100):
        errors.append('manifest.origin.id: must be a string of at most 100 characters')
    if 'exported_at' in value:
        stamp = value['exported_at']
        try:
            if not isinstance(stamp, str):
                raise ValueError
            datetime.fromisoformat(stamp[:-1] + '+00:00' if stamp.endswith('Z') else stamp)
        except ValueError:
            errors.append('manifest.origin.exported_at: must be an ISO-8601 timestamp')
    return {key: value[key] for key in ('url', 'id', 'exported_at') if key in value}


def validate_manifest(data, *, test_files, has_checker_file):
    """Validate a decoded manifest against the package contents.

    ``test_files`` is the set of ``tests/*.in|out`` paths relative to the package root. Returns a dict with
    ``manifest`` (normalized copy), ``cases`` (S/C/E list or None when the manifest has no ``tests``),
    ``checker`` and ``origin``. Raises ManifestError listing every problem found.
    """
    errors = []
    if not isinstance(data, dict):
        raise ManifestError(['manifest: top-level must be an object'])
    if data.get('format') != FORMAT:
        errors.append('manifest.format: expected "%s"' % FORMAT)
    version = data.get('version')
    if not _is_int(version) or version not in SUPPORTED_VERSIONS:
        errors.append('manifest.version: unsupported version %s (supported: %s)' % (
            json.dumps(version), ', '.join(map(str, SUPPORTED_VERSIONS))))
    for key in sorted(set(data) - TOP_LEVEL_KEYS):
        errors.append('manifest.%s: unknown field' % key)

    normalized = {'format': FORMAT, 'version': version}
    if 'code' in data:
        code = data['code']
        if not isinstance(code, str) or not CODE_RE.match(code) or len(code) > 32:
            errors.append('manifest.code: must match ^[a-z0-9_]+$ and be at most 32 characters')
        else:
            normalized['code'] = code
    if 'name' in data:
        name = data['name']
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100 or len(name) > 100:
            errors.append('manifest.name: must be 1..100 characters')
        elif set(name) & settings.DMOJ_PROBLEM_STATEMENT_DISALLOWED_CHARACTERS:
            errors.append('manifest.name: contains disallowed characters')
        else:
            normalized['name'] = name.strip()
    if 'time_limit' in data:
        low, high = settings.DMOJ_PROBLEM_MIN_TIME_LIMIT, settings.DMOJ_PROBLEM_MAX_TIME_LIMIT
        value = data['time_limit']
        if not _is_number(value) or not low <= value <= high:
            errors.append('manifest.time_limit: must be between %s and %s seconds' % (_fmt(low), _fmt(high)))
        else:
            normalized['time_limit'] = float(value)
    if 'memory_limit' in data:
        high = settings.DMOJ_PROBLEM_MAX_MEMORY_LIMIT // 1024
        value = data['memory_limit']
        if not _is_int(value) or not 1 <= value <= high:
            errors.append('manifest.memory_limit: must be an integer between 1 and %d (MB)' % high)
        else:
            normalized['memory_limit'] = value
    if 'points' in data:
        value = data['points']
        low = settings.DMOJ_PROBLEM_MIN_PROBLEM_POINTS
        if not _is_number(value) or value < low:
            errors.append('manifest.points: must be a number >= %s' % _fmt(low))
        else:
            normalized['points'] = value
    if 'partial' in data:
        if not isinstance(data['partial'], bool):
            errors.append('manifest.partial: must be a boolean')
        else:
            normalized['partial'] = data['partial']
    if 'group' in data:
        if not isinstance(data['group'], str) or not 1 <= len(data['group']) <= 20:
            errors.append('manifest.group: must be a problem group ID of 1..20 characters')
        else:
            normalized['group'] = data['group']
    if 'types' in data:
        value = data['types']
        if not isinstance(value, list) or not value or not all(
                isinstance(item, str) and 1 <= len(item) <= 20 for item in value):
            errors.append('manifest.types: must be a non-empty array of problem type IDs')
        else:
            normalized['types'] = list(dict.fromkeys(value))
    if 'source' in data:
        if not isinstance(data['source'], str) or len(data['source']) > 200:
            errors.append('manifest.source: must be a string of at most 200 characters')
        else:
            normalized['source'] = data['source']
    if 'is_public' in data:
        if data['is_public'] is not False:
            errors.append('manifest.is_public: packages are always imported private; use false or omit')
        else:
            normalized['is_public'] = False
    if 'solution' in data:
        value = data['solution']
        if not isinstance(value, dict):
            errors.append('manifest.solution: must be an object')
        else:
            for key in sorted(set(value) - {'language'}):
                errors.append('manifest.solution.%s: unknown field' % key)
            if 'language' in value:
                language = value['language']
                if not isinstance(language, str) or not language.startswith('CPP'):
                    errors.append('manifest.solution.language: unknown C++ language %s' % json.dumps(language))
                else:
                    normalized['solution'] = {'language': language}
    checker = {'name': 'standard', 'args': None, 'file': None}
    if 'checker' in data:
        checker = _validate_checker(data['checker'], has_checker_file, errors) or checker
        normalized['checker'] = {key: data['checker'][key] for key in data['checker']} \
            if isinstance(data['checker'], dict) else None
    if has_checker_file and checker['name'] != 'bridged':
        errors.append('checker.cpp: present but manifest.checker.name is not "bridged"')
    cases = None
    if 'tests' in data:
        cases = _validate_tests(data['tests'], set(test_files), errors)
        normalized['tests'] = data['tests']
    origin = {}
    if 'origin' in data:
        origin = _validate_origin(data['origin'], errors) or {}
        normalized['origin'] = origin
    if 'x_labs' in data and not isinstance(data['x_labs'], dict):
        errors.append('manifest.x_labs: must be an object')
    if errors:
        raise ManifestError(errors)
    return {'manifest': normalized, 'cases': cases, 'checker': checker, 'origin': origin}


def statement_warnings(manifest, *, name=None, time_limit=None, memory_mb=None):
    """Non-blocking warnings for manifest values that differ from statement.md."""
    warnings = []
    for key, statement_value in (('name', name), ('time_limit', time_limit), ('memory_limit', memory_mb)):
        if key in manifest and statement_value not in (None, '') and manifest[key] != statement_value:
            warnings.append('manifest.%s (%s) khác statement.md (%s)' % (
                key, _fmt(manifest[key]), _fmt(statement_value)))
    return warnings


def resolve_references(manifest):
    """Database checks for ``group``, ``types`` and ``solution.language``.

    Returns ``{'group': pk, 'types': [pk, ...], 'language': pk}`` for the keys present.
    Raises ManifestError listing every unknown reference.
    """
    from judge.models import Language, ProblemGroup, ProblemType
    errors = []
    resolved = {}
    if 'group' in manifest:
        group = ProblemGroup.objects.filter(name=manifest['group']).values_list('pk', flat=True).first()
        if group is None:
            errors.append('manifest.group: unknown problem group %s' % json.dumps(manifest['group'],
                                                                                  ensure_ascii=False))
        resolved['group'] = group
    if 'types' in manifest:
        found = dict(ProblemType.objects.filter(name__in=manifest['types']).values_list('name', 'pk'))
        missing = [name for name in manifest['types'] if name not in found]
        if missing:
            errors.append('manifest.types: unknown problem types: ' + ', '.join(missing))
        resolved['types'] = [found[name] for name in manifest['types'] if name in found]
    language_key = manifest.get('solution', {}).get('language')
    if language_key:
        language = Language.objects.filter(key=language_key, key__startswith='CPP') \
            .values_list('pk', flat=True).first()
        if language is None:
            errors.append('manifest.solution.language: unknown C++ language %s' % json.dumps(language_key))
        resolved['language'] = language
    if errors:
        raise ManifestError(errors)
    return resolved
