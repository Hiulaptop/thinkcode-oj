import json
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

import yaml
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from judge.models import Language, Problem, ProblemData, ProblemPackageImport, ProblemTestCase, Solution
from judge.utils.problem_data import ProblemDataCompiler, ProblemDataError
from judge.utils.problem_manifest import CHECKER_NAME, ManifestError, resolve_references
from judge.utils.problem_package import PackageValidationError, inspect_package


def archive_path(record):
    root = getattr(settings, 'PROBLEM_PACKAGE_ROOT', '/private-problem-imports')
    return Path(root) / str(record.pk) / 'source.zip'


def require_access(record, user):
    if not user.is_authenticated:
        raise PermissionDenied
    if record.problem_id:
        allowed = record.problem.is_editable_by(user)
    else:
        allowed = user.is_superuser or record.owner_id == user.profile.pk
    if not allowed:
        raise PermissionDenied


def require_import(user):
    if not user.has_perms(('judge.add_problem', 'judge.import_problem_package')):
        raise PermissionDenied


def create_draft(user, upload):
    require_import(user)
    manifest = inspect_package(upload)
    if manifest.get('package_version') == 2:
        try:
            manifest['resolved'] = resolve_references(manifest['package_manifest'])
        except ManifestError as exc:
            raise PackageValidationError(str(exc)) from exc
    record = ProblemPackageImport(owner=user.profile, manifest=manifest)
    target = archive_path(record)
    target.parent.mkdir(parents=True, mode=0o700)
    try:
        upload.seek(0)
        with target.open('xb') as out:
            shutil.copyfileobj(upload, out, 65536)
        record.save()
    except Exception:
        shutil.rmtree(target.parent)
        raise
    return record


def enqueue_import(pk):
    from judge.tasks.problem_package import run_import
    try:
        run_import.delay(str(pk))
    except Exception:
        ProblemPackageImport.objects.filter(pk=pk).update(error='Queue unavailable. Retry from this page.')


def package_initial(manifest):
    """Problem form values prefilled from a stored package draft (manifest > statement.md)."""
    initial = {'description': manifest['statement']}
    # Missing values (no manifest field and no statement.md match) keep the form defaults, e.g. 256 MB.
    if manifest.get('name'):
        initial['name'] = manifest['name']
    if manifest.get('time_limit') is not None:
        initial['time_limit'] = manifest['time_limit']
    if manifest.get('memory_mb'):
        initial['memory_limit'] = manifest['memory_mb'] * 1024
    package = manifest.get('package_manifest') or {}
    resolved = manifest.get('resolved') or {}
    for key in ('code', 'points', 'partial', 'source'):
        if key in package:
            initial[key] = package[key]
    if resolved.get('group'):
        initial['group'] = resolved['group']
    if resolved.get('types'):
        initial['types'] = resolved['types']
    return initial


def package_case_rows(manifest):
    """ProblemTestCase rows (order, type, in, out, points, pretest) for a stored package draft."""
    if not manifest.get('cases'):
        return [(i + 1, 'C', pair[0], pair[1], 1, False) for i, pair in enumerate(manifest['tests'])]
    rows = []
    for i, case in enumerate(manifest['cases']):
        if case['type'] == 'C':
            rows.append((i + 1, 'C', case['in'], case['out'], case.get('points'), case.get('pretest', False)))
        elif case['type'] == 'S':
            rows.append((i + 1, 'S', '', '', case['points'], case['pretest']))
        else:
            rows.append((i + 1, 'E', '', '', None, False))
    return rows


