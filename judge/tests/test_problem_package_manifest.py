import io
import json
import unittest
import zipfile

from django.test import SimpleTestCase

from judge.utils.problem_package import PackageValidationError, inspect_package

STATEMENT = '# Dãy con\n**Giới hạn thời gian:** 1 giây\n**Giới hạn bộ nhớ:** 256 MB\n'
CHECKER = '#include "testlib.h"\nint main(int argc, char* argv[]) { registerTestlibCmd(argc, argv); quitf(_ok, ""); }'


def make_v2_package(manifest, extra=None, root='pkg/', tests=4):
    files = {'statement.md': STATEMENT, 'editorial.md': '# Lời giải', 'solution.cpp': 'int main() {}'}
    for i in range(1, tests + 1):
        files['tests/%02d.in' % i] = '%d\n' % i
        files['tests/%02d.out' % i] = '%d\n' % i
    if manifest is not None:
        files['manifest.json'] = manifest if isinstance(manifest, (str, bytes)) else json.dumps(manifest)
    files.update(extra or {})
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        for name, content in files.items():
            if content is not None:
                archive.writestr(root + name, content)
    stream.seek(0)
    return stream


MINIMAL = {'format': 'thinkalgo-problem-package', 'version': 2}

FULL = {
    'format': 'thinkalgo-problem-package', 'version': 2, 'code': 'tlab_daycon', 'name': 'Dãy con có tổng lớn nhất',
    'time_limit': 1.5, 'memory_limit': 512, 'points': 100, 'partial': True, 'group': 'Uncategorized',
    'types': ['dp', 'greedy'], 'source': 'ThinkAlgo Labs', 'is_public': False, 'solution': {'language': 'CPP17'},
    'checker': {'name': 'floatsabs', 'precision': 6},
    'tests': [
        {'in': 'tests/01.in', 'out': 'tests/01.out', 'points': 0, 'pretest': True},
        {'batch': [{'in': 'tests/02.in', 'out': 'tests/02.out'}, {'in': 'tests/03.in', 'out': 'tests/03.out'}],
         'points': 40},
        {'in': 'tests/04.in', 'out': 'tests/04.out', 'points': 60},
    ],
    'origin': {'url': 'https://labs.thinkcode.vn/p/1', 'id': '1', 'exported_at': '2026-11-30T09:15:00Z'},
    'x_labs': {'pipeline': 'compose-problem-package', 'anything': [1, 2]},
}


def with_changes(**changes):
    manifest = dict(FULL)
    for key, value in changes.items():
        if value is None:
            manifest.pop(key, None)
        else:
            manifest[key] = value
    return manifest


