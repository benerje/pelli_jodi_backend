"""Stage ``app/`` next to the Cloudflare Worker entrypoint.

Wrangler only bundles Python modules located under the entrypoint's directory. This script
copies the real FastAPI application into ``cloudflare-worker/src/app`` before every
``wrangler dev``/``wrangler deploy`` (configured as the Wrangler build command).
"""

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / 'app'
TARGET = ROOT / 'cloudflare-worker' / 'src' / 'app'


def main() -> None:
    if TARGET.exists():
        shutil.rmtree(TARGET)
    shutil.copytree(
        SOURCE,
        TARGET,
        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyo'),
    )
    count = sum(1 for _ in TARGET.rglob('*.py'))
    print(f'Staged {count} Python modules into {TARGET.relative_to(ROOT)}')


if __name__ == '__main__':
    main()
