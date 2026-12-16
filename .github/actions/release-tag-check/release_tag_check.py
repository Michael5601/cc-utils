# SPDX-FileCopyrightText: Contributors to the Gardener project
#
# SPDX-License-Identifier: Apache-2.0

'''
Refuse to start a release whose tag already exists for a different base commit. This happens if a
previous release was tagged but its release- and bump-commits never reached the source-branch.
A tag created from the same base commit is a retry and is accepted.
'''

import argparse
import os
import subprocess
import sys


RECORD_RELEASE_BRANCH_PREFIX = 'record-release/'


def git(*args: str, check: bool=True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ('git', '--no-replace-objects', *args),
        check=check,
        capture_output=True,
        text=True,
    )


def ls_remote(*patterns: str) -> list[tuple[str, str]]:
    result = git('ls-remote', '--refs', 'origin', *patterns)
    return [tuple(line.split('\t', 1)) for line in result.stdout.splitlines()]


def remote_oid(ref: str) -> str | None:
    # ls-remote matches patterns against the ref's tail, so insist on an exact match
    return next((oid for oid, name in ls_remote(ref) if name == ref), None)


def tagged_commit(tag_ref: str) -> str | None:
    if not (tag_oid := remote_oid(tag_ref)):
        return None
    shallow = git('rev-parse', '--is-shallow-repository').stdout.strip() == 'true'
    git('fetch', '--no-tags', '--no-write-fetch-head', *(('--depth=1',) if shallow else ()),
        'origin', tag_ref)
    return git('rev-parse', '--verify', f'{tag_oid}^{{commit}}').stdout.strip()


def parents(oid: str) -> list[str]:
    # Read the object itself: rev-list may hide parents at a shallow boundary.
    headers = git('cat-file', 'commit', oid).stdout.split('\n\n', 1)[0].splitlines()
    return [line.removeprefix('parent ') for line in headers if line.startswith('parent ')]


def record_release_pr_url(tag_name: str) -> str | None:
    '''
    Locate the pull request recording the release on the source-branch via git refs only, so no
    pull-request permissions are needed.
    '''
    server = os.environ.get('GITHUB_SERVER_URL', 'https://github.com')
    repository = os.environ.get('GITHUB_REPOSITORY')
    branch = f'{RECORD_RELEASE_BRANCH_PREFIX}{tag_name}'
    if not repository or not (head := remote_oid(f'refs/heads/{branch}')):
        return None
    numbers = [
        int(ref.split('/')[2])
        for oid, ref in ls_remote('refs/pull/*/head')
        if oid == head
    ]
    if numbers:
        return f'{server}/{repository}/pull/{max(numbers)}'
    return f'{server}/{repository}/tree/{branch}'


def not_recorded_message(tag_ref: str, oid: str, source_branch: str | None) -> str:
    tag_name = tag_ref.removeprefix('refs/tags/')
    branch = source_branch or 'the source-branch'
    message = (
        f'{tag_ref} already exists ({oid}) but was released from a different base commit. '
        f'The previous release was most likely not recorded on {branch} (release- and '
        f'bump-commit missing). Record it on {branch} before releasing again.'
    )
    if pr_url := record_release_pr_url(tag_name):
        message += f' See {pr_url}'
    return message


def check(tag_ref: str, base_commit: str, source_branch: str | None) -> str | None:
    '''
    returns an error message if the release must not proceed, None otherwise
    '''
    if not tag_ref.startswith('refs/tags/'):
        raise ValueError(f'not a tag ref: {tag_ref!r}')
    git('check-ref-format', tag_ref)
    if not (oid := tagged_commit(tag_ref)):
        return None
    base_commit = git('rev-parse', '--verify', f'{base_commit}^{{commit}}').stdout.strip()
    if base_commit in parents(oid):
        print(f'::notice::{tag_ref} was released from {base_commit} - treating as retry')
        return None
    return not_recorded_message(tag_ref, oid, source_branch)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag-ref', required=True)
    parser.add_argument('--base-commit', required=True)
    parser.add_argument('--source-branch', default=os.environ.get('GITHUB_REF_NAME'))
    parsed = parser.parse_args()
    if message := check(parsed.tag_ref, parsed.base_commit, parsed.source_branch):
        print(f'::error::{message}')
        sys.exit(1)


if __name__ == '__main__':
    main()
