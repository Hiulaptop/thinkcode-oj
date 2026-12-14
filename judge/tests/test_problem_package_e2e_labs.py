"""End-to-end import of ZIPs produced by ThinkAlgo Labs tools/oj-package (make-outputs.mjs + pack.mjs).

The fixtures in fixtures/labs_packages/ are real pack.mjs output, not hand-built ZIPs:
- tlab_e2e_cap_tong_k.zip: checker standard, sample pretest + two batches (40 pretest, 60), partial.
- tlab_e2e_gan_goc.zip: checker floats precision 6, single tests with points, not partial.
"""
import io
import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import yaml
from botocore.exceptions import ClientError
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings

from judge.models import Language, Problem, ProblemGroup, ProblemType, Solution
from judge.models.tests.util import create_user
from judge.utils.problem_package_import import confirm_import, create_draft

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'labs_packages'

# ProblemDataCompiler copies a batch's is_pretest onto its C and E rows (DMOJ batch rule), so the rows of the
# 40-point pretest batch are all pretest.
STANDARD = {
    'zip': 'tlab_e2e_cap_tong_k.zip', 'code': 'tlab_e2e_cap_tong_k', 'name': 'Đếm cặp có tổng bằng K',
    'time_limit': 1.0, 'memory_limit': 256 * 1024, 'points': 100, 'partial': True,
    'checker': 'standard', 'checker_args': None,
    'cases': [
        (1, 'C', 'tests/01.in', 'tests/01.out', 0, True),
        (2, 'S', '', '', 40, True),
        (3, 'C', 'tests/02.in', 'tests/02.out', None, True),
        (4, 'C', 'tests/03.in', 'tests/03.out', None, True),
        (5, 'C', 'tests/04.in', 'tests/04.out', None, True),
        (6, 'C', 'tests/05.in', 'tests/05.out', None, True),
        (7, 'E', '', '', None, True),
        (8, 'S', '', '', 60, False),
        (9, 'C', 'tests/06.in', 'tests/06.out', None, False),
        (10, 'C', 'tests/07.in', 'tests/07.out', None, False),
        (11, 'C', 'tests/08.in', 'tests/08.out', None, False),
        (12, 'E', '', '', None, False),
    ],
}

FLOATS = {
    'zip': 'tlab_e2e_gan_goc.zip', 'code': 'tlab_e2e_gan_goc', 'name': 'Khoảng cách gần nhất đến gốc',
    'time_limit': 1.5, 'memory_limit': 128 * 1024, 'points': 50, 'partial': False,
    'checker': 'floats', 'checker_args': {'precision': 6},
    'cases': [
        (1, 'C', 'tests/01.in', 'tests/01.out', 0, True),
        (2, 'C', 'tests/02.in', 'tests/02.out', 10, False),
        (3, 'C', 'tests/03.in', 'tests/03.out', 10, False),
        (4, 'C', 'tests/04.in', 'tests/04.out', 10, False),
        (5, 'C', 'tests/05.in', 'tests/05.out', 20, False),
    ],
}


def fixture(spec):
    return io.BytesIO((FIXTURES / spec['zip']).read_bytes())


def package_text(spec, name):
    with zipfile.ZipFile(FIXTURES / spec['zip']) as archive:
        return archive.read(spec['code'] + '/' + name).decode('utf-8')


class FakeR2:
    def __init__(self):
        self.objects = {}

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
        return {'Body': io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, ContentType, IfNoneMatch):
        if IfNoneMatch != '*':
            raise AssertionError('Expected create-only write')
        if Key in self.objects:
            raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'PutObject')
        self.objects[Key] = Body


