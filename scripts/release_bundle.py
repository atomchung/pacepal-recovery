#!/usr/bin/env python3
"""Build a fixed, offline-verifiable assistant bundle from a Git commit."""
import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

FILES = (
    'README.md', 'README.en.md', 'SKILL.md', 'COPY_AND_TYPOGRAPHY_SPEC.md', 'RELEASE-BUNDLE.md',
    'workflows/morning-sleep.md', 'workflows/post-workout.md',
    'bridge/LICENSE', 'bridge/contracts/limits.json',
    'journal/example-personal.json', 'journal/library.json',
    'scripts/brief.py', 'scripts/coach.py', 'scripts/journal.py', 'scripts/services.py',
    'scripts/release_bundle.py',
    'tests/fixture_sample.json', 'tests/test_activity_delivery.py', 'tests/test_brief.py',
    'tests/test_coach.py', 'tests/test_journal.py', 'tests/test_morning_sleep.py',
    'tests/test_reconcile_evidence.py',
    'tests/test_services.py', 'tests/test_wake.py', 'tests/test_release_bundle.py',
    'tests/test_card_edge_cases.py',
    'tests/test_run_entrypoint.py',
)
MANIFEST = 'release-manifest.json'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], stderr=subprocess.PIPE)


def build(repo, revision, dest):
    commit = git(repo, 'rev-parse', '--verify', revision + '^{commit}').decode().strip()
    if dest.exists() and any(dest.iterdir()):
        raise ValueError('destination must be empty')
    # The target must ship this exact exporter and verifier, including its list.
    try:
        target_exporter = git(repo, 'show', commit + ':scripts/release_bundle.py')
    except subprocess.CalledProcessError as exc:
        raise ValueError('target commit has no release exporter; use a compatible committed exporter') from exc
    if target_exporter != Path(__file__).read_bytes():
        raise ValueError('exporter differs from target commit; run the exporter from that commit')
    # Read only the explicit list from the commit, never the working tree.
    content = {name: git(repo, 'show', commit + ':' + name) for name in FILES}
    dest.mkdir(parents=True, exist_ok=True)
    for name, data in content.items():
        path = dest / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    manifest = {'format': 1, 'source_commit': commit,
                'files': {name: digest(content[name]) for name in FILES}}
    (dest / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print('source_commit:', commit)
    print('bundle:', dest.resolve())


def verify(root, reference=None):
    root = root.resolve()
    manifest_path = root / MANIFEST
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError('missing or unsafe release-manifest.json')
    if reference is not None and manifest_path.read_bytes() != reference.read_bytes():
        raise ValueError('manifest differs from trusted reference')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    files = manifest.get('files')
    commit = manifest.get('source_commit')
    if manifest.get('format') != 1 or not isinstance(commit, str) or len(commit) != 40 or any(c not in '0123456789abcdef' for c in commit):
        raise ValueError('invalid manifest format or source commit')
    if not isinstance(files, dict) or set(files) != set(FILES):
        raise ValueError('manifest file list differs from fixed allowlist')
    problems = []
    for name in FILES:
        path = root / name
        if any((root.joinpath(*Path(name).parts[:i])).is_symlink() for i in range(1, len(Path(name).parts) + 1)):
            problems.append('unsafe symlink: ' + name)
        elif not path.is_file():
            problems.append('missing: ' + name)
        elif digest(path.read_bytes()) != files[name]:
            problems.append('changed: ' + name)
    expected = set(FILES) | {MANIFEST}
    for path in root.rglob('*'):
        if path.is_symlink() or path.is_file():
            name = path.relative_to(root).as_posix()
            if name not in expected:
                problems.append('unexpected: ' + name)
    if problems:
        raise ValueError('\n'.join(problems))
    print('OK source_commit:', commit)
    for name in FILES:
        print(files[name], name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    make = sub.add_parser('build')
    make.add_argument('--repo', type=Path, default=Path(__file__).resolve().parent.parent)
    make.add_argument('--commit', required=True)
    make.add_argument('--output', type=Path, required=True)
    check = sub.add_parser('verify')
    check.add_argument('bundle', type=Path)
    check.add_argument('--reference', type=Path, help='Trusted manifest saved separately')
    args = parser.parse_args()
    try:
        if args.command == 'build':
            build(args.repo, args.commit, args.output)
        else:
            verify(args.bundle, args.reference)
    except (ValueError, OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        print('ERROR:', exc, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
