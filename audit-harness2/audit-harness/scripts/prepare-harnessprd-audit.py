"""Create a minimal credential-free snapshot and a reviewable audit request."""
import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[2] / 'vibe-coding-all/harnessprd')
args = parser.parse_args()
source = args.repo.resolve()
if not (source / '.audit-harness/project.json').is_file():
    parser.error('repo must contain .audit-harness/project.json')
root = Path(tempfile.mkdtemp(prefix='harnessprd-audit-'))
snapshot = root / 'repo'
snapshot.mkdir()
# Copy only runtime sources; do not copy Git history, user DBs, credentials or dependencies.
for name in ('backend', 'skills', 'config', '.audit-harness'):
    shutil.copytree(source / name, snapshot / name, ignore=shutil.ignore_patterns(
        '.env', '.env.*', '*.pem', '*.key', '*.db', '*.sqlite*',
        '.venv', 'venv', '__pycache__', '.pytest_cache', 'data', 'node_modules',
    ))
subprocess.run(['git', 'init', '-q', str(snapshot)], check=True)
request = {
    'requester_id': 'manual-harnessprd-backend-smoke',
    'repo': str(snapshot), 'audit_mode': 'full', 'llm_policy': 'disabled',
    'api_document_markdown': (snapshot / '.audit-harness/API.md').read_text(),
}
request_path = root / 'request.json'
request_path.write_text(json.dumps(request, ensure_ascii=False, indent=2))
print(request_path)