class ManifestParseTest(SimpleTestCase):
    def errors(self, stream):
        with self.assertRaises(PackageValidationError) as ctx:
            inspect_package(stream)
        return str(ctx.exception)

    def test_v1_without_manifest_is_unchanged(self):
        result = inspect_package(make_v2_package(None))
        self.assertEqual(result['package_version'], 1)
        self.assertNotIn('cases', result)
        self.assertNotIn('package_manifest', result)
        self.assertEqual(result['name'], 'Dãy con')
        self.assertEqual(result['memory_mb'], 256)
        self.assertEqual(len(result['tests']), 4)

    def test_v1_still_requires_editorial(self):
        message = self.errors(make_v2_package(None, {'editorial.md': None}))
        self.assertIn('editorial.md', message)

    def test_v1_still_ignores_unknown_files(self):
        result = inspect_package(make_v2_package(None, {'notes.txt': 'hello'}))
        self.assertEqual(result['package_version'], 1)

    def test_minimal_manifest(self):
        result = inspect_package(make_v2_package(MINIMAL, {'editorial.md': None}))
        self.assertEqual(result['package_version'], 2)
        self.assertEqual(result['name'], 'Dãy con')
        self.assertEqual(result['time_limit'], 1.0)
        self.assertEqual(result['memory_mb'], 256)
        self.assertEqual(result['editorial'], '')
        self.assertEqual(result['checker'], {'name': 'standard', 'args': None, 'file': None})
        self.assertEqual([case['points'] for case in result['cases']], [1, 1, 1, 1])
        self.assertEqual(result['warnings'], [])

    def test_full_manifest_overrides_statement_and_warns(self):
        result = inspect_package(make_v2_package(FULL))
        self.assertEqual(result['name'], 'Dãy con có tổng lớn nhất')
        self.assertEqual(result['time_limit'], 1.5)
        self.assertEqual(result['memory_mb'], 512)
        self.assertEqual(result['package_manifest']['code'], 'tlab_daycon')
        self.assertEqual(result['origin']['id'], '1')
        self.assertEqual(result['checker'], {'name': 'floatsabs', 'args': {'precision': 6}, 'file': None})
        self.assertEqual([case['type'] for case in result['cases']], ['C', 'S', 'C', 'C', 'E', 'C'])
        self.assertEqual(result['cases'][0]['pretest'], True)
        self.assertEqual(result['cases'][1]['points'], 40)
        self.assertEqual(result['tests'][1], ('tests/02.in', 'tests/02.out'))
        joined = '\n'.join(result['warnings'])
        self.assertIn('manifest.time_limit (1.5) khác statement.md (1)', joined)
        self.assertIn('manifest.memory_limit (512) khác statement.md (256)', joined)
        self.assertIn('manifest.name', joined)

    def test_bridged_checker(self):
        manifest = with_changes(checker={'name': 'bridged', 'type': 'testlib', 'file': 'checker.cpp',
                                         'treat_checker_points_as_percentage': True})
        result = inspect_package(make_v2_package(manifest, {'checker.cpp': CHECKER}))
        self.assertEqual(result['checker']['file'], 'checker.cpp')
        self.assertEqual(result['checker']['args'], {'files': 'checker.cpp', 'lang': 'CPP20', 'type': 'testlib',
                                                     'treat_checker_points_as_percentage': True})

    def test_bridged_without_file(self):
        manifest = with_changes(checker={'name': 'bridged', 'type': 'testlib', 'file': 'checker.cpp'})
        self.assertIn('manifest.checker: bridged requires checker.cpp at package root',
                      self.errors(make_v2_package(manifest)))

    def test_checker_file_without_bridged(self):
        self.assertIn('checker.cpp: present but manifest.checker.name is not "bridged"',
                      self.errors(make_v2_package(FULL, {'checker.cpp': CHECKER})))

    def test_bad_checker(self):
        for checker, message in (
                ({'name': 'nope'}, 'manifest.checker.name: must be one of standard'),
                ({'name': 'floats'}, 'manifest.checker.precision: required integer 0..15'),
                ({'name': 'floats', 'precision': 16}, 'manifest.checker.precision'),
                ({'name': 'standard', 'precision': 3}, 'manifest.checker.precision: unknown field'),
                ({'name': 'bridged', 'type': 'themis', 'file': 'checker.cpp'},
                 'manifest.checker.type: only "testlib" is supported')):
            with self.subTest(checker=checker):
                extra = {'checker.cpp': CHECKER} if checker['name'] == 'bridged' else None
                self.assertIn(message, self.errors(make_v2_package(with_changes(checker=checker), extra)))

    def test_missing_required_fields(self):
        self.assertIn('manifest.format: expected "thinkalgo-problem-package"',
                      self.errors(make_v2_package({'version': 2})))
        self.assertIn('manifest.version: unsupported version null (supported: 2)',
                      self.errors(make_v2_package({'format': 'thinkalgo-problem-package'})))
        self.assertIn('manifest.version: unsupported version 3 (supported: 2)',
                      self.errors(make_v2_package(dict(MINIMAL, version=3))))

    def test_solution_cpp_still_required(self):
        self.assertIn('solution.cpp', self.errors(make_v2_package(MINIMAL, {'solution.cpp': None})))

    def test_errors_are_collected(self):
        manifest = with_changes(foo=1, code='Bad-Code', is_public=True, time_limit=100, memory_limit=2048,
                                name='')
        message = self.errors(make_v2_package(manifest))
        for expected in ('manifest.foo: unknown field',
                         'manifest.code: must match ^[a-z0-9_]+$ and be at most 32 characters',
                         'manifest.is_public: packages are always imported private; use false or omit',
                         'manifest.time_limit: must be between 0.01 and 60 seconds',
                         'manifest.memory_limit: must be an integer between 1 and 1024 (MB)',
                         'manifest.name: must be 1..100 characters'):
            self.assertIn(expected, message)
        self.assertEqual(len(message.splitlines()), 6)

    def test_invalid_json_and_top_level(self):
        self.assertIn('manifest.json: invalid JSON at line 1', self.errors(make_v2_package('{"format": ')))
        self.assertIn('manifest: top-level must be an object', self.errors(make_v2_package('[]')))

    def test_non_finite_constants_are_invalid_json(self):
        for literal in ('NaN', 'Infinity', '-Infinity'):
            with self.subTest(literal=literal):
                text = '{"format": "thinkalgo-problem-package", "version": 2, "points": %s}' % literal
                message = self.errors(make_v2_package(text))
                self.assertEqual(message, 'manifest.json: invalid JSON')
        self.assertEqual(self.errors(make_v2_package('{"x_labs": {"a": [NaN]}}')), 'manifest.json: invalid JSON')

    def test_non_finite_constant_inside_string_is_not_a_constant(self):
        result = inspect_package(make_v2_package(dict(MINIMAL, source='NaN Infinity')))
        self.assertEqual(result['package_manifest']['source'], 'NaN Infinity')

    def test_overflowing_numbers_are_rejected_with_path(self):
        text = ('{"format": "thinkalgo-problem-package", "version": 2, "points": 1e400, "time_limit": -1e400,'
                ' "memory_limit": 1e400}')
        message = self.errors(make_v2_package(text))
        self.assertEqual(message.splitlines(), [
            'manifest.time_limit: must be between 0.01 and 60 seconds',
            'manifest.memory_limit: must be an integer between 1 and 1024 (MB)',
            'manifest.points: must be a number >= 0',
        ])

    def test_huge_integer_literals_are_rejected_with_path(self):
        huge = '1' + '0' * 400
        text = ('{"format": "thinkalgo-problem-package", "version": 2, "points": %s, "time_limit": %s,'
                ' "memory_limit": %s}' % (huge, huge, huge))
        message = self.errors(make_v2_package(text))
        self.assertEqual(message.splitlines(), [
            'manifest.time_limit: must be between 0.01 and 60 seconds',
            'manifest.memory_limit: must be an integer between 1 and 1024 (MB)',
            'manifest.points: must be a number >= 0',
        ])

    def test_manifest_must_be_next_to_statement(self):
        stream = make_v2_package(None, {'tests/manifest.json': json.dumps(MINIMAL)})
        self.assertIn('manifest.json: must be next to statement.md', self.errors(stream))

    def test_unknown_file_rejected_in_v2(self):
        self.assertIn('Unsupported file: notes.txt', self.errors(make_v2_package(MINIMAL, {'notes.txt': 'x'})))
        self.assertIn('Unsupported file: solutions/wa.cpp',
                      self.errors(make_v2_package(MINIMAL, {'solutions/wa.cpp': 'x'})))

    def test_blank_editorial_rejected_in_v2(self):
        self.assertIn('Empty required file: editorial.md',
                      self.errors(make_v2_package(MINIMAL, {'editorial.md': '  \n'})))

    def test_test_list_errors(self):
        cases = [
            ([{'in': 'tests/01.in', 'out': 'tests/01.out'}, {'in': 'tests/05.in', 'out': 'tests/02.out'}],
             'manifest.tests[1].in: file not found: tests/05.in'),
            ([{'batch': [], 'points': 5}], 'manifest.tests[0].batch: must contain at least one test'),
            ([{'batch': [{'in': 'tests/01.in', 'out': 'tests/01.out', 'points': 3}], 'points': 5}],
             'manifest.tests[0].batch[0].points: not allowed inside a batch'),
            ([{'batch': [{'in': 'tests/01.in', 'out': 'tests/01.out'}]}], 'manifest.tests[0].points: required'),
            ([{'in': 'tests/01.in', 'out': 'tests/01.out'}, {'in': 'tests/01.in', 'out': 'tests/02.out'}],
             'manifest.tests: tests/01.in is listed more than once'),
            ([{'in': 'tests/01.in', 'out': 'tests/01.out'}],
             'manifest.tests: unreferenced test files: tests/02.in, tests/02.out'),
            ([{'in': 'tests/%02d.in' % i, 'out': 'tests/%02d.out' % i, 'points': 0} for i in range(1, 5)],
             'manifest.tests: total points must be greater than 0'),
            ([{'in': 'tests/01.in', 'out': 'tests/01.out', 'points': 1.5}],
             'manifest.tests[0].points: must be an integer >= 0'),
        ]
        for tests, message in cases:
            with self.subTest(message=message):
                self.assertIn(message, self.errors(make_v2_package(with_changes(tests=tests))))

    def test_origin_validation(self):
        message = self.errors(make_v2_package(with_changes(origin={'url': 'http://x', 'exported_at': 'nope',
                                                                   'extra': 1})))
        self.assertIn('manifest.origin.url: must be an https URL', message)
        self.assertIn('manifest.origin.exported_at: must be an ISO-8601 timestamp', message)
        self.assertIn('manifest.origin.extra: unknown field', message)

    def test_x_labs_content_is_ignored(self):
        result = inspect_package(make_v2_package(dict(MINIMAL, x_labs={'whatever': {'deep': True}})))
        self.assertEqual(result['package_version'], 2)


