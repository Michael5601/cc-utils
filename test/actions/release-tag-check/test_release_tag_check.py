# SPDX-FileCopyrightText: Contributors to the Gardener project
#
# SPDX-License-Identifier: Apache-2.0

import os
import pathlib
import re
import subprocess
import sys
import types

import pytest
import yaml


ROOT = pathlib.Path(__file__).resolve().parents[3]
ACTION = ROOT / '.github/actions/release-tag-check/action.yaml'
TAG = 'refs/tags/1.2.3'


def git(repo, *args):
    return subprocess.check_output(('git', '-C', str(repo), *args), text=True).strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv('GIT_CONFIG_NOSYSTEM', '1')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', os.devnull)
    monkeypatch.setenv('GIT_AUTHOR_NAME', 'tester')
    monkeypatch.setenv('GIT_AUTHOR_EMAIL', 'tester@example.org')
    monkeypatch.setenv('GIT_COMMITTER_NAME', 'tester')
    monkeypatch.setenv('GIT_COMMITTER_EMAIL', 'tester@example.org')
    remote = tmp_path / 'remote.git'
    seed = tmp_path / 'seed'
    git(tmp_path, 'init', '--bare', '-q', '-b', 'main', str(remote))
    git(tmp_path, 'init', '-q', '-b', 'main', str(seed))
    git(seed, 'remote', 'add', 'origin', remote.as_uri())

    def commit(message, *parents):
        blob = subprocess.run(
            ('git', '-C', str(seed), 'hash-object', '-w', '--stdin'),
            input=f'{message}\n', capture_output=True, text=True, check=True,
        ).stdout.strip()
        tree = subprocess.run(
            ('git', '-C', str(seed), 'mktree'),
            input=f'100644 blob {blob}\tVERSION\n', capture_output=True, text=True, check=True,
        ).stdout.strip()
        return git(seed, 'commit-tree', tree, *(f'-p{p}' for p in parents), '-m', message)

    base = commit('base')
    released = commit('released base', base)
    release = commit('release 1.2.3', released)
    git(seed, 'push', '-q', 'origin', f'{released}:refs/heads/main')
    return types.SimpleNamespace(
        tmp_path=tmp_path, remote=remote, seed=seed, base=base, released=released, release=release,
    )


def checkout(repo, *, shallow=False):
    path = repo.tmp_path / ('shallow' if shallow else 'checkout')
    args = ('--depth=1',) if shallow else ()
    git(repo.tmp_path, 'clone', '-q', *args, repo.remote.as_uri(), str(path))
    return path


def run(repo, cwd, base_commit, *, tag_template='${version}', version='1.2.3'):
    step = yaml.safe_load(ACTION.read_text())['runs']['steps'][0]
    context = {
        'inputs.version': version,
        'inputs.tag-template': tag_template,
        'inputs.base-commit || github.sha': base_commit,
    }

    def render(value):
        return re.sub(r'\$\{\{(.*?)\}\}', lambda m: context[m[1].strip()], value)

    env = dict(os.environ) | {
        'GITHUB_ACTION_PATH': str(ACTION.parent),
        'GITHUB_SERVER_URL': 'https://github.example',
        'GITHUB_REPOSITORY': 'example/project',
        'GITHUB_REF_NAME': 'main',
        'PATH': f'{pathlib.Path(sys.executable).parent}:{os.environ["PATH"]}',
    } | {key: render(value) for key, value in step['env'].items()}
    return subprocess.run(
        ('bash', '-c', render(step['run'])), cwd=cwd, env=env, capture_output=True, text=True,
    )


def publish_tag(repo, *, annotated=False, name='1.2.3'):
    if annotated:
        git(repo.seed, 'tag', '-a', '-m', 'release', name, repo.release)
        git(repo.seed, 'push', '-q', 'origin', f'refs/tags/{name}')
    else:
        git(repo.seed, 'push', '-q', 'origin', f'{repo.release}:refs/tags/{name}')


def test_missing_tag_passes(repo):
    result = run(repo, checkout(repo), 'HEAD')
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('annotated', (False, True))
@pytest.mark.parametrize('shallow', (False, True))
def test_tag_from_same_base_is_a_retry(repo, annotated, shallow):
    publish_tag(repo, annotated=annotated)
    result = run(repo, checkout(repo, shallow=shallow), repo.released)
    assert result.returncode == 0, result.stdout + result.stderr
    assert '::notice::' in result.stdout


@pytest.mark.parametrize('shallow', (False, True))
def test_tag_from_other_base_is_refused(repo, shallow):
    publish_tag(repo)
    git(repo.seed, 'push', '-q', 'origin', f'{repo.base}:refs/heads/other')
    path = checkout(repo, shallow=shallow)
    git(path, 'fetch', '-q', 'origin', 'other')
    result = run(repo, path, repo.base)
    assert result.returncode == 1
    assert '::error::refs/tags/1.2.3 already exists' in result.stdout
    assert 'not recorded on main' in result.stdout
    assert 'See ' not in result.stdout


def test_refusal_links_record_release_pull_request(repo):
    publish_tag(repo)
    record = 'refs/heads/record-release/1.2.3'
    git(repo.seed, 'push', '-q', 'origin', f'{repo.release}:{record}')
    git(repo.seed, 'push', '-q', 'origin', f'{repo.release}:refs/pull/7/head')
    git(repo.seed, 'push', '-q', 'origin', f'{repo.base}:refs/pull/8/head')
    result = run(repo, checkout(repo), repo.base)
    assert result.returncode == 1
    assert 'See https://github.example/example/project/pull/7' in result.stdout


def test_refusal_links_record_release_branch_without_pull_request(repo):
    publish_tag(repo)
    git(repo.seed, 'push', '-q', 'origin', f'{repo.release}:refs/heads/record-release/1.2.3')
    result = run(repo, checkout(repo), repo.base)
    assert result.returncode == 1
    assert 'See https://github.example/example/project/tree/record-release/1.2.3' in result.stdout


def test_tag_template_is_expanded(repo):
    publish_tag(repo, name='v1.2.3')
    result = run(repo, checkout(repo), repo.base, tag_template='v${version}')
    assert result.returncode == 1
    assert 'refs/tags/v1.2.3 already exists' in result.stdout


def test_tail_matching_tag_is_ignored(repo):
    publish_tag(repo, name='x/1.2.3')
    result = run(repo, checkout(repo), repo.base)
    assert result.returncode == 0, result.stdout + result.stderr