def confirm_import(pk, user, metadata, *, problem_form=None, solution_formset=None):
    require_import(user)
    target = None
    staging = None
    try:
        with transaction.atomic():
            record = ProblemPackageImport.objects.select_for_update().get(pk=pk)
            require_access(record, user)
            if record.problem_id:
                return record
            if record.created < timezone.now() - timezone.timedelta(hours=24):
                raise ValidationError('Upload expired. Please upload again.')
            with archive_path(record).open('rb') as source:
                manifest = inspect_package(source)
            if manifest['sha256'] != record.manifest['sha256']:
                raise ValidationError('Uploaded archive changed.')
            checker = manifest.get('checker') or {'name': 'standard', 'args': None, 'file': None}
            if len(manifest['tests']) > settings.VNOJ_TESTCASE_HARD_LIMIT and not user.has_perm(
                    'judge.create_mass_testcases'):
                raise ValidationError('Too many test cases.')
            language = Language.objects.get(pk=metadata['language'], key__startswith='CPP')
            if problem_form is not None:
                problem = problem_form.save(commit=False)
                problem.is_public = False
                problem.date = timezone.now()
                problem.save()
                problem_form.save_m2m()
            else:
                problem = Problem(code=metadata['code'], name=metadata['name'],
                                  description=manifest['statement'], time_limit=metadata['time_limit'],
                                  memory_limit=metadata['memory_limit'], points=metadata['points'],
                                  group_id=metadata['group'], partial=metadata.get('partial', True),
                                  source=metadata.get('source', ''), is_public=False)
                problem.full_clean(exclude=['deleted_at'])
                problem.save()
                problem.types.set(metadata['types'])
            problem.authors.add(user.profile)
            problem.curators.add(user.profile)
            problem.allowed_languages.set(Language.objects.filter(include_in_problem=True))
            problem.allowed_languages.add(language)
            if solution_formset is not None:
                solution_formset.instance = problem
                for solution in solution_formset.save(commit=False):
                    solution.is_public = False
                    solution.save()
                solution_formset.save_m2m()
            elif manifest['editorial'].strip():
                solution = Solution.objects.create(problem=problem, content=manifest['editorial'],
                                                   publish_on=timezone.now(), is_public=False)
                solution.authors.add(user.profile)
            root = Path(settings.DMOJ_PROBLEM_DATA_ROOT)
            root.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix='.package-', dir=root))
            files = [name for pair in manifest['tests'] for name in pair]
            with zipfile.ZipFile(archive_path(record)) as original:
                with zipfile.ZipFile(staging / 'tests.zip', 'w', zipfile.ZIP_DEFLATED) as tests:
                    for name in files:
                        with original.open(manifest['root'] + name) as src, tests.open(name, 'w') as dst:
                            shutil.copyfileobj(src, dst, 65536)
            data = ProblemData(problem=problem, zipfile=problem.code + '/tests.zip', checker=checker['name'],
                               checker_args=json.dumps(checker['args']) if checker['args'] else '')
            if checker.get('file'):
                with zipfile.ZipFile(archive_path(record)) as original:
                    content = original.read(manifest['root'] + CHECKER_NAME)
                (staging / CHECKER_NAME).write_bytes(content)
                data.custom_checker.name = problem.code + '/' + CHECKER_NAME
            data.save()
            from judge.views.problem_data import ProblemCaseFormSet
            rows = package_case_rows(manifest)
            case_values = {'form-TOTAL_FORMS': str(len(rows)), 'form-INITIAL_FORMS': '0',
                           'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': str(len(rows))}
            for i, (order, kind, input_file, output_file, points, pretest) in enumerate(rows):
                for key, value in {'order': order, 'type': kind, 'input_file': input_file,
                                   'output_file': output_file, 'points': '' if points is None else points,
                                   'is_pretest': 'on' if pretest else ''}.items():
                    case_values['form-%d-%s' % (i, key)] = value
            case_forms = ProblemCaseFormSet(case_values, queryset=ProblemTestCase.objects.none(), valid_files=files)
            if not case_forms.is_valid():
                raise ValidationError(str(case_forms.errors) + str(case_forms.non_form_errors()))
            for case in case_forms.save(commit=False):
                case.dataset = problem
                case.save()
            try:
                init = ProblemDataCompiler(problem, data, problem.cases.order_by('order'), files).make_init()
            except ProblemDataError as exc:
                raise ValidationError(str(exc)) from exc
            if not init:
                raise PackageValidationError('Empty test configuration.')
            (staging / 'init.yml').write_text(yaml.safe_dump(init), encoding='utf-8')
            destination = root / problem.code
            if destination.exists():
                raise ValidationError('Problem data directory already exists.')
            os.rename(staging, destination)
            target = destination
            data.update_zipfile_size()
            data.save()
            record.problem = problem
            record.language = language
            record.state = 'PUBLISHING'
            record.save()
            transaction.on_commit(lambda: enqueue_import(record.pk))
        return record
    except Exception:
        if target is not None:
            shutil.rmtree(target, ignore_errors=True)
        raise
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