class AuthoringManifestTest(SimpleTestCase):
    def test_authoring_parser_reads_manifest(self):
        from judge.problem_authoring.packages import inspect_full_package
        manifest = with_changes(tests=[{'in': 'tests/%02d.in' % i, 'out': 'tests/%02d.out' % i, 'points': 25,
                                        'pretest': i == 1} for i in range(1, 5)])
        parsed = inspect_full_package(make_v2_package(manifest))
        self.assertEqual(parsed.fields['name'], 'Dãy con có tổng lớn nhất')
        self.assertEqual(parsed.fields['memory_limit'], 512 * 1024)
        self.assertEqual(parsed.fields['code'], 'tlab_daycon')
        self.assertEqual([str(case.points) for case in parsed.tests], ['25'] * 4)
        self.assertTrue(parsed.tests[0].is_pretest)
        self.assertFalse([warning for warning in parsed.warnings if 'checker' in warning])
        from judge.problem_authoring.packages import editor_checker
        self.assertEqual(editor_checker(parsed.fields['checker']), 'floatsabs')

    def test_authoring_parser_rejects_bad_manifest(self):
        from judge.problem_authoring.packages import inspect_full_package
        from judge.problem_authoring.types import AuthoringError
        with self.assertRaisesRegex(AuthoringError, 'manifest.is_public'):
            inspect_full_package(make_v2_package(with_changes(is_public=True)))

    def test_authoring_parser_without_manifest_unchanged(self):
        from judge.problem_authoring.packages import inspect_full_package
        parsed = inspect_full_package(make_v2_package(None))
        self.assertNotIn('package_version', parsed.fields)
        self.assertEqual([str(case.points) for case in parsed.tests], ['1'] * 4)


if __name__ == '__main__':
    unittest.main()
