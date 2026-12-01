import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import yaml
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from judge.models import Language, Problem, ProblemGroup, ProblemType
from judge.models.tests.util import create_user
from judge.tests.test_problem_package_manifest import CHECKER, FULL, MINIMAL, make_v2_package, with_changes
from judge.utils.problem_package import PackageValidationError
from judge.utils.problem_package_import import confirm_import, create_draft


class ManifestImportTest(TestCase):
    def setUp(self):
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
        self.user = create_user('manifestimporter', is_superuser=True, is_staff=True)
        self.group, _ = ProblemGroup.objects.get_or_create(name='Uncategorized', defaults={'full_name': 'Uncat'})
        self.dp = ProblemType.objects.create(name='dp', full_name='DP')
        self.greedy = ProblemType.objects.create(name='greedy', full_name='Greedy')
        self.cpp17 = Language.objects.create(key='CPP17', name='C++17', short_name='C++17')
        self.cpp20 = Language.objects.create(key='CPP20', name='C++20', short_name='C++20')

    def init_yml(self, code):
        return yaml.safe_load((Path(self.temp.name) / 'tests' / code / 'init.yml').read_text(encoding='utf-8'))

    def test_create_draft_resolves_references(self):
        record = create_draft(self.user, make_v2_package(FULL))
        self.assertEqual(record.manifest['resolved'], {'group': self.group.pk, 'types': [self.dp.pk, self.greedy.pk],
                                                       'language': self.cpp17.pk})
        self.assertEqual(record.manifest['package_version'], 2)

    def test_create_draft_reports_all_unknown_references(self):
        manifest = with_changes(group='abc', types=['dp', 'dp2', 'graphz'], solution={'language': 'CPP99'})
        with self.assertRaises(PackageValidationError) as ctx:
            create_draft(self.user, make_v2_package(manifest))
        message = str(ctx.exception)
        self.assertIn('manifest.group: unknown problem group "abc"', message)
        self.assertIn('manifest.types: unknown problem types: dp2, graphz', message)
        self.assertIn('manifest.solution.language: unknown C++ language "CPP99"', message)

    @patch('judge.tasks.problem_package.run_import.delay')
    def test_confirm_import_applies_batches_points_and_checker(self, enqueue):
        record = create_draft(self.user, make_v2_package(FULL))
        metadata = dict(code='tlab_daycon', name='x', time_limit=1.5, memory_limit=512 * 1024, points=100,
                        group=self.group.pk, types=[self.dp.pk], language=self.cpp17.pk)
        record = confirm_import(record.pk, self.user, metadata)
        problem = record.problem
        cases = list(problem.cases.order_by('order').values_list('order', 'type', 'input_file', 'points',
                                                                 'is_pretest'))
        self.assertEqual(cases, [
            (1, 'C', 'tests/01.in', 0, True),
            (2, 'S', '', 40, False),
            (3, 'C', 'tests/02.in', None, False),
            (4, 'C', 'tests/03.in', None, False),
            (5, 'E', '', None, False),
            (6, 'C', 'tests/04.in', 60, False),
        ])
        self.assertEqual(problem.data_files.checker, 'floatsabs')
        self.assertEqual(json.loads(problem.data_files.checker_args), {'precision': 6})
        init = self.init_yml('tlab_daycon')
        self.assertEqual(init['checker'], {'name': 'floatsabs', 'args': {'precision': 6}})
        self.assertEqual(len(init['pretest_test_cases']), 1)
        self.assertEqual(init['test_cases'][0]['points'], 40)
        self.assertEqual(len(init['test_cases'][0]['batched']), 2)
        self.assertEqual(problem.solution.content, '# Lời giải')
        self.assertFalse(problem.is_public)

    @patch('judge.tasks.problem_package.run_import.delay')
    def test_confirm_import_bridged_checker(self, enqueue):
        manifest = with_changes(checker={'name': 'bridged', 'type': 'testlib', 'file': 'checker.cpp'}, tests=None)
        record = create_draft(self.user, make_v2_package(manifest, {'checker.cpp': CHECKER}))
        metadata = dict(code='tlab_bridged', name='x', time_limit=1, memory_limit=262144, points=100,
                        group=self.group.pk, types=[self.dp.pk], language=self.cpp17.pk)
        problem = confirm_import(record.pk, self.user, metadata).problem
        data = problem.data_files
        self.assertEqual(data.checker, 'bridged')
        self.assertEqual(data.custom_checker.name, 'tlab_bridged/checker.cpp')
        self.assertEqual(json.loads(data.checker_args), {'files': 'checker.cpp', 'lang': 'CPP20', 'type': 'testlib'})
        self.assertEqual((Path(self.temp.name) / 'tests' / 'tlab_bridged' / 'checker.cpp').read_text(), CHECKER)
        init = self.init_yml('tlab_bridged')
        self.assertEqual(init['checker']['name'], 'bridged')
        self.assertEqual(init['checker']['args']['files'], 'checker.cpp')
        self.assertEqual([case['points'] for case in init['test_cases']], [1, 1, 1, 1])

    @patch('judge.tasks.problem_package.run_import.delay')
    def test_confirm_import_without_editorial_creates_no_solution(self, enqueue):
        record = create_draft(self.user, make_v2_package(MINIMAL, {'editorial.md': None}))
        metadata = dict(code='tlab_minimal', name='x', time_limit=1, memory_limit=262144, points=100,
                        group=self.group.pk, types=[self.dp.pk], language=self.cpp20.pk)
        problem = confirm_import(record.pk, self.user, metadata).problem
        from judge.models import Solution
        self.assertFalse(Solution.objects.filter(problem=problem).exists())
        self.assertEqual(problem.cases.count(), 4)

    def test_load_package_prefills_form_from_manifest(self):
        self.client.force_login(self.user)
        response = self.client.post('/problems/create', {
            'action': 'load_package', 'code': 'typedcode', 'points': '7',
            'package': SimpleUploadedFile('package.zip', make_v2_package(FULL).getvalue()),
        })
        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        self.assertEqual(form['code'].value(), 'tlab_daycon')
        self.assertEqual(form['name'].value(), 'Dãy con có tổng lớn nhất')
        self.assertEqual(form['time_limit'].value(), 1.5)
        self.assertEqual(form['memory_limit'].value(), 512 * 1024)
        self.assertEqual(form['points'].value(), 100)
        self.assertEqual(form['source'].value(), 'ThinkAlgo Labs')
        self.assertEqual(form['group'].value(), self.group.pk)
        self.assertEqual(list(form['types'].value()), [self.dp.pk, self.greedy.pk])
        self.assertEqual(response.context['reference_language'], str(self.cpp17.pk))
        self.assertTrue(response.context['package_ready'])
        self.assertContains(response, 'Import ngay')
        self.assertContains(response, 'khác statement.md')

    def test_load_package_keeps_typed_values_without_manifest_fields(self):
        self.client.force_login(self.user)
        response = self.client.post('/problems/create', {
            'action': 'load_package', 'code': 'typedcode', 'points': '7',
            'package': SimpleUploadedFile('package.zip', make_v2_package(MINIMAL).getvalue()),
        })
        form = response.context['form']
        self.assertEqual(form['code'].value(), 'typedcode')
        self.assertEqual(form['points'].value(), '7')
        self.assertEqual(response.context['reference_language'], '')
        self.assertFalse(response.context['package_ready'])
        self.assertNotContains(response, 'Import ngay')

    def test_load_package_reports_manifest_errors(self):
        self.client.force_login(self.user)
        response = self.client.post('/problems/create', {
            'action': 'load_package',
            'package': SimpleUploadedFile('package.zip', make_v2_package(with_changes(is_public=True)).getvalue()),
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'manifest.is_public')
        self.assertIsNone(response.context['package_draft'])

    @patch('judge.tasks.problem_package.run_import.delay')
    def test_import_now_creates_problem_from_manifest(self, enqueue):
        record = create_draft(self.user, make_v2_package(FULL))
        self.client.force_login(self.user)
        response = self.client.post('/problems/create', {'package_id': str(record.pk), 'action': 'import_package'})
        if response.status_code == 200:
            self.fail(str(response.context['form'].errors) + str(response.context['solution_formset'].errors))
        self.assertEqual(response.status_code, 302)
        problem = Problem.objects.get(code='tlab_daycon')
        self.assertEqual(problem.name, 'Dãy con có tổng lớn nhất')
        self.assertEqual(problem.time_limit, 1.5)
        self.assertEqual(problem.memory_limit, 512 * 1024)
        self.assertEqual(problem.points, 100)
        self.assertTrue(problem.partial)
        self.assertEqual(problem.source, 'ThinkAlgo Labs')
        self.assertEqual(problem.group, self.group)
        self.assertEqual(set(problem.types.all()), {self.dp, self.greedy})
        self.assertFalse(problem.is_public)
        self.assertEqual(problem.cases.count(), 6)
        self.assertEqual(problem.solution.content, '# Lời giải')
        record.refresh_from_db()
        self.assertEqual(record.language, self.cpp17)
        self.assertIn(self.user.profile, problem.authors.all())

    def no_memory_package(self, **changes):
        manifest = with_changes(memory_limit=None, **changes)
        statement = '# Dãy con\n**Giới hạn thời gian:** 1 giây\n'
        return make_v2_package(manifest, {'statement.md': statement})

    def test_load_package_without_memory_keeps_default(self):
        self.client.force_login(self.user)
        response = self.client.post('/problems/create', {
            'action': 'load_package',
            'package': SimpleUploadedFile('package.zip', self.no_memory_package().getvalue()),
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['form']['memory_limit'].value(), 262144)
        self.assertTrue(response.context['package_ready'])

    @patch('judge.tasks.problem_package.run_import.delay')
    def test_import_now_without_memory_uses_default(self, enqueue):
        record = create_draft(self.user, self.no_memory_package())
        self.client.force_login(self.user)
        response = self.client.post('/problems/create', {'package_id': str(record.pk), 'action': 'import_package'})
        if response.status_code == 200:
            self.fail(str(response.context['form'].errors) + str(response.context['solution_formset'].errors))
        self.assertEqual(Problem.objects.get(code='tlab_daycon').memory_limit, 262144)

    def test_import_now_hidden_without_time_limit(self):
        statement = '# Dãy con\n'
        record = create_draft(self.user, make_v2_package(with_changes(time_limit=None), {'statement.md': statement}))
        self.client.force_login(self.user)
        response = self.client.get('/problems/create', {'package_id': str(record.pk)})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['package_ready'])
        self.assertNotContains(response, 'Import ngay')

    def test_import_now_hidden_without_name(self):
        record = create_draft(self.user, make_v2_package(with_changes(name=None), {'statement.md': 'no heading\n'}))
        self.client.force_login(self.user)
        response = self.client.get('/problems/create', {'package_id': str(record.pk)})
        self.assertFalse(response.context['package_ready'])
        self.assertNotContains(response, 'Import ngay')

    def test_import_now_requires_import_permission(self):
        record = create_draft(self.user, make_v2_package(FULL))
        other = create_user('noimport', is_staff=True)
        from django.contrib.auth.models import Permission
        other.user_permissions.add(Permission.objects.get(codename='add_problem'))
        self.client.force_login(other)
        response = self.client.post('/problems/create', {'package_id': str(record.pk), 'action': 'import_package'})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Problem.objects.filter(code='tlab_daycon').exists())

    def test_import_now_duplicate_code_shows_form_error(self):
        Problem.objects.create(code='tlab_daycon', name='Existing', group=self.group, time_limit=1,
                               memory_limit=262144, points=1)
        record = create_draft(self.user, make_v2_package(FULL))
        self.client.force_login(self.user)
        response = self.client.post('/problems/create', {'package_id': str(record.pk), 'action': 'import_package'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('code', response.context['form'].errors)
        record.refresh_from_db()
        self.assertIsNone(record.problem_id)

    def make_org_admin(self, slug):
        from django.contrib.auth.models import Permission
        from judge.models.tests.util import create_organization
        admin = create_user('orgimporter_' + slug, is_staff=True)
        admin.user_permissions.add(*Permission.objects.filter(codename__in=(
            'add_problem', 'import_problem_package', 'create_organization_problem')))
        org = create_organization(name=slug, slug=slug, admins=(admin.username,))
        return admin, org

    @patch('judge.tasks.problem_package.run_import.delay')
    def test_import_now_in_organization_scopes_problem(self, enqueue):
        admin, org = self.make_org_admin('tlab')
        record = create_draft(admin, make_v2_package(FULL))
        self.client.force_login(admin)
        response = self.client.post('/organization/tlab/problem-create',
                                    {'package_id': str(record.pk), 'action': 'import_package'})
        if response.status_code == 200:
            self.fail(str(response.context['form'].errors) + str(response.context['solution_formset'].errors))
        self.assertEqual(response.status_code, 302)
        problem = Problem.objects.get(code='tlab_daycon')
        self.assertEqual(problem.organization, org)
        self.assertTrue(problem.is_organization_private)
        self.assertFalse(problem.is_public)

    def test_import_now_in_organization_enforces_code_prefix(self):
        admin, org = self.make_org_admin('other')
        record = create_draft(admin, make_v2_package(FULL))
        self.client.force_login(admin)
        response = self.client.post('/organization/other/problem-create',
                                    {'package_id': str(record.pk), 'action': 'import_package'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('code', response.context['form'].errors)
        self.assertNotIn('types', response.context['form'].fields)
        self.assertFalse(Problem.objects.filter(code='tlab_daycon').exists())
