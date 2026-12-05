import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('release_bundle', Path(__file__).resolve().parents[1] / 'scripts/release_bundle.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseBundleTests(unittest.TestCase):
    def test_committed_allowlist_and_offline_mismatch_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, bundle = root / 'repo', root / 'bundle'
            repo.mkdir()
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            for name in release.FILES:
                path = repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('new ' + name)
            (repo / 'scripts/release_bundle.py').write_bytes(Path(release.__file__).read_bytes())
            subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
            subprocess.run(['git', '-C', str(repo), '-c', 'core.hooksPath=/dev/null', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'fixture'], check=True)
            (repo / 'token.json').write_text('private synthetic value')
            (repo / release.FILES[0]).write_text('uncommitted')
            release.build(repo, 'HEAD', bundle)
            release.verify(bundle)
            (repo / 'scripts/release_bundle.py').write_text('# different exporter and allowlist\n')
            subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
            subprocess.run(['git', '-C', str(repo), '-c', 'core.hooksPath=/dev/null', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'different exporter'], check=True)
            with self.assertRaisesRegex(ValueError, 'exporter differs from target commit'):
                release.build(repo, 'HEAD', root / 'incompatible')
            self.assertFalse((root / 'incompatible').exists())
            self.assertFalse((bundle / 'token.json').exists())
            self.assertTrue((bundle / release.FILES[0]).read_text().startswith('new '))
            (bundle / release.FILES[0]).write_text('old version')
            (bundle / release.FILES[1]).unlink()
            (bundle / 'extra.txt').write_text('unexpected')
            with self.assertRaises(ValueError) as error:
                release.verify(bundle)
            self.assertIn('changed: ' + release.FILES[0], str(error.exception))
            self.assertIn('missing: ' + release.FILES[1], str(error.exception))
            self.assertIn('unexpected: extra.txt', str(error.exception))
            reference = root / 'trusted.json'
            reference.write_bytes((bundle / release.MANIFEST).read_bytes())
            manifest = json.loads((bundle / release.MANIFEST).read_text())
            del manifest['files'][release.FILES[2]]
            (bundle / release.MANIFEST).write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'trusted reference'):
                release.verify(bundle, reference)
            with self.assertRaisesRegex(ValueError, 'allowlist'):
                release.verify(bundle)