class LabsPackageE2ETest(TestCase):
    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings_override = override_settings(PROBLEM_PACKAGE_ROOT=self.temp.name + '/private',
                                                   DMOJ_PROBLEM_DATA_ROOT=self.temp.name + '/tests')
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        from judge.models import problem_data_storage
        storage_patch = patch.object(problem_data_storage, '_location', self.temp.name + '/tests')
        storage_patch.start()
        for key in ('location', 'base_location'):
            problem_data_storage.__dict__.pop(key, None)
        self.addCleanup(storage_patch.stop)
        self.group, _ = ProblemGroup.objects.get_or_create(name='Uncategorized', defaults={'full_name': 'Uncat'})
        self.type, _ = ProblemType.objects.get_or_create(name='uncategorized', defaults={'full_name': 'Uncat'})
        self.cpp17 = Language.objects.create(key='CPP17', name='C++17', short_name='C++17')
        self.importer = create_user('labsimporter', is_staff=True)
        self.importer.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='judge', codename__in=('add_problem', 'import_problem_package')))

    def init_yml(self, code):
        return yaml.safe_load((Path(self.temp.name) / 'tests' / code / 'init.yml').read_text(encoding='utf-8'))

    def assert_imported(self, spec, problem, *, via_form=False):
        self.assertEqual(problem.code, spec['code'])
        self.assertEqual(problem.name, spec['name'])
        self.assertEqual(problem.time_limit, spec['time_limit'])
        self.assertEqual(problem.memory_limit, spec['memory_limit'])
        self.assertEqual(problem.points, spec['points'])
        self.assertEqual(problem.partial, spec['partial'])
        self.assertEqual(problem.source, 'ThinkAlgo Labs')
        self.assertFalse(problem.is_public)
        statement = package_text(spec, 'statement.md')
        # The Create form and solution formset strip surrounding whitespace, exactly as for a manual Create.
        self.assertEqual(problem.description, statement.strip() if via_form else statement)
        self.assertIn(self.importer.profile, problem.authors.all())
        self.assertIn(self.importer.profile, problem.curators.all())

        data = problem.data_files
        self.assertEqual(data.checker, spec['checker'])
        self.assertEqual(json.loads(data.checker_args) if data.checker_args else None, spec['checker_args'])
        self.assertFalse(data.custom_checker)
        rows = list(problem.cases.order_by('order').values_list(
            'order', 'type', 'input_file', 'output_file', 'points', 'is_pretest'))
        self.assertEqual(rows, spec['cases'])

        init = self.init_yml(spec['code'])
        if spec['checker_args']:
            self.assertEqual(init['checker'], {'name': spec['checker'], 'args': spec['checker_args']})
        else:
            self.assertEqual(init['checker'], spec['checker'])
        self.assertEqual(init['archive'], 'tests.zip')
        with zipfile.ZipFile(Path(self.temp.name) / 'tests' / spec['code'] / 'tests.zip') as tests, \
                zipfile.ZipFile(FIXTURES / spec['zip']) as source:
            names = sorted(name for row in spec['cases'] for name in row[2:4] if name)
            self.assertEqual(sorted(tests.namelist()), names)
            for name in names:
                self.assertEqual(tests.read(name), source.read(spec['code'] + '/' + name))

        solution = Solution.objects.get(problem=problem)
        editorial = package_text(spec, 'editorial.md')
        self.assertEqual(solution.content, editorial.strip() if via_form else editorial)
        self.assertFalse(solution.is_public)
        return init

    def assert_standard_init(self, init):
        self.assertEqual([case['in'] for case in init['pretest_test_cases'][:1]], ['tests/01.in'])
        self.assertEqual(init['pretest_test_cases'][0]['points'], 0)
        self.assertEqual(init['pretest_test_cases'][1]['points'], 40)
        self.assertEqual(len(init['pretest_test_cases'][1]['batched']), 4)
        self.assertEqual(init['test_cases'], [{'batched': [
            {'in': 'tests/%02d.in' % i, 'out': 'tests/%02d.out' % i} for i in (6, 7, 8)], 'points': 60}])

    def assert_floats_init(self, init):
        self.assertEqual(init['pretest_test_cases'], [{'in': 'tests/01.in', 'out': 'tests/01.out', 'points': 0}])
        self.assertEqual([case['points'] for case in init['test_cases']], [10, 10, 10, 20])

    @patch('judge.tasks.problem_package.dispatch_reference.delay')
    @patch('judge.tasks.problem_package.run_import.delay')
    def run_service_flow(self, spec, enqueue, dispatch):
        from judge.tasks.problem_package import run_import
        record = create_draft(self.importer, fixture(spec))
        manifest = record.manifest
        self.assertEqual(manifest['package_version'], 2)
        self.assertEqual(manifest['warnings'], [])
        self.assertEqual(manifest['resolved']['language'], self.cpp17.pk)
        self.assertEqual(manifest['name'], spec['name'])
        self.assertEqual(manifest['time_limit'], spec['time_limit'])
        self.assertEqual(manifest['memory_mb'] * 1024, spec['memory_limit'])
        package = manifest['package_manifest']
        metadata = dict(code=package['code'], name=manifest['name'], time_limit=manifest['time_limit'],
                        memory_limit=manifest['memory_mb'] * 1024, points=package['points'],
                        partial=package['partial'], source=package['source'], group=self.group.pk,
                        types=[self.type.pk], language=manifest['resolved']['language'])
        with self.captureOnCommitCallbacks(execute=True):
            record = confirm_import(record.pk, self.importer, metadata)
        enqueue.assert_called_once_with(str(record.pk))
        self.assertEqual(record.state, 'PUBLISHING')
        self.assertEqual(record.language, self.cpp17)
        init = self.assert_imported(spec, record.problem)

        r2 = FakeR2()
        with override_settings(BRIDGED_R2_PROBLEMS=True), \
                patch('judge.utils.problem_releases.r2_client', return_value=r2), \
                patch('judge.utils.problem_releases._problems_bucket', return_value='problems'), \
                self.captureOnCommitCallbacks(execute=True):
            run_import(str(record.pk))
        record.refresh_from_db()
        self.assertEqual(record.state, 'SUBMITTING', record.error)
        dispatch.assert_called_once_with(str(record.pk))
        release = 'releases/%s/import-%s/package.zip' % (spec['code'], record.pk.hex)
        with zipfile.ZipFile(io.BytesIO(r2.objects[release])) as published:
            self.assertEqual(sorted(published.namelist()), ['init.yml', 'tests.zip'])
            self.assertEqual(yaml.safe_load(published.read('init.yml')), init)
        self.assertEqual(record.problem.data_files.r2_release_key, release)
        submission = record.submission
        self.assertEqual(submission.problem, record.problem)
        self.assertEqual(submission.language, self.cpp17)
        self.assertEqual(submission.source.source, package_text(spec, 'solution.cpp'))
        return init

    def run_import_now(self, spec):
        self.client.force_login(self.importer)
        with open(FIXTURES / spec['zip'], 'rb') as upload:
            response = self.client.post('/problems/create', {'action': 'load_package', 'package': upload})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['form'].errors, response.context['form'].errors)
        self.assertTrue(response.context['package_ready'])
        self.assertContains(response, 'Import ngay')
        record = response.context['package_draft']
        with patch('judge.tasks.problem_package.run_import.delay') as enqueue, \
                self.captureOnCommitCallbacks(execute=True):
            response = self.client.post('/problems/create',
                                        {'package_id': str(record.pk), 'action': 'import_package'})
        if response.status_code == 200:
            self.fail(str(response.context['form'].errors) + str(response.context['solution_formset'].errors))
        self.assertRedirects(response, '/problem/%s/edit' % spec['code'], fetch_redirect_response=False)
        enqueue.assert_called_once_with(str(record.pk))
        record.refresh_from_db()
        self.assertEqual(record.language, self.cpp17)
        problem = Problem.objects.get(code=spec['code'])
        self.assertEqual(record.problem, problem)
        self.assertEqual(problem.group, self.group)
        self.assertEqual(list(problem.types.all()), [self.type])
        return self.assert_imported(spec, problem, via_form=True)

    def test_service_flow_standard_batches(self):
        self.assert_standard_init(self.run_service_flow(STANDARD))

    def test_service_flow_floats(self):
        self.assert_floats_init(self.run_service_flow(FLOATS))

    def test_import_now_standard_batches(self):
        self.assert_standard_init(self.run_import_now(STANDARD))

    def test_import_now_floats(self):
        self.assert_floats_init(self.run_import_now(FLOATS))
