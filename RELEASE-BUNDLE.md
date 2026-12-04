# Offline release bundle

From a clean repository, after committing the candidate, build into a new empty directory:

```sh
python3 scripts/release_bundle.py build --commit <full-commit> --output /path/to/empty-bundle
python3 /path/to/empty-bundle/scripts/release_bundle.py verify /path/to/empty-bundle
```

The fixed allowlist in the script is read from that commit, never from the working directory. The manifest records the full source commit and SHA-256 of every included file. The verifier reports missing, changed and unexpected files; verify before running the assistant, since runtime caches or user files are deliberately not allowed in the bundle. Store user state and credentials separately. Build a fresh directory for each candidate.

Save a trusted copy of the manifest separately and pass `--reference /path/to/trusted-release-manifest.json` when checking a received bundle. This also detects a replaced manifest. The manifest detects differences relative to itself; it is not a signature or proof of origin. For trusted provenance, obtain the expected commit and verifier through a trusted channel, and compare against a freshly built bundle from that commit. The tool does not update installations or contact a server during verification.
